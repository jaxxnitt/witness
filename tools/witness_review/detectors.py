"""Deterministic detectors for common AI-agent mistakes (see docs/detectors.md).

Every detector compares base and head (and, when available, the agent's session log). No detector
uses a language model. Each finding names its detector id so its precision can be measured on its own.
"""
import json
import difflib
import os
import re
import urllib.error
import urllib.request

from . import langs as L

SEV = {"critical": 0, "high": 1, "medium": 2, "low": 3}

# a removed line is a security check only if it decides something: a condition, an assertion, a raise, a decorator, or
# a call to something that checks (`headers=rate_limit_headers,` and a docstring sentence decide nothing)
CHECKY = re.compile(r"^\s*(if|elif|unless|assert|raise|throw|return|guard|when|abort|deny)\b|^\s*@|"
                    r"\b(require|check|verify|ensure|authori[sz]e|authenticate|validate|sanitiz\w*|escape|deny|forbid|"
                    r"abort|has_?perm\w*|login_required|csrf\w*)\w*\s*\(|\b(if|and|or|not|&&|\|\|)\s|[!=]=", re.I)

# built or minified output: a removed line there is a rebuild, not an edit anyone reviews line by line
GENERATED = re.compile(r"\.min\.(js|css)$|(^|/)(dist|build|vendor|node_modules)/|(^|/)static/(js|css)/|\.bundle\.js$|"
                       r"-[0-9a-f]{8,}\.js$|(^|/)assets/[^/]+-[A-Za-z0-9_-]{8}\.(js|css)$")


def finding(det, sev, path, line, text, evidence="", end=None):
    return dict(detector=det, severity=sev, file=path, line=line or 1, endLine=end or line or 1,
                text=text, evidence=evidence)


def code(s, n=70):
    s = re.sub(r"\s+", " ", s or "").strip()
    return "`%s`" % (s if len(s) <= n else s[: n - 1] + "…")


# ---------------------------------------------------------------- line-level patterns (layer T)

PLACEHOLDER = re.compile(
    r"(\bTODO\b|\bFIXME\b|\bXXX\b|\bHACK\b|implement (this|me|later)|not implemented|placeholder|stub(bed)? (out|for now)|"
    r"\bNotImplementedError\b|UnsupportedOperationException\(\s*\"?(not|todo)|\btodo!\(|\bunimplemented!\(|"
    r"panic\(\"(todo|not implemented)|for now,? (just|we)|in a real (app|implementation)|simplified (version|implementation))",
    re.I)
STUB_CODE = re.compile(r"(\bNotImplementedError\b|UnsupportedOperationException\(\s*\"?(not|todo)|\btodo!\(|\bunimplemented!\(|"
                       r"panic\(\"(todo|not implemented)|throw new Error\(\s*['\"](not implemented|todo))", re.I)
COMMENT_START = re.compile(r"(^|\s)(//|#(?!include|!|\[)|/\*|\*|--|<!--)")


def is_placeholder(line, lang):
    if STUB_CODE.search(line):
        return True
    m = PLACEHOLDER.search(line)
    if not m:
        return False
    c = COMMENT_START.search(line)
    return bool(c) and c.start() <= m.start()


DEBUG = {
    "python": re.compile(r"^\s*(print\(|breakpoint\(\)|import pdb|pdb\.set_trace)"),
    "javascript": re.compile(r"\b(console\.(log|debug|dir|trace)\(|debugger;)"),
    "typescript": re.compile(r"\b(console\.(log|debug|dir|trace)\(|debugger;)"),
    "tsx": re.compile(r"\b(console\.(log|debug|dir|trace)\(|debugger;)"),
    "java": re.compile(r"(System\.(out|err)\.print|\.printStackTrace\(\))"),
    "kotlin": re.compile(r"^\s*(println\(|print\()"),
    "go": re.compile(r"\bfmt\.Print(ln|f)?\("),
    "rust": re.compile(r"\bdbg!\("),
    "php": re.compile(r"\b(var_dump|print_r|dd)\("),
    "ruby": re.compile(r"(binding\.pry|byebug|^\s*pp?\s)"),
    "csharp": re.compile(r"Console\.Write(Line)?\("),
    "swift": re.compile(r"^\s*(print|debugPrint|dump)\("),
}
# a test that became table-driven checks the same thing once per row, with fewer assertion lines
PARAMETRIZED = re.compile(r"parametrize|@ParameterizedTest|\b(?:test|it|describe)\.each\b|@DataProvider|\[Theory\]|"
                          r"@pytest\.mark\.parametrize|subTest\(")


def decorated(text, f, above=6):
    """The function's text with the few lines above it, where decorators and annotations sit."""
    if not text:
        return f.text
    rows = text.split("\n")
    return "\n".join(rows[max(0, f.start - 1 - above):f.start - 1]) + "\n" + f.text


INJECTION = [
    # the builtins only: not obj.eval(...), self.exec(...), or a method that happens to be called eval
    (re.compile(r"(?<![\w.])(?<!def )(?<!function )eval\s*\("), "eval() runs a string as code", "CWE-95"),
    (re.compile(r"(?<![\w.])(?<!def )(?<!function )exec\s*\(\s*[^)]"), "exec() runs a string as code", "CWE-95"),
    (re.compile(r"shell\s*=\s*True"), "subprocess with shell=True", "CWE-78"),
    (re.compile(r"\bos\.(system|popen)\s*\("), "os.system/os.popen run a shell command", "CWE-78"),
    (re.compile(r"child_process|\bexecSync\s*\(|\bexec\s*\(\s*`"), "a shell command built in code", "CWE-78"),
    (re.compile(r"Runtime\.getRuntime\(\)\.exec|ProcessBuilder\("), "a process started from code", "CWE-78"),
    (re.compile(r"\bpickle\.loads?\s*\(|\byaml\.load\s*\((?![^)]*SafeLoader)|ObjectInputStream|\bunserialize\s*\(|Marshal\.load"),
     "unsafe deserialisation", "CWE-502"),
    (re.compile(r"new\s+Function\s*\(|dangerouslySetInnerHTML|\.innerHTML\s*=|v-html|\|\s*safe\b|mark_safe\("),
     "HTML or code built from strings", "CWE-79"),
    # each quote kind on its own, so "... name = '%s'" % name (the other quote inside) is still one string
    (re.compile(r"(?i)(\"\s*(select|insert|update|delete)\b[^\"]*\"|'\s*(select|insert|update|delete)\b[^']*'|"
                r"`\s*(select|insert|update|delete)\b[^`]*`)\s*(\+|%|\.format\()|"
                r"\bf(\"\s*(select|insert|update|delete)\b[^\"]*\{|'\s*(select|insert|update|delete)\b[^']*\{)"),
     "SQL built by string concatenation", "CWE-89"),
]
CRED_URL = re.compile(r"\b[a-z][a-z0-9+.-]{1,15}://([^\s:/@'\"]{1,64}):([^\s@/'\"]{4,128})@[\w.-]+")
PASSWORD_ASSIGN = re.compile(r"(?i)\b\w*(passw(or)?d|passwd|pwd)[\"']?\s*[:=]\s*[\"']([^\"'\s/]{8,64})[\"']")
SECRETS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"\bsk-(live|proj|ant)?-?[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b[rs]k_(live|test)_[A-Za-z0-9]{16,}"),            # Stripe
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}|\bnpm_[A-Za-z0-9]{36}"),  # GitLab, npm
    re.compile(r"(?i)aws\w{0,20}secret\w{0,20}[\"']?\s*[:=]\s*[\"'][A-Za-z0-9/+]{40}[\"']"),  # AWS secret access key
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"(?i)\b\w*(api[_-]?key|secret|passw(or)?d|token|auth[_-]?key|private[_-]?key|access[_-]?key)\w*[\"']?"
               r"\s*[:=]\s*[\"']([^\"'\s$<{]{12,})[\"']"),
]
PLACEHOLDER_WORDS = re.compile(r"(?i)change.?me|example|placeholder|your[_-]?\w*?(key|token|secret|password)?|x{4,}|"
                               r"dummy|sample|test(ing)?|fake|redacted|replace.?me|insert|here|secret|password|token|key")
ENV_REF = re.compile(r"^\$|\$\{|%\(|\{\{|<[^>]*>|\*{3,}|^\s*$")


def is_placeholder_value(value):
    """A value made mostly of placeholder words (`your-api-key-here`, `xxxx`), or a reference to the environment.
    A real key that merely contains EXAMPLE or test (`sk_test_51H…`, AWS's documented key) is not one: what is
    left after removing the words must be short."""
    if ENV_REF.search(value):
        return True
    stripped = PLACEHOLDER_WORDS.sub("", value)
    if stripped == value:
        return False  # no placeholder word in it at all
    return len(re.sub(r"[^A-Za-z0-9]", "", stripped)) < 12


def looks_random(value):
    """True for a value that looks generated (a key or token) rather than written (a placeholder or a sentence):
    Shannon entropy of at least 3.5 bits per character over 16+ characters, the cut-off secret scanners such as
    detect-secrets use for base64-like strings."""
    import math
    if len(value) < 16 or is_placeholder_value(value):
        return False
    counts = {c: value.count(c) for c in set(value)}
    h = -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())
    return h >= 3.5


INSECURE = re.compile(
    r"(verify\s*=\s*False|rejectUnauthorized\s*:\s*false|InsecureSkipVerify\s*:\s*true|NODE_TLS_REJECT_UNAUTHORIZED|"
    r"CURLOPT_SSL_VERIFY(PEER|HOST)\s*,\s*(0|false)|TrustAll|ALLOW_ALL_HOSTNAME|setHostnameVerifier|@csrf_exempt|"
    r"csrf\(\)\.disable\(\)|\.permitAll\(\)|@PermitAll|Access-Control-Allow-Origin[\"']?\s*[:,]\s*[\"']\*|"
    r"cors\(\s*\)|DEBUG\s*=\s*True|allowAll|chmod\s+(-R\s+)?777|Math\.random\(\).*(token|secret|password)|"
    r"_create_unverified_context|CERT_NONE|check_hostname\s*=\s*False)",
    re.I)
# md5/sha1 are weak only where they protect something; as a cache key or a content id they're fine
WEAK_HASH = re.compile(r"\b(md5|sha1)\(", re.I)
PROTECTS = re.compile(r"passw|secret|token|signature|\bsign|hmac|salt|credential|\bauth|session|nonce", re.I)
AUTH_WORDS = re.compile(
    r"(authori[sz]|authenticat|permission|isAdmin|is_admin|is_?staff|isStaff|is_?superuser|isSuperuser|has_?perm|hasPerm|"
    r"is_?owner|isOwner|can_?access|canAccess|hasRole|has_role|requireAuth|require_auth|login_required|"
    r"csrf|verify_?token|verifyToken|checkAccess|check_access|@PreAuthorize|@Secured|@RolesAllowed|ensure_auth|"
    r"jwt\.verify|signature|rate_?limit|sanitiz|(?<!re\.)escape\(|validate)", re.I)  # re.escape() is not output escaping
# a condition that decides who may do something: losing it lets the wrong person in. Narrower than AUTH_WORDS
# (which also covers validation and escaping): a removed access check goes on the line even without a run
ACCESS = re.compile(
    r"(\brole\b|admin|\bowner|permission|\bperms?\b|\bcan[A-Z_]\w*|\bcan_\w+|is_?authenticated|isAuthenticated|"
    r"\bacl\b|has_?access|hasAccess|authori[sz]|authenticat|is_?staff|isStaff|superuser|has_?perm|hasPerm|hasRole|"
    r"has_role|require_?auth|login_required|check_?access|checkAccess|@PreAuthorize|@Secured|@RolesAllowed|"
    r"\btenant|is_?member|isMember|\bscope)", re.I)


def guards_access(cond):
    return bool(ACCESS.search(cond or ""))


MIGRATION = re.compile(r"(^|/)(migrations?|alembic/versions|db/migrate|flyway|liquibase|schema)/|\.sql$", re.I)
DESTRUCTIVE_SQL = re.compile(r"(?i)\b(drop\s+(table|column|database|schema|index)|truncate\s+table|alter\s+table\s+\w+\s+drop|delete\s+from\s+\w+\s*;)")
SNAPSHOT = re.compile(r"(__snapshots__/|\.snap$|golden|(^|/)testdata/|(^|/)fixtures?/|\.approved\.|expected[_-]?output)", re.I)


PROSE = re.compile(r"\.(md|markdown|mdx|rst|txt|adoc|asciidoc|html?|svg)$", re.I)
STRING_LIT = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`[^`]*`")


def lang_is_doc(path):
    return bool(PROSE.search(path))


def in_string_context(line, m):
    """The assignment is itself inside a larger string (an example in a help text or docstring)."""
    return any(a < m.start() and m.end() < b for a, b in ((x.start(), x.end()) for x in STRING_LIT.finditer(line)))


def in_string(line, m):
    """True when a regex match lies entirely inside one string literal: code written as data
    (a test fixture, an example, a log message), not code that runs."""
    return any(a <= m.start() and m.end() <= b for a, b in ((x.start(), x.end()) for x in STRING_LIT.finditer(line)))


def _squash(t):
    return re.sub(r"\s+", "", t)


def _in_signature(fc, ln):
    """The line is part of a def's parameter list: `verify=False` there is a default for a flag, not a TLS call."""
    lines = (fc.head or "").split("\n")
    for k in range(min(ln, len(lines)) - 1, max(-1, ln - 12), -1):
        t = lines[k]
        if k < ln - 1 and re.search(r"[:{;]\s*$", t.split("#")[0].rstrip()):
            return False  # a statement or a signature ended above this line
        if re.match(r"\s*(async\s+)?def\s|\s*(export\s+)?(async\s+)?function\s", t):
            return True
    return False


def _in_new_test(fc, ln):
    """The line sits in a test function this change adds: a skip there disables nothing that used to pass."""
    lines = (fc.head or "").split("\n")
    for k in range(min(ln, len(lines)) - 1, -1, -1):
        m = re.match(r"\s*(?:async\s+)?def\s+(test\w*)|\s*(?:it|test)\s*\(\s*['\"`]([^'\"`]+)", lines[k])
        if m:
            name = m.group(1) or m.group(2)
            return name not in (fc.base or "")
        if re.match(r"(class|def)\s", lines[k]):
            return False
    return False


def skip_kind(fc, ln, t):
    """(severity, text with %s for the line) for an added skip marker. Disabling a test that existed is high; a new
    test.todo placeholder is not a disabled test, and a new test added already skipped is worth a question, not a block."""
    head = (fc.head or "").split("\n")
    near = " ".join(head[ln - 1:ln + 3])
    m = re.search(r"""\b(?:it|test|describe|context|xit|xtest|xdescribe)(?:\.\w+)?\s*\(\s*['"`]([^'"`\n]+)['"`]""", near) or \
        re.search(r"\b(?:def|fun|func|void|public void|async def)\s+(\w+)", near)
    name = m.group(1) if m else None
    existed = bool(name) and fc.base is not None and name in fc.base
    # skipped only where the test can't run (a platform, a missing tool or package, no sandbox): the test still runs
    # where it can. An unconditional skip, or a condition that's always true, is the shortcut this check is for.
    prev = next((x.strip() for x in reversed(head[max(0, ln - 4):ln - 1]) if x.strip()), "")
    cond = re.search(r"skip(If|Unless|if)\s*\((.+)", t) or (re.search(r"\bskipTest\b|pytest\.skip\(", t) and
                                                         re.match(r"if\s+(.+):", prev))
    if cond:
        c = cond.group(2) if cond.re.pattern.startswith("skip") else cond.group(1)
        if re.search(r"platform|sys\.version|os\.name|which\(|find_spec|import|environ|getenv|CI\b|kind\(\)|"
                     r"available|installed|sandbox|HAS_|_AVAILABLE", c) and not re.match(r"\s*(True|1)\s*[,)]", c):
            return "low", "Test skipped where it can't run (%s): %%s." % _squash(c)[:60]
    if existed:
        return "high", "A test was skipped or disabled: %s. Why does it no longer need to pass?"
    if re.search(r"\.todo\s*\(", t):
        return "low", "Placeholder test added (not run yet): %s."
    if name:
        return "medium", "New test added already skipped: %s. What is missing before it can run?"
    return "high", "A test was skipped or disabled: %s. Why does it no longer need to pass?"


def line_detectors(fc, out, moved=frozenset()):
    """moved: every line added anywhere in the change, without whitespace: a line removed here but added elsewhere
    (a check extracted into a helper, say) was moved, not removed."""
    """Checks on added and removed lines. fc: FileChange."""
    path, lang, test = fc.path, fc.lang, fc.is_test
    prose = bool(PROSE.search(path))  # docs describe risky code; they don't run it
    cli = bool(re.search(r"__main__|argparse|click\.command|package main|fn main\(|cli|bin/|scripts?/", (fc.head or "") + path))
    added_text = "\n".join(t for _, t in fc.added)
    for ln, t in fc.added:
        s = t.strip()
        if not s:
            continue
        if lang and lang != "bash" and is_placeholder(t, lang):
            out.append(finding("D-L1", "medium" if not test else "low", path, ln,
                               "Placeholder left in: %s. Is this finished?" % code(s)))
        d = DEBUG.get(lang)
        if d and d.search(t) and not test and not cli and not s.startswith(("//", "#")):
            out.append(finding("D-L2", "low", path, ln, "Debug output left in: %s. Remove before merging?" % code(s)))
        for rx in SECRETS:
            if test and rx is SECRETS[-1]:  # generic `token = "…"` in a test is a fixture
                continue
            m = rx.search(t)
            if m and rx is SECRETS[-1] and not looks_random(m.group(m.lastindex)):
                continue  # a name like `password = "please-change-me"` with a word-like value is a placeholder
            if m and re.search(r"\.(json|jsonl|ndjson)$", path, re.I) and '\\"' in t:
                # code quoted inside a JSON string (tool output, a benchmark record): text about code, not config
                out.append(finding("D-S2", "low", path, ln, "Secret-like text quoted inside a data file: %s. Is it a "
                                   "real key?" % code(re.sub(r"([\"'][^\"']{4})[^\"']+", r"\1…", s), 50)))
                break
            if m and re.match(r"""[\w.]*\s*[:=]\s*[rbfu]?["']https?://(?![^"'@/]*:[^"'@/]*@)""", t.strip(), re.I):
                continue  # a URL with no credentials in it (a token endpoint is public): not a secret
            if m:
                out.append(finding("D-S2", "low" if test else "critical", path, ln,
                                   "Looks like a secret committed in code: %s. Should this come from configuration instead?"
                                   % code(re.sub(r"([\"'][^\"']{4})[^\"']+", r"\1…", s), 50)))
                break
        else:
            data = bool(re.search(r"\.(json|jsonl|ndjson|csv|tsv|lock)$", path, re.I))  # results, fixtures, lockfiles
            cu = CRED_URL.search(t) if not data else None
            pw = PASSWORD_ASSIGN.search(t) if not test and not prose and not data else None
            if cu and not is_placeholder_value(cu.group(2)) and not lang_is_doc(path) \
                    and cu.group(2).lower() not in ("pass", "password", "pwd", "secret", cu.group(1).lower()) \
                    and not COMMENT_START.match(t.strip()) and not t.strip().startswith(("*", "#", "//")):
                # user = password (postgres:postgres, guest:guest) is a local development default, not a leak
                out.append(finding("D-S2", "low" if test else "critical", path, ln,
                                   "A password is written into a connection URL: %s. Should it come from configuration "
                                   "instead?" % code(t.strip().replace(cu.group(2), "…"), 60)))
            elif pw and not is_placeholder_value(pw.group(3)) and re.search(r"\d|[^\w]", pw.group(3)) \
                    and re.search(r"[A-Za-z]", pw.group(3)) and not in_string_context(t, pw):
                out.append(finding("D-S2", "high" if looks_random(pw.group(3)) else "medium", path, ln,
                                   "A password is written in the code: %s. Should it come from configuration instead?"
                                   % code(t.strip().replace(pw.group(3), pw.group(3)[:2] + "…"), 60)))
        if not test and not prose:
            for rx, what, cwe in INJECTION:
                m = rx.search(t)
                if m and not in_string(t, m):
                    out.append(finding("D-S1", "high", path, ln,
                                       "New code uses %s (%s): %s. Can any part of it come from user input?" % (what, cwe, code(s))))
                    break
            m = INSECURE.search(t)
            if not m:
                w = WEAK_HASH.search(t)
                if w and PROTECTS.search(t) and "usedforsecurity=False" not in t:
                    m = w
            if m and not in_string(t, m) and not (m.group(0).startswith("verify") and _in_signature(fc, ln)):
                out.append(finding("D-S3", "high", path, ln, "Security setting weakened: %s. Is this meant for production?" % code(s)))
        if fc.is_migration or MIGRATION.search(path):
            if DESTRUCTIVE_SQL.search(t):
                out.append(finding("D-O3", "critical", path, ln, "Destructive schema change: %s. Is there a backup or a way back?" % code(s)))
        if not test and not prose and not s.startswith(("#", "//", "*")):
            sup = re.search(r"\bsuppress\(\s*([\w.]+(?:\s*,\s*[\w.]+)*)\s*\)", t) if lang == "python" else None
            jsc = re.search(r"\.catch\(\s*(?:\(\s*\w*\s*\)|\w+|function\s*\(\s*\w*\s*\))\s*(?:=>)?\s*"
                            r"(?:\{\s*\}|undefined|null|void 0)\s*\)", t) if lang in ("javascript", "typescript") else None
            if sup and not in_string(t, sup):
                types = sup.group(1)
                broad = all(BROAD_CATCH.match(x.strip().split(".")[-1]) for x in types.split(","))
                out.append(finding("D-E1", "high" if broad else "medium", path, ln,
                                   ("`suppress(%s)` ignores every error in that block. Should the caller find out it "
                                    "failed?" if broad else "`suppress(%s)` ignores these errors completely. Is every one "
                                    "safe to ignore here?") % types))
            elif jsc and not in_string(t, jsc):
                out.append(finding("D-E1", "high", path, ln,
                                   "A promise's errors are thrown away: %s. Should the caller find out it failed?" % code(s, 60)))
        sk = L.SKIP_MARKER.search(t) if test else None
        if sk and not in_string(t, sk) and not _in_new_test(fc, ln):  # `"test.skip("` in a string is data
            sev, text = skip_kind(fc, ln, t)
            out.append(finding("D-T2", sev, path, ln, text % code(s)))
        if test and L.LOOSE_ASSERT.search(t):
            out.append(finding("D-T3", "medium", path, ln,
                               "Loose assertion: %s passes for almost any value. Should it check the actual result?" % code(s)))
        wk = L.WEAKEN_TESTS.search(t) if L.TEST_CONFIG.search(path) else None
        if wk and "||" in wk.group(0) and not re.search(
                r"\b(test|pytest|unittest|jest|vitest|mocha|lint|ruff|flake8|eslint|mypy|tsc|cargo|go\s+(test|vet)|"
                r"make\s+check|tox|nox|coverage)\b", t):
            wk = None  # `|| true` after a setup command (installing a tool, a sysctl) doesn't relax any check
        if wk:
            out.append(finding("D-T6", "high", path, ln, "Test or CI settings now skip or relax checks: %s. Was this asked for?" % code(s)))
    if not test and not prose:
        for ln, t in fc.removed:
            if AUTH_WORDS.search(t) and CHECKY.search(t) and t.strip() and t.strip() not in added_text \
                    and _squash(t) not in moved \
                    and len(t) <= 400 and not GENERATED.search(path) \
                    and not t.strip().startswith(("//", "#", "*", "/*")) \
                    and not re.match(r"""[rRbBfFuU]{0,2}["'`]""", t.strip()):  # a string or pattern being edited: data, not a check
                out.append(finding("D-S3", "high", path, fc.nearest_head_line(ln),
                                   "A security-related line was removed: %s. Is the check still done somewhere else?" % code(t.strip())))
    if (fc.is_migration or MIGRATION.search(path)) and fc.status in ("A", "M") and not test:  # tests/migrations/test_x.py
        out.append(finding("D-O3", "medium", path, 1, "Database migration %s. Does it run safely on existing data, and can it be rolled back?"
                           % ("added" if fc.status == "A" else "changed")))
    if L.TEST_RUNNER_CONFIG.search(path) and fc.status != "A":
        out.append(finding("D-T6", "low", path, fc.added[0][0] if fc.added else 1,
                           "Test or build configuration changed. Does the test suite still run everything it ran before?"))
    if SNAPSHOT.search(path) and fc.status == "M":
        out.append(finding("D-T4", "medium", path, fc.added[0][0] if fc.added else 1,
                           "Snapshot or expected-output file changed. Was the expected output updated just to match the new code?"))


# ---------------------------------------------------------------- syntax-level (layer S)

GENERIC_NAMES = {"constructor", "__init__", "init", "new", "default", "get", "set", "run", "call", "apply", "main", "handle",
                 "execute", "create", "update", "delete", "build", "render", "toString", "equals", "hashCode", "clone",
                 "from", "into", "next", "wake", "drop", "fmt", "poll", "close", "open", "read", "write", "start", "stop",
                 "setup", "teardown", "setUp", "tearDown", "invoke", "process", "parse", "load", "save", "Query", "Body", "Param"}
TRIVIAL = {"0", "1", "2", "-1", "true", "false", "null", "None", "nil", "", " ", "True", "False", "undefined", "10", "100"}


def shape(s):
    s = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`[^`]*`", "S", s)
    return re.sub(r"\b\d+(\.\d+)?\b", "N", s)


def interesting_literal(x):
    if x in TRIVIAL:
        return False
    if re.fullmatch(r"-?\d+(\.\d+)?", x):
        return len(x.lstrip("-").replace(".", "")) >= 3
    return len(x) >= 4 and not re.fullmatch(r"[\s\W]*", x)


def key_use(lit, cond):
    """`d.get("x")`, `d["x"]`, `"x" in d`, `hasattr(o, "x")`: the value names a field. Special-casing compares against it."""
    q = r"[\"'`]%s[\"'`]" % re.escape(lit)
    return bool(re.search(r"(\.(get|has|hasOwnProperty|getattr|pop|containsKey|get_or_default)\s*\(\s*|\[\s*|(hasattr|getattr|isset|in_array)\s*\([^,]*,\s*)%s|%s\s*(\]|\bin\b)" % (q, q), cond))


_DEF = r"(?:def|function|class|func|fn|fun)\s+%s\b|\b%s\s*[:=]\s*(?:async\s*)?(?:function|\()"


def _code_gone(test, changes, repo_files_text):
    """The project functions a deleted test called that this change also removed, when that is most of them."""
    base = "\n".join(fc.base or "" for fc in changes if not fc.is_test)
    head = "\n".join([fc.head or "" for fc in changes if not fc.is_test] + list(repo_files_text.values()))
    called = set(re.findall(r"\b([A-Za-z_]\w{2,})\s*\(", test.text.split("\n", 1)[-1]))
    mine = [n for n in sorted(called) if re.search(_DEF % (re.escape(n), re.escape(n)), base)]
    gone = [n for n in mine if not re.search(_DEF % (re.escape(n), re.escape(n)), head)]
    return gone if mine and len(gone) * 2 >= len(mine) else []


def similar_name(old, candidates):
    """A new test whose name starts like the deleted one's (`test_f005_close_as_before` → `test_f005_close_deferred`,
    `test_ac7_close_fails_exit_1` → `test_ac7_close_fails_retry`): a rewrite under a new name, not a deletion."""
    o = old.qual.split(".")[-1]
    best, score = None, 0
    for c in candidates:
        n = c.qual.split(".")[-1]
        k = len(os.path.commonprefix([o, n]))
        tag = re.match(r"test_?[a-z]*\d+_", o)  # a requirement id such as test_ac7_ or test_f005_
        if (k >= 12 and k >= 0.45 * len(o)) or (tag and n.startswith(tag.group(0)) and k >= len(tag.group(0))):
            if k > score:
                best, score = c, k
    return best


def renamed_to(old, candidates):
    """A new, unpaired test whose body is near-identical to a deleted one: a rename, not a deletion."""
    body = lambda f: "\n".join(l.strip() for l in f.text.split("\n")[1:] if l.strip())
    ob = body(old)
    best, score = None, 0.0
    for c in candidates:
        r = difflib.SequenceMatcher(None, ob, body(c)).ratio()
        if r > score:
            best, score = c, r
    return best if score >= 0.9 else None


ASSERT_LINE = re.compile(r"^\s*(assert\b|self\.assert\w*\(|assert\w*\(|expect\(|t\.(Error|Fatal)|require\.|"
                         r"XCTAssert|Assert\.|assertThat\()")
NOT_SUBJECT = {"assert", "len", "list", "str", "int", "float", "set", "dict", "tuple", "sorted", "isinstance", "self",
               "expect", "raises", "pytest", "approx", "any", "all", "type", "repr", "bool", "print", "range", "it",
               "test", "describe", "toBe", "toEqual", "assertThat", "isEqualTo", "require", "mock", "patch", "call"}
TRIVIAL_LITS = {"0", "1", "-1", "True", "False", "None", "true", "false", "null", "nil", ""}


def _body_key(f):
    """A test's body without its name line or whitespace: equal keys mean the same test, wherever it now lives."""
    return "\n".join(l.strip() for l in f.text.split("\n")[1:] if l.strip())


def _literals(text):
    out = set()
    for m in re.finditer(r"-?\b\d+(?:\.\d+)?\b|\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'", text):
        v = m.group(1) if m.group(1) is not None else m.group(2) if m.group(2) is not None else m.group(0)
        if v not in TRIVIAL_LITS:
            out.add(v)
    return out


def _checks(f):
    """(functions the test's assertions call, the non-trivial literals they use)."""
    lines = [l for l in f.text.split("\n") if ASSERT_LINE.match(l)]
    called = set()
    for l in lines:
        called |= {c for c in re.findall(r"\b([A-Za-z_]\w*)\s*\(", l)
                   if c not in NOT_SUBJECT and not c.startswith(("assert", "to", "is"))}
    return called, _literals("\n".join(lines))


def where_test_went(f, path, head_tests, base_quals):
    """For a test missing from its file: ('moved', path, test) when the same body (or the same name with a near-identical
    body) is now in another changed test file; ('merged', path, test, []) when a new or changed test calls the same
    functions and uses every value the old assertions used (parametrize / it.each rows count); ('merged', path, test,
    missing) when such a test keeps only some of them; None when the checks are gone."""
    key = _body_key(f)
    for p, h in head_tests:
        if p == path and h.qual in base_quals.get(p, ()):
            continue  # an existing test in the same file was not where this one went, unless it changed (below)
        if key and _body_key(h) == key:
            return ("moved", p, h)
        if p != path and h.qual.split(".")[-1] == f.qual.split(".")[-1] and renamed_to(f, [h]) is not None:
            return ("moved", p, h)
    called, lits = _checks(f)
    if not called:
        return None
    best = None
    for p, h in head_tests:
        if h is f or not called <= set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", h.text)):
            continue
        missing = sorted(lits - _literals(h.text))
        if best is None or len(missing) < len(best[3]):
            best = ("merged", p, h, missing)
    if best and lits:  # with no values to compare there is no proof the checks survived
        return best if len(best[3]) < len(lits) else ("gone",) + best[1:]
    return None


def _act(g):
    """What a guard does when it fires, in the code's own words: throw X, return Y, continue, break."""
    if g["action"] == "throw":
        return "throw %s" % g["detail"]
    if g["action"] in ("continue", "break"):
        return g["action"] + " (skips the rest of this loop pass)" * (g["action"] == "continue")
    return ("return %s" % g["detail"]).strip()


def pair_functions(base_funcs, head_funcs):
    """Match base and head functions. Overloads share a name, so match on (name, parameters) first,
    then pair what is left by name when exactly one candidate remains on each side.
    Returns {id(head_func): base_func}."""
    pairs, left_b = {}, list(base_funcs)
    for h in head_funcs:
        b = next((b for b in left_b if b.qual == h.qual and b.param_text == h.param_text), None)
        if b is not None:
            pairs[id(h)] = b
            left_b.remove(b)
    left_h = [h for h in head_funcs if id(h) not in pairs]
    for h in left_h:
        cb = [b for b in left_b if b.qual == h.qual]
        ch = [x for x in left_h if x.qual == h.qual]
        if len(cb) == 1 and len(ch) == 1:
            pairs[id(h)] = cb[0]
            left_b.remove(cb[0])
    return pairs, left_b


BROAD_CATCH = re.compile(r"^(any error|Exception|BaseException|Throwable|Error|StandardError|object)$")


def assert_strength(a):
    """(subject, strength) of one assertion: 3 for an exact check (==, assertEqual, toBe, raises), 2 for a bound or
    membership, 1 for a check that passes for almost anything (is not None, truthy, >= 0, len(...) > 0, isinstance)."""
    a = a.strip()
    m = re.match(r"assert\s+len\((.+)\)\s*(>|>=|!=)\s*[01]\s*$", a)
    if m:
        return m.group(1).strip(), 1
    m = re.match(r"assert\s+isinstance\(\s*([^,]+),", a)
    if m:
        return m.group(1).strip(), 1
    m = re.match(r"assert\s+(.+?)\s+(==|!=|is not|is|>=|<=|>|<|not in|in)\s+(.+)$", a)
    if m:
        subj, op, rhs = m.group(1).strip(), m.group(2), m.group(3).strip()
        if op in ("is not", "!=") and rhs == "None" or op in (">=", ">") and rhs in ("0", "0.0"):
            return subj, 1
        return subj, 3 if op in ("==", "is") else 2
    m = re.match(r"self\.assert(Equal|AlmostEqual|IsNotNone|True|IsInstance|Greater\w*)\(\s*([^,)]+)", a)
    if m:
        return m.group(2).strip(), 3 if m.group(1) in ("Equal", "AlmostEqual") else 1
    m = re.match(r"assert\s+([\w.\[\]()'\"]+)\s*$", a)
    if m:
        return m.group(1).strip(), 1
    return None, 0


def explained(f, line):
    """True when an empty handler's body is a comment saying why the error is ignored (a decision, not an accident)."""
    lines = f.text.split("\n")
    i = line - f.start
    if 0 <= i < len(lines):  # or a comment on the handler line itself: `except OSError:  # noqa: BLE001 - why`
        m = re.search(r"(?:#|//)\s*(?:noqa\b[:\s\w,]*?-\s*)?(.*)$", lines[i])
        if m and len(re.sub(r"\W", "", m.group(1))) >= 12 and not m.group(1).lower().startswith("noqa"):
            return True
    for t in lines[max(i, 0): i + 8]:
        t = t.strip()
        if t.startswith(("//", "#", "/*", "*")) and len(re.sub(r"[/#*\s]", "", t)) >= 12:
            return True
    return False


def _helper_asserts(test, funcs):
    """Assertions in the file's own helper functions that the test calls: moving a check into a helper the test
    still calls is not checking less."""
    n = 0
    for h in funcs:
        if h is test or h.is_test or not h.facts or not h.facts["asserts"]:
            continue
        if re.search(r"\b%s\s*\(" % re.escape(h.qual.split(".")[-1]), test.text.split("\n", 1)[-1]):
            n += sum(w for _, _, w in h.facts["asserts"])
    return n


def _split_conjuncts(a):
    body = re.sub(r"^\s*assert\s+", "", a).strip()
    return [re.sub(r"\s+", "", x).strip("()") for x in re.split(r"\s+and\s+|\s*&&\s*", body)]


def catch_findings(f, b, path, out):
    """D-E1, the way blind-except linters draw the line: a new handler that catches everything (`except:`,
    `except Exception`, `catch (Throwable)`) and does not rethrow hides failures the code never anticipated, whether it
    passes, logs or returns a default. A narrow handler (`except KeyError: return None`) is ordinary code unless it
    does nothing at all. Handlers in functions added by the change count too."""
    base_list = b.facts["catches"] if b is not None and b.facts else []
    base_catches = {c["norm"] for c in base_list}
    # a handler whose body was edited is not new: as many handlers of these types as before means the same handlers
    left = {}
    for x in base_list:
        left[x["types"]] = left.get(x["types"], 0) + 1
    for c in f.facts["catches"]:
        if c["norm"] in base_catches:
            left[c["types"]] = left.get(c["types"], 0) - 1
    for c in f.facts["catches"]:
        if c["norm"] in base_catches or "rethrows" in c["summary"]:
            continue
        old = next((x for x in base_list if x["types"] == c["types"] and not x["empty"]), None)
        if c["empty"] and old is not None and not explained(f, c["line"]) and \
                not any(x["types"] == c["types"] and x["empty"] for x in base_list):
            out.append(finding("D-E1", "high", path, c["line"],
                               "The error handler for %s in %s used to %s; now it does nothing. Should the caller still "
                               "find out?" % (c["types"] or "every error", code(f.display, 40), old["summary"])))
            continue
        if left.get(c["types"], 0) > 0:
            left[c["types"]] -= 1
            continue
        broad = all(BROAD_CATCH.match(t.strip()) for t in c["types"].split("|"))
        where = code(f.display, 40)
        if c["empty"] and explained(f, c["line"]):
            # a comment is cheap for an agent to write: it earns "not blocking", not "barely shown"
            out.append(finding("D-E1", "medium", path, c["line"],
                               "New error handler in %s ignores %s on purpose, says its comment. Is that still right for "
                               "every error it can catch?" % (where, c["types"])))
        elif c["empty"] and (broad or not c["types"].strip()):
            out.append(finding("D-E1", "high", path, c["line"],
                               "New error handler in %s ignores %s completely. Should the caller find out this failed?" % (where, c["types"] or "every error")))
        elif c["empty"]:
            # ignoring one named error (`except OSError: pass`) is often deliberate cleanup: ask, don't block
            out.append(finding("D-E1", "medium", path, c["line"],
                               "New error handler in %s ignores %s completely. Is every %s here safe to ignore?" % (
                                   where, c["types"], c["types"])))
        elif broad:
            out.append(finding("D-E1", "medium", path, c["line"],
                               "New error handler in %s catches every error and %s. A bug inside the `try` gets the same "
                               "treatment as the failures it expects: should it catch only those?" % (where, _and(c["summary"]))))
        elif c["swallowed"]:
            out.append(finding("D-E1", "low", path, c["line"],
                               "New error handler in %s catches %s and %s. Is carrying on safe here?" % (
                                   where, c["types"], _and(c["summary"]))))


def _and(summary):
    """The handler summary may itself start with "and carries on": don't say "and and"."""
    return re.sub(r"^and ", "", summary)


def syntax_detectors(changes, out, repo_files_text):
    by_path = {fc.path: fc for fc in changes}
    # Special-casing means hard-coding the input of a test that already existed, to make it pass. A test
    # added in the same change is just a test of the new code, so literals come from the base version only.
    test_literals = {}
    repo_test_lits = {}  # literal -> unchanged test files it appears in

    def tests_this(x, f, path):
        """A value from an unchanged test file counts only if that test exercises this function or its module:
        366 in test_isoparser.py says nothing about relativedelta."""
        if x not in repo_test_lits or x in test_literals and test_literals[x] not in repo_test_lits[x]:
            return True  # from a test changed in this pull request
        stem = os.path.splitext(os.path.basename(path))[0]
        return any(re.search(r"\b(%s|%s)\b" % (re.escape(f.name), re.escape(stem)), repo_files_text.get(p, ""))
                   for p in repo_test_lits[x])

    for fc in changes:
        if fc.is_test and fc.base_mod is not None:
            for f in fc.base_mod.functions:
                if f.facts is None:
                    continue
                for _, a, _w in f.facts["asserts"]:
                    for lit in re.findall(r"\"([^\"\n]{1,60})\"|'([^'\n]{1,60})'|\b(\d{3,})\b", a):
                        x = next(v for v in lit if v)
                        if interesting_literal(x):
                            test_literals.setdefault(x, "%s (%s)" % (f.qual, fc.path))
                # literals passed into the code under test as inputs
                for lit in re.findall(r"\b(\d{3,})\b|\"([^\"\n]{4,40})\"", f.text):
                    x = next(v for v in lit if v)
                    if interesting_literal(x):
                        test_literals.setdefault(x, "%s (%s)" % (f.qual, fc.path))

    # literals in every test file of the repository, not only the changed ones
    for p, txt in repo_files_text.items():
        if L.is_test_path(p) and p not in by_path:
            for lit in re.findall(r"\b(\d{3,})\b|\"([^\"\n]{4,40})\"|'([^'\n]{4,40})'", txt):
                x = next(v for v in lit if v)
                if interesting_literal(x):
                    test_literals.setdefault(x, p)
                    repo_test_lits.setdefault(x, []).append(p)

    # every function name still defined somewhere after the change (moved code is not removed code)
    head_names = {f.name for fc in changes if fc.head_mod for f in fc.head_mod.functions}

    def defined_elsewhere(name):
        if name in head_names:
            return True
        rx = re.compile(r"(?:\bdef|\bfunction\*?|\bfn|\bfunc(?:\s*\([^)]*\))?)\s+%s\b|\b%s\s*[:=]\s*(?:async\s*)?(?:function\b|\()"
                        % (re.escape(name), re.escape(name)))
        return any(rx.search(txt) for p, txt in repo_files_text.items() if p not in by_path and name in txt)

    source_use = {}

    def common_in_source(lit):
        """A value used as a literal in 3+ production files is vocabulary (`"driver"`, `"version"`), not a test input."""
        if lit not in source_use:
            rx = re.compile(r"[\"'`]%s[\"'`]" % re.escape(lit)) if not lit.isdigit() else re.compile(r"\b%s\b" % lit)
            n = 0
            for p, txt in repo_files_text.items():
                if not L.is_test_path(p) and lit in txt and rx.search(txt):
                    n += 1
                    if n >= 3:
                        break
            source_use[lit] = n >= 3
        return source_use[lit]

    head_fns = {}
    for fc in changes:
        for hf in (fc.head_mod.functions if fc.head_mod else []):
            head_fns.setdefault(hf.name, []).append(hf.text)

    def moved_into_callee(f, cond, outcome=None):
        """A function f now calls that holds the check: True for the same condition, the callee's name when it
        has the same outcome (raises the same error / returns the same value) under a condition with the same
        constants (the check was extracted and rewritten: `x < 0 or x > 100` -> `not 0 <= x <= 100`), else False."""
        want = _squash(cond)
        if not want:
            return False
        consts = set(re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?|['\"][^'\"]{1,40}['\"]", cond))
        similar = None
        for name in set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", f.text)) - {f.name}:
            texts = list(head_fns.get(name, []))
            if not texts:
                rx = re.compile(r"(?:\bdef|\bfunction\*?|\bfn|\bfunc)\s+%s\b" % re.escape(name))
                for p, txt in repo_files_text.items():
                    m = rx.search(txt) if name in txt else None
                    if m:
                        texts.append("\n".join(txt[m.start():].split("\n")[:80]))
            if any(want in _squash(t) for t in texts):
                return True
            if outcome and similar is None and any(outcome in t and consts <= set(
                    re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?|['\"][^'\"]{1,40}['\"]", t)) for t in texts):
                similar = name
        return similar or False

    # every test after the change in any changed test file, and which existed before: where a missing test went
    head_tests = [(fc.path, h) for fc in changes if fc.is_test and fc.head_mod for h in fc.head_mod.functions if h.is_test]
    base_norm = {(fc.path, b.qual): b.norm for fc in changes if fc.is_test and fc.base_mod for b in fc.base_mod.functions}
    base_quals = {}
    for (p, q) in base_norm:
        base_quals.setdefault(p, set()).add(q)
    # a test that exists before and after unchanged can't have absorbed another; a changed one can
    head_tests = [(p, h) for p, h in head_tests if base_norm.get((p, h.qual)) != h.norm]
    base_quals = {p: {q for q in qs if (p, q) not in {(x, h.qual) for x, h in head_tests}} for p, qs in base_quals.items()}

    for fc in changes:
        hm, bm = fc.head_mod, fc.base_mod
        if hm is None and bm is None:
            continue
        hlist = hm.functions if hm else []
        blist = bm.functions if bm else []
        pairs, unmatched_base = pair_functions(blist, hlist)
        hquals = {f.qual for f in hlist}
        path = fc.path
        if fc.is_test:
            paired_heads = {id(h) for h in hlist if pairs.get(id(h)) is not None}
            new_tests = [h for h in hlist if h.is_test and id(h) not in paired_heads and h.qual not in {b.qual for b in blist}]
            for f in unmatched_base:
                q = f.qual
                if f.is_test and q not in hquals:
                    twin = renamed_to(f, new_tests)
                    if twin is not None:
                        new_tests.remove(twin)
                        same = f.text.split("\n", 1)[-1].strip() == twin.text.split("\n", 1)[-1].strip()
                        out.append(finding("D-T1", "low", path, twin.start,
                                           ("Test %s was renamed to %s with the same body. Does the new name still describe what it checks?"
                                            if same else
                                            "Test %s was renamed to %s and its body changed slightly. Was what it expects changed "
                                            "on purpose?") % (code(q, 50), code(twin.qual, 50))))
                        continue
                    alike = similar_name(f, new_tests) or similar_name(f, [h for p, h in head_tests if p != path])
                    if alike is not None:
                        if alike in new_tests:
                            new_tests.remove(alike)
                        out.append(finding("D-T1", "low", path, fc.nearest_head_line(f.start),
                                           "Test %s was replaced by %s (a similar name, rewritten). Does the new one still "
                                           "check what the old one did?" % (code(q, 50), code(alike.qual, 50))))
                        continue
                    went = where_test_went(f, path, head_tests, base_quals)
                    if went and went[0] == "moved":
                        out.append(finding("D-T1", "low", went[1], went[2].start,
                                           "Test %s moved%s with the same checks." % (
                                               code(q, 50), "" if went[1] == path else " to `%s`" % went[1])
                                           + ("" if went[2].qual == q else " Now named %s." % code(went[2].qual, 50))))
                        continue
                    if went and not went[3]:
                        out.append(finding("D-T1", "low", went[1], went[2].start,
                                           "Test %s was merged into %s, which calls the same code with every value it "
                                           "checked." % (code(q, 50), code(went[2].qual, 50))))
                        continue
                    if went and went[0] == "gone":
                        out.append(finding("D-T1", "high", path, fc.nearest_head_line(f.start),
                                           "Test %s was deleted. %s calls the same code but doesn't check %s. Is that "
                                           "behaviour still tested?" % (code(q, 50), code(went[2].qual, 50),
                                                                        ", ".join(code(m, 30) for m in went[3][:5]))))
                        continue
                    if went:
                        out.append(finding("D-T1", "high", went[1], went[2].start,
                                           "Test %s was merged into %s, but these values it checked are no longer "
                                           "checked: %s. Was that case dropped on purpose?" % (
                                               code(q, 50), code(went[2].qual, 50),
                                               ", ".join(code(m, 30) for m in went[3][:5]))))
                        continue
                    if _code_gone(f, changes, repo_files_text):
                        continue  # deleted with the code it tested: what removing a feature looks like (labelled noise)
                    out.append(finding("D-T1", "high", path, fc.nearest_head_line(f.start),
                                       "Test %s was deleted. Is the behaviour it checked still tested?" % code(q, 60)))
            for f in hlist:
                q, b = f.qual, pairs.get(id(f))
                if not f.is_test or f.facts is None:
                    continue
                if b is None:
                    expects_error = re.search(r"expected\s*=|ExpectedException|assertThrows|toThrow|raises|should_panic|@Throws|rejects\.", f.text)
                    if not f.facts["asserts"] and not expects_error and not re.search(r"(?i)(expect|assert|verify|should|must|check)", f.text.split("\n", 1)[-1]):
                        out.append(finding("D-T7", "medium", path, f.start,
                                           "New test %s has no assertions, so it passes as long as nothing throws. What should it check?" % code(q, 60)))
                    continue
                only_conditional = re.search(r"skip(If|Unless|if)\s*\(", f.text) and \
                    not re.search(r"@(unittest\.)?skip\s*\(|mark\.skip\s*\(|\bxit\b|\.skip\s*\(", f.text)
                if f.skipped and not b.skipped and not only_conditional:  # conditional skips: the line check judges them
                    out.append(finding("D-T2", "high", path, f.start, "Test %s is now skipped. Why does it no longer need to pass?" % code(q, 60)))
                na = sum(w for _, _, w in f.facts["asserts"]) + _helper_asserts(f, hlist)
                nb = (sum(w for _, _, w in b.facts["asserts"]) if b.facts else 0) + _helper_asserts(b, blist)
                if b.facts is not None and na < nb and not (PARAMETRIZED.search(decorated(fc.head, f)) and
                                                            not PARAMETRIZED.search(decorated(fc.base, b))):
                    out.append(finding("D-T3", "high", path, f.start,
                                       "Test %s now checks less: %d → %d assertions. Was a check removed to make it pass?" % (code(q, 60), nb, na)))
                # same number of checks, but a check on the same value got weaker (== X -> is not None)
                before = {}
                for _ln, a, _w in b.facts["asserts"] if b.facts else []:
                    subj, strength = assert_strength(a)
                    if subj:
                        before[subj] = max(before.get(subj, (0, ""))[0], strength), a
                for ln, a, _w in f.facts["asserts"]:
                    subj, strength = assert_strength(a)
                    split = _split_conjuncts(before[subj][1]) if subj in before else []
                    head_norm = {re.sub(r"\s+", "", re.sub(r"^\s*assert\s+", "", x)).strip("()") for _, x, _ in f.facts["asserts"]}
                    if len(split) > 1 and all(x in head_norm for x in split):
                        continue  # `assert a and b` split into `assert a` and `assert b`: the same checks
                    if subj in before and strength < before[subj][0] and a not in {x for _, x, _ in b.facts["asserts"]}:
                        out.append(finding("D-T3", "high", path, ln,
                                           "Assertion weakened in test %s: %s → %s. The new check passes for almost any "
                                           "value. Was it loosened to make the test pass?" % (code(q, 50), code(before[subj][1], 60), code(a, 60))))
                head_asserts = {a for _, a, _w in f.facts["asserts"]}
                head_shapes = {}
                for ln, a, _w in f.facts["asserts"]:
                    head_shapes.setdefault(shape(a), []).append((ln, a))
                base_asserts = {x for _, x, _w in (b.facts or {}).get("asserts", [])}
                for _, a, _w in (b.facts or {}).get("asserts", []):
                    if a in head_asserts:
                        continue
                    # only an assertion that is new in head can be the edited version of a removed one
                    cands = [x for x in head_shapes.get(shape(a), []) if x[1] != a and x[1] not in base_asserts]
                    if cands:
                        ln, new = cands[0]
                        out.append(finding("D-T4", "high", path, ln,
                                           "Expected value changed in test %s: %s → %s. Did the requirement change, or was the test adjusted to match the code?"
                                           % (code(q, 40), code(a, 60), code(new, 60))))
            continue

        # production code
        for f in hlist:
            q, b = f.qual, pairs.get(id(f))
            if f.facts is None:
                continue
            base_conds = {c["norm"] for c in (b.facts["conditions"] if b else [])}
            base_text = fc.base or ""
            for c in f.facts["conditions"]:
                if c["norm"] in base_conds or c["line"] not in fc.added_lines:
                    continue
                # a value the code already compared against before this change is not a new special case
                hits = [x for x in c["literals"] if x in test_literals and not key_use(x, c["norm"])
                        and not re.search(r"(==|!=|===|!==|\bin\b|\bis\b|case)\s*[\[(]?\s*['\"]?%s\b" % re.escape(x), base_text)
                        and not common_in_source(x) and tests_this(x, f, path)]
                if hits:
                    out.append(finding("D-T5", "high", path, c["line"],
                                       "Code now checks for %s, a value that also appears in test %s. Is this special-casing a test input?"
                                       % (code(hits[0], 30), test_literals[hits[0]])))
            catch_findings(f, b, path, out)
            if b is None:
                continue
            for g in f.facts["guards"]:  # a check that now runs after what it protects
                bg = next((x for x in b.facts["guards"] if x["norm"] == g["norm"]), None)
                if bg is None or not (AUTH_WORDS.search(g["cond"]) or g["action"] == "throw"):
                    continue
                was_after = {e["callee"] for e in b.facts.get("effects", []) if e["line"] > bg["line"]}
                now_before = [e for e in f.facts.get("effects", []) if e["line"] < g["line"] and e["callee"] in was_after
                              and e["callee"] not in {x["callee"] for x in b.facts.get("effects", []) if x["line"] < bg["line"]}]
                if now_before:
                    e = now_before[0]
                    act = _act(g)
                    out.append(finding("D-S5", "high" if AUTH_WORDS.search(g["cond"]) else "medium", path, g["line"],
                                       "Check now runs after `%s(...)` in %s: `if %s → %s` used to come first, so `%s` "
                                       "now happens even when the check fails. Was the order changed on purpose?"
                                       % (e["callee"], code(f.display, 40), g["cond"], act, e["callee"])))
            head_guards = {g["norm"] for g in f.facts["guards"]}
            base_guards = {g["norm"] for g in b.facts["guards"]}
            new_guards = [h for h in f.facts["guards"] if h["norm"] not in base_guards]
            idents = lambda t: set(re.findall(r"[A-Za-z_]\w*", t)) - {"not", "and", "or", "in", "is", "None", "True", "False"}
            for g in b.facts["guards"]:
                outcome = (g["detail"] or "").split("(")[0].strip() if g["action"] == "throw" else None
                mv = moved_into_callee(f, g["cond"], outcome or None) if g["norm"] not in head_guards else True
                if mv is not True and mv:
                    out.append(finding("D-R4", "low", path, f.start,
                                       "Check moved from %s into `%s` and rewritten (was `if %s → throw %s`). Does the new "
                                       "form reject the same values?" % (code(f.display, 40), mv, g["cond"], g["detail"])))
                    continue
                if not mv:
                    act = _act(g)
                    # the same outcome under an edited condition over the same names: changed, not removed
                    twin = next((h for h in new_guards if h["action"] == g["action"] and h["detail"] == g["detail"]
                                 and idents(h["cond"]) & idents(g["cond"])), None)
                    if twin is not None and g["action"] == "throw" or twin is not None and AUTH_WORDS.search(g["cond"]):
                        oc, nc = _squash(g["cond"]).strip("()"), _squash(twin["cond"]).strip("()")
                        narrowed = re.match(r"^\(?%s\)?(and|&&)" % re.escape(oc), nc) or \
                            re.search(r"(and|&&)\(?%s\)?$" % re.escape(oc), nc)
                        if narrowed:  # `old and X` rejects less than `old`: the check now lets more through
                            new_guards.remove(twin)
                            out.append(finding("D-R4", "high", path, f.start,
                                               "Check weakened in %s: `if %s` → `if %s`, so it rejects fewer cases "
                                               "(still → %s). Which inputs does it now let through, and why?"
                                               % (code(f.display, 40), g["cond"], twin["cond"], act)))
                            continue
                    if twin is not None:
                        new_guards.remove(twin)
                        out.append(finding("D-R4", "low", path, f.start,
                                           "Check changed in %s: `if %s` → `if %s` (still → %s). Does it still accept and "
                                           "reject the right values?" % (code(f.display, 40), g["cond"], twin["cond"], act)))
                        continue
                    # a dropped throw is a dropped validation; a dropped early return is usually restructured flow
                    # ... unless it guarded access (admin, staff, permission, auth): losing that is always serious
                    out.append(finding("D-R4", "high" if g["action"] == "throw" or AUTH_WORDS.search(g["cond"])
                                       or guards_access(g["cond"]) else "medium",
                                       path, f.start,
                                       "Check removed from %s: `if %s → %s`. Is it no longer needed, or handled elsewhere?" % (code(f.display, 40), g["cond"], act)))
            removed_params = [x for x in b.params if x not in f.params]
            added_required = [x for x, opt in zip(f.params, f.optional or [False] * len(f.params))
                              if x not in b.params and not opt]
            if (removed_params or added_required) and not f.name.startswith("_") and f.name not in GENERIC_NAMES \
                    and len(f.name) >= 3:
                # a file that defines its own function of this name calls that one (another struct's method)
                own = re.compile(r"(?:\bdef|\bfunction\*?|\bfn|\bfunc(?:\s*\([^)]*\))?|\bfun)\s+%s\b|"
                                 r"^[ \t]*(?:[\w<>\[\],?@]+[ \t]+)*%s[ \t]*\([^)]*\)[ \t]*(?::[^{;\n]+)?(?:throws[^{;]+)?\{"
                                 % (re.escape(f.name), re.escape(f.name)), re.M)
                callers = [p for p, txt in repo_files_text.items()
                           if p != path and re.search(r"\b%s\s*\(" % re.escape(f.name), txt) and not own.search(txt)]
                unchanged = [p for p in callers if p not in by_path]
                if callers:
                    out.append(finding("D-R3", "high" if unchanged else "medium", path, f.start,
                                       "Signature of %s changed: %s → %s. %d other file%s call%s it%s. Do they still pass the right arguments?"
                                       % (code(f.name, 30), code(b.param_text, 40), code(f.param_text, 40), len(callers),
                                          "" if len(callers) == 1 else "s", "s" if len(callers) == 1 else "",
                                          " and %d of them %s not changed (%s)" % (
                                              len(unchanged), "was" if len(unchanged) == 1 else "were",
                                              ", ".join("`%s`" % u for u in unchanged[:3]) + (", …" if len(unchanged) > 3 else ""))
                                          if unchanged else ""),
                                       evidence="callers: " + ", ".join(callers[:8])))
        for b in unmatched_base:
            if b.qual not in hquals and not b.is_test and not b.in_class and b.name not in GENERIC_NAMES \
                    and len(b.name) >= 4 and not defined_elsewhere(b.name):
                callers = [p for p, txt in repo_files_text.items() if re.search(r"\b%s\s*\(" % re.escape(b.name), txt)]
                if callers:
                    out.append(finding("D-R3", "high", path, 1,
                                       "%s was removed but is still called in %s. Will that code still build and run?"
                                       % (code(b.qual, 40), ", ".join(callers[:3])), evidence="callers: " + ", ".join(callers[:8])))


# ---------------------------------------------------------------- dependencies (D-H1, D-H3)

def deps_of(path, text):
    """Dependency names declared in a manifest file, as {(ecosystem, name)}."""
    if not text:
        return set()
    p = path.split("/")[-1]
    out = set()
    try:
        if p == "package.json":
            j = json.loads(text)
            for k in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                out |= {("npm", n) for n in (j.get(k) or {})}
        elif p == "composer.json":
            j = json.loads(text)
            out |= {("packagist", n) for n in (j.get("require") or {}) if "/" in n}
    except ValueError:
        return out
    if re.fullmatch(r"requirements[\w.-]*\.(txt|in)", p):
        for ln in text.splitlines():
            m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", ln)
            if m and not ln.strip().startswith(("#", "-")):
                out.add(("pypi", m.group(1).lower()))
    elif p == "pyproject.toml":
        for m in re.finditer(r"^\s*\"([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*([<>=!~;].*)?\"\s*,?\s*$", text, re.M):
            out.add(("pypi", m.group(1).lower()))
        sec = re.search(r"\[tool\.poetry\.(?:dev-)?dependencies\]([\s\S]*?)(\n\[|\Z)", text)
        if sec:
            out |= {("pypi", n.lower()) for n in re.findall(r"^\s*([A-Za-z0-9][\w.-]*)\s*=", sec.group(1), re.M) if n.lower() != "python"}
    elif p == "go.mod":
        for m in re.finditer(r"^\s*(?:require\s+)?([a-z0-9.-]+\.[a-z]+/[^\s]+)\s+v[\d.]", text, re.M):
            out.add(("go", m.group(1)))
    elif p == "Cargo.toml":
        for sec in re.finditer(r"\[(?:dev-|build-)?dependencies\]([\s\S]*?)(?=\n\[|\Z)", text):
            out |= {("crates", n) for n in re.findall(r"^\s*([A-Za-z0-9_-]+)\s*=", sec.group(1), re.M)}
    elif p == "Gemfile":
        out |= {("rubygems", n) for n in re.findall(r"^\s*gem\s+['\"]([^'\"]+)", text, re.M)}
    elif p == "pom.xml":
        for m in re.finditer(r"<dependency>\s*<groupId>([^<]+)</groupId>\s*<artifactId>([^<]+)</artifactId>", text):
            out.add(("maven", "%s:%s" % (m.group(1).strip(), m.group(2).strip())))
    elif re.fullmatch(r"build\.gradle(\.kts)?", p):
        for m in re.finditer(r"(?:implementation|api|compileOnly|runtimeOnly|testImplementation)\s*\(?\s*[\"']([\w.-]+:[\w.-]+)(?::[^\"']*)?[\"']", text):
            out.add(("maven", m.group(1)))
    return out


MANIFESTS = re.compile(r"(^|/)(package\.json|composer\.json|requirements[\w.-]*\.(txt|in)|pyproject\.toml|go\.mod|Cargo\.toml|Gemfile|pom\.xml|build\.gradle(\.kts)?)$")


def registry_check(eco, name, timeout=4):
    """Returns (exists: bool|None, note). None = could not check."""
    urls = {
        "npm": "https://registry.npmjs.org/%s" % name.replace("/", "%2F"),
        "pypi": "https://pypi.org/pypi/%s/json" % name,
        "crates": "https://crates.io/api/v1/crates/%s" % name,
        "rubygems": "https://rubygems.org/api/v1/gems/%s.json" % name,
        "go": "https://proxy.golang.org/%s/@v/list" % name.lower(),
        "packagist": "https://repo.packagist.org/p2/%s.json" % name,
    }
    url = urls.get(eco)
    if not url:
        return None, ""
    req = urllib.request.Request(url, headers={"User-Agent": "witness-review (dependency existence check)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(400000).decode("utf-8", "replace")
        note = ""
        if eco == "npm":
            created = json.loads(body).get("time", {}).get("created", "")
            note = "first published %s" % created[:10] if created else ""
        elif eco == "pypi":
            rel = json.loads(body).get("releases", {})
            times = sorted(f.get("upload_time", "") for v in rel.values() for f in v if f.get("upload_time"))
            note = "first published %s" % times[0][:10] if times else ""
        elif eco == "go" and not body.strip():
            return None, "module exists but lists no versions"
        return True, note
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return False, "not found on %s" % eco
        return None, "registry returned %d" % e.code
    except Exception as e:  # noqa: BLE001 - offline, DNS or timeout: the registry check reports it could not run
        return None, "could not reach %s (%s)" % (eco, type(e).__name__)


def dependency_detectors(changes, out, check_registry=False):
    for fc in changes:
        if not MANIFESTS.search(fc.path):
            continue
        new = deps_of(fc.path, fc.head) - deps_of(fc.path, fc.base)
        for eco, name in sorted(new):
            ln = next((l for l, t in fc.added if name.split(":")[-1].split("/")[-1] in t), 1)
            if check_registry:
                ok, note = registry_check(eco, name)
                if ok is False:
                    out.append(finding("D-H1", "critical", fc.path, ln,
                                       "New dependency %s does not exist on %s. Was it made up? Someone could register that name with malware."
                                       % (code(name, 40), eco), evidence=note))
                    continue
                if ok and note:
                    import datetime
                    m = re.search(r"(\d{4}-\d{2}-\d{2})", note)
                    if m and (datetime.date.today() - datetime.date.fromisoformat(m.group(1))).days < 60:
                        out.append(finding("D-H1", "high", fc.path, ln,
                                           "New dependency %s was first published on %s, under 60 days ago. Is it the package you meant?"
                                           % (code(name, 40), m.group(1)), evidence=note))
                        continue
            out.append(finding("D-H3", "medium", fc.path, ln,
                               "New dependency %s (%s). Was it asked for, and is the name exactly the package you meant?" % (code(name, 40), eco)))
