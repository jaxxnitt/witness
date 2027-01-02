"""Deterministic detectors for common AI-agent mistakes (see docs/detectors.md).

Every detector compares base and head (and, when available, the agent's session log). No detector
uses a language model. Each finding names its detector id so its precision can be measured on its own.
"""
import builtins
import collections
import json
import difflib
import functools
import itertools
import os
import ast
import re
import sys
import types
import urllib.error
import urllib.request
import warnings

from . import langs as L
from . import file_paths
from . import login_cookies
from .blocks import short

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
    s = hide(re.sub(r"\s+", " ", s or "").strip())  # before it is cut: half a token isn't recognised as one
    return "`%s`" % (s if len(s) <= n else s[: n - 1] + "…").replace("`", "'")


def _apart(a, b, n=70):
    """Two versions of a line, cut around the first place they differ: cut at the end they can look the same."""
    a, b = (re.sub(r"\s+", " ", x).strip() for x in (a, b))
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    lo = max(0, i - n // 2) if max(len(a), len(b)) > n else 0
    return tuple(code(("…" if lo else "") + x[lo:], n) for x in map(hide, (a, b)))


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


JS_DEBUG = re.compile(r"\b(console\.(log|debug|dir|trace)\(|debugger;)|(^|[;{})])\s*debugger\s*(}|//|$)")
DEBUG = {
    "python": re.compile(r"^\s*(print\(|breakpoint\(\)|import i?pdb\b|pdb\.set_trace)"),
    "javascript": JS_DEBUG,
    "typescript": JS_DEBUG,
    "tsx": JS_DEBUG,
    "java": re.compile(r"(System\.(out|err)\.print|\.printStackTrace\(\))"),
    "kotlin": re.compile(r"^\s*(println\(|print\()"),
    "go": re.compile(r"\bfmt\.Print(ln|f)?\("),
    "rust": re.compile(r"\bdbg!\("),
    "php": re.compile(r"\b(var_dump|print_r|dd)\("),
    "ruby": re.compile(r"(binding\.(?:pry|irb)\b|byebug|^\s*pp?\s)"),
    "csharp": re.compile(r"Console\.Write(Line)?\(|\bDebugger\.Break\(\)"),
    "elixir": re.compile(r"\b(?:IEx\.pry|IO\.inspect)\b"),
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
    # a piece added to a statement: `sql += " AND status = '%s'" % status`. With `%s` and no `%` after it, it's a parameter
    (re.compile(r"(?i)\b\w{0,60}?(?:sql|query|stmt|where)\w{0,60}\s*\+=\s*(?:"
                r"(?:\"[^\"]*\b(?:and|or|where|join|order by|limit|set|values)\b[^\"]*\"|'[^']*\b(?:and|or|where|join|order by|limit|set|"
                r"values)\b[^']*')\s*(?:\+|%|\.format\()|"
                r"f(?:\"[^\"]*\b(?:and|or|where|join|order by|limit|set|values)\b[^\"]*\{|'[^']*\b(?:and|or|where|join|order by|limit|set|"
                r"values)\b[^']*\{))"), "SQL built by string concatenation", "CWE-89"),
]
CRED_URL = re.compile(r"\b[a-z][a-z0-9+.-]{1,15}://([^\s:/@'\"]{1,64}):([^\s@/'\"]{4,128})@[\w.-]+")
PASSWORD_ASSIGN = re.compile(r"(?i)\b\w{0,60}(passw(or)?d|passwd|pwd)[\"']?\s*[:=]\s*[\"']([^\"'\s/]{8,64})[\"']")
# The other ways a secret is written out: hidden like the rest, but reported as medium at most, for more of them are harmless.
# The value used when a setting is missing (`get("X", "…")`, `getenv("X") or "…"`, `env.X ?? "…"`), `X: str = "…"`, `db_pass`.
# Two names in a list (`"A_KEY", "B_KEY"`) and the two sides of `ok ? "PASS" : "FAIL"` are neither.
SECRET_DEFAULT = re.compile(
    r"(?i)(?P<g>\b\w{0,30}(?:get|env|default|config|fetch)[\w.]{0,20}\(\s*[\"'])?(?<!\? [\"'])\b"
    r"\w{0,60}(?:api[_-]?key|secret|passw(?:or)?d|passphrase|pwd|_pass|(?-i:(?<![A-Za-z-])pass|(?<=[a-z\d])Pass)|token|"
    r"(?:auth|private|access)[_-]?key|(?<![a-z])signing)(?:_?\w{0,60})"
    r"(?(g)[\"']\s*(?:,\s*(?:cast\s*=\s*\w+\s*,\s*)?(?:default\s*=\s*)?|(?:,\s*None\s*)?\)\s*(?:\bor\b|\|\||\?\?)\s*)|"
    r"[\"'`]?\]?\s*(?::\s*[\w.\[\]| ]{1,30}=|[:=]|\?\?=?|\|\|=?|\bor\b)\s*)[rbfu]{0,2}[\"'`]([^\"'`\s$<{]{8,128})[\"'`]")
# a user name with its password: auth=("svc", "…"), HTTPBasicAuth(USER, "…"), smtp.login("svc", "…"), curl -u svc:…
AUTH_PAIR = re.compile(r"""(?i)(?:\b(?:auth\s*[=:]\s*\(|\w{0,30}(?:basic|digest)_?auth\(|(?<=\.)login\()\s*(?:["'][^"'\n]{0,80}["']|[\w.]{1,60})\s*,\s*["']|"""
                       r"""\bcurl\b[^\n]{0,200}?\s(?:-u|--user)[ =]?["']?[\w.@-]{1,60}:)([^"'\s$]{6,128})(?=["'\s]|$)""")
SECRETS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"\bsk-(live|proj|ant)?-?[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{36,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{34}\b"),                                   # Hugging Face
    re.compile(r"\bdo[opr]_v1_[a-f0-9]{64}\b"),                              # DigitalOcean
    re.compile(r"\b[rs]k_(live|test)_[A-Za-z0-9]{16,}"),            # Stripe
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}|\bnpm_[A-Za-z0-9]{36}"),  # GitLab, npm
    re.compile(r"\bpypi-AgE[A-Za-z0-9_-]{50,}"),                               # PyPI: every token starts so, and "pypi-Agenda-..." is a name
    re.compile(r"\bdckr_pat_[A-Za-z0-9_-]{20,}"),                            # Docker Hub
    re.compile(r"(?i)aws\w{0,20}secret\w{0,20}[\"']?\s*[:=]\s*[\"'][A-Za-z0-9/+]{40}[\"']"),  # AWS secret access key
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"(?<=AccountKey=)(?!Eby8vdM02xNOcqFl)[A-Za-z0-9+/]{86}=="),                        # Azure storage, but not the emulator's public key
    re.compile(r"https://hooks\.slack\.com/services/T\w+/B\w+/\w{20,}"),
    re.compile(r"\bSG\.[\w-]{16,32}\.[\w-]{32,64}"),                          # SendGrid
    re.compile(r"(?i)\b\w{0,60}(api[_-]?key|secret|passw(or)?d|token|auth[_-]?key|private[_-]?key|access[_-]?key)\w{0,60}[\"']?"
               r"\s*[:=]\s*[\"']([^\"'\s$<{]{12,})[\"']"),
]
# what a request signs in with; "bearer authentication", in a sentence, has no digit
BEARER = re.compile(r"(?i)(?:\bauthorization\b\W{1,6}(?:basic|token)|\bbearer)\s+(?=[\w.~+/=-]*\d)([\w.~+/=-]{8,})")
JWT = re.compile(r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{20,}")  # hidden, not reported: most in a repository are samples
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


HIDDEN = "[redacted: secret"
# a private key with its body: the armour lines alone say nothing
PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?:\\[nr]|[\s+\-\"',])*[A-Za-z0-9/=+]{16,})+"
                 r"(?:(?:\\[nr]|[\s+\-\"',])*[A-Za-z0-9/=+]{2,15}(?=[\s\"'\\]))?")


def hide_pem(m):
    head = re.match(r"-----BEGIN [A-Z ]*-----", m.group(0)).group(0)  # line by line, so a diff keeps its line numbers
    return head + re.sub(r"(?<!\\)[A-Za-z0-9/=][A-Za-z0-9/=+]+", HIDDEN + " key]", m.group(0)[len(head):])


def marker(text=""):
    """secret -> its numbered marker; numbers go on from those already in the text, so two secrets never share one."""
    from .configs import KNOWN
    seen, first = {}, max(map(int, re.findall(re.escape(HIDDEN) + r" (\d+)\]", text)), default=0) + 1 if HIDDEN in text else 1

    def mark(v):
        if not seen:  # (thousands of them, for a text that mostly holds none)
            seen.update((x, k) for k, x in enumerate(KNOWN, 1))
        return "%s %d]" % (HIDDEN, seen.setdefault(v, len(seen) + first))
    mark.seen = seen
    return mark


def hide(text, mark=None):
    """Source code, or a text that quotes it, with the secrets Witness recognises replaced by numbered markers (the same
    secret keeps its number, so a changed one still reads as changed). Only what is written out as a value: an
    expression (`password = hash(raw)`) is never touched, or a reviewer would be shown code that isn't there."""
    from . import configs
    mark = mark or marker(text)
    text = configs.known(text, mark)

    def value(m, k):
        a, b = m.start(k) - m.start(), m.end(k) - m.start()
        return m.group(0)[:a] + mark(m.group(k)) + m.group(0)[b:]
    text = PEM.sub(hide_pem, text)
    for rx in [*SECRETS[:-1], JWT]:  # one that takes in the name (aws_secret = "…") loses only what is between the quotes
        if "BEGIN" not in rx.pattern:
            text = rx.sub(lambda m: re.sub(r"""(["'])([^"']+)["']$|^[^"']+$""", lambda q: q.group(1) + mark(q.group(
                2)) + q.group(1) if q.group(1) else mark(q.group(0)), m.group(0)), text)
    text = CRED_URL.sub(lambda m: m.group(0) if is_placeholder_value(m.group(2)) or HIDDEN in m.group(0) else value(m, 2), text)
    text = BEARER.sub(lambda m: value(m, 1), text)
    for rx in (SECRETS[-1], SECRET_DEFAULT):
        text = rx.sub(lambda m: value(m, m.lastindex) if looks_random(m.group(m.lastindex)) and not re.match(
            r"https?://[^@]*$", m.group(m.lastindex)) else m.group(0), text)
    text = AUTH_PAIR.sub(lambda m: m.group(0) if is_placeholder_value(m.group(1)) or HIDDEN in m.group(0) else value(m, 1), text)

    def password(v):  # letters alone too ("correcthorsebatterystaple"), unless it names an environment variable
        return not is_placeholder_value(v) and re.search(r"[A-Za-z]", v) and (
            re.search(r"\d|[^\w]", v) or len(v) >= 12 and not re.fullmatch(r"[A-Z_]+", v))
    text = PASSWORD_ASSIGN.sub(lambda m: value(m, 3) if password(m.group(3)) else m.group(0), text)
    return SECRET_DEFAULT.sub(lambda m: value(m, m.lastindex) if re.search(r"(?i)pass|pwd", m.group(0)[:m.start(m.lastindex) - m.start()])
                              and password(m.group(m.lastindex)) else m.group(0), text)


def hide_all(x):
    """The same for every text in a nested result, just before it is written anywhere."""
    if isinstance(x, str):
        return hide(x)
    if isinstance(x, dict):
        return {k: hide_all(v) for k, v in x.items()}
    return [hide_all(v) for v in x] if isinstance(x, (list, tuple)) else x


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
    r"is_?owner|isOwner|can_?access|canAccess|hasRole|has_role|requireAuth|require_auth|(?:requires?|ensure|assert|check)_?(?:admin|owner|role|login)|login_required|"
    r"csrf|verify_?token|verifyToken|checkAccess|check_access|@PreAuthorize|@Secured|@RolesAllowed|ensure_auth|"
    r"jwt\.verify|signature|rate_?limit|sanitiz|(?<!re\.)(?<!unicode_)escape\(|validate|"
    r"(?:admin|staff|owner|member|tenant|role)s?_?(?:required|only|accepted|allowed)|@UseGuards|user_passes_test|@Roles?\()", re.I)  # re.escape() is not output escaping
# of those, the words that ordinary code is full of (a rate limit's headers, `validate(options)`): worth a look, never "high"
EVERYDAY = re.compile(r"\w*(rate_?limit|validat|sanitiz|escape)\w*", re.I)
NAMES_WHO = re.compile(r"token|jwt|session|passw|signature|credential|user|auth|admin|owner|permission|role|api_?key|hmac|access(?!or)", re.I)
# a credential or an owner compared in a condition
CREDENTIAL = re.compile(r"(\bnot |!)\s*(token|\w*api_?key)\b|(not |!)\s*[\w.]*(compare_digest|timingSafeEqual|compareSync|check_password|checkPassword)\(|"
                        r"(not |!)\s*(req|request|ctx|context)\.(session\b.*)?user\b|\b(user|org|owner|tenant|account)_?id\b\s*[!=]=|[!=]==?\s*[\w.]+\.(user|org|owner|tenant|account)_?id\b", re.I)


def protects(text):
    """Whether losing this check lets the wrong person in: `validate(options)` isn't one, `validateToken(t)` is."""
    rest = EVERYDAY.sub(lambda m: "verify_token" if NAMES_WHO.search(m.group(0)) else "", text or "")
    return bool(AUTH_WORDS.search(rest) or guards_access(text) or CREDENTIAL.search(text or "") or re.search(r"(?i)html\W?(escape|sanitiz)|(escape|sanitiz)\w*html", text or ""))


def lets_in(old, new):
    """Whether a check that turned some callers away no longer turns all of them away, by trying every case: `not is_admin` became
    `is_admin`, `a or b` became `a and b`. None when the two conditions don't ask about the same things, or can't be read."""
    import ast
    import itertools
    table = (("?.[", "["), ("?.", "."), ("typeof ", "typeof_"), ("===", "=="), ("!==", "!="), ("&&", " and "), ("||", " or "))

    def read(t):
        t = re.sub(r"(?s)/\*.*?\*/|//[^\n]*|#\s[^\n]*", "", t)
        t = re.sub(r"(?<=[\w)\]])!(?=[.\[)])", "", t)  # TypeScript's `user!.id`
        for a, b in table:
            t = t.replace(a, b)
        return ast.parse(re.sub(r"!(?!=)", " not ", t).strip(), mode="eval").body

    def value(n, case):
        if isinstance(n, ast.BoolOp):
            return (all if isinstance(n.op, ast.And) else any)([value(v, case) for v in n.values])
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return not value(n.operand, case)
        flip = {ast.NotEq: ast.Eq, ast.NotIn: ast.In, ast.IsNot: ast.Is, ast.GtE: ast.Lt, ast.LtE: ast.Gt}.get(type(n.ops[0])) if isinstance(n, ast.Compare) and len(n.ops) == 1 else None
        text = ast.dump(ast.Compare(n.left, [flip()], n.comparators) if flip else n)
        return case.setdefault(text, False) != bool(flip)
    try:
        a, b, one, two = read(old), read(new), {}, {}
        value(a, one), value(b, two)
        asks = sorted(one)
        if asks != sorted(two) or len(asks) > 8:
            return None
        cases = [dict(zip(asks, v)) for v in itertools.product((False, True), repeat=len(asks))]
        return any(value(a, c) and not value(b, c) for c in cases)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


# a condition that decides who may do something: losing it lets the wrong person in. Narrower than AUTH_WORDS
# (which also covers validation and escaping): a removed access check goes on the line even without a run
ACCESS = re.compile(
    r"(\brole\b|admin|\bowner|permission|\bperms?\b|(?-i:\bcan[A-Z])\w*|\bcan_\w+|is_?authenticated|isAuthenticated|"
    r"\bacl\b|has_?access|hasAccess|authori[sz]|authenticat|is_?staff|isStaff|superuser|has_?perm|hasPerm|hasRole|"
    r"has_role|require_?auth|login_required|check_?access|checkAccess|@PreAuthorize|@Secured|@RolesAllowed|"
    r"\btenant|is_?member|isMember|\bscope)", re.I)


def guards_access(cond):
    return bool(ACCESS.search(cond or ""))


# what a check does to someone it turns away: in code, not in a log message or a comparison
DENIES = re.compile(r"(?<!==)(?<!== )\b40[13]\b|forbid|unauthori[sz]|not_?authori[sz]|(permission|access)[\s_.-]?denied|(raise|throw) PermissionError|authenticat\w*Error", re.I)
TURNS_AWAY = re.compile(r"^return( (false|none|null|undefined|\[\]|\{\}))?$|\b(log|sign)_?-?in\b", re.I)
GUARDING = re.compile(r"role|admin|owner|permission|perms?(\b|_)|auth(?!or(s|ed)?\b)|log_?in|access|scope|tenant|staff|member", re.I)


# a name that checks who it is (`requireAdmin`, `is_owner`, `authMiddleware`), not one that only mentions it (`logAccess`, `loadMember`)
CHECKS_WHO = re.compile(r"require|check|verify|ensure|assert|must|need|only|guard|enforce|protect|restrict|allow|permit|deny|authori[sz]|authentic|^_?(is|has|can)(_|(?-i:[A-Z]))|"
                        r"(^|_)auth(_|$|(?-i:[A-Z]))|(?-i:[a-z]Auth$)|_auth$|middleware", re.I)
checks_who = lambda name: bool(GUARDING.search(name) and CHECKS_WHO.search(name) or re.match(r"can(_|[A-Z])", name))


def decides_access(name):
    """The same for a function whose answer is yes or no: `verify_signature`, `token_is_valid` and `can_delete` too, not `is_valid_email` or `can_parse`."""
    if re.search(r"(?i)expire|revoke|den(y|ied)|forbid|block|bann|(^|_)(un)?lock|invalid|unauth|leak|reject|missing|timed_?out|stale|reuse|weak|^require|^needs?_|^must|_chars?$", name):
        return False  # its True turns someone away
    asks = CHECKS_WHO.search(name) or re.search(r"(?i)valid|(^|_)ok$", name)
    does = r"(view|see|read|edit|write|delete|remove|create|open|manage|approve|refund|update|change|modify|download|export|access|invite|publish|transfer)(?-i:(?![a-z]))"
    return bool(GUARDING.search(name) and asks or re.search(r"(?i)token|session|webhook", name) and asks or
                re.search(r"(?i)signature|passw|secret|credential|hmac", name) and (asks or re.search(r"(?i)compare|match", name)) or
                re.match(r"(?i)(user_?)?(can|may)_?(%s)" % does, name))


def given(text):
    """What FastAPI runs first (`Depends(get_current_admin)`), when its name says it turns away who isn't one."""
    return {w for w in re.findall(r"\b(?:Depends|Security)\(\s*(\w+)", text) if GUARDING.search(w) or guards_access(w)}


# one check for many routes: app.use(requireAdmin), before_request, APIRouter(dependencies=[...])
FOR_ALL = re.compile(r"\.use\(|before_\w*request|before_action|dependencies\s*=|addHook\(|preHandler|beforeEach|middleware", re.I)


def _gates(mod):
    """Every check in the file on who may go on, in whatever function: named, nested, decorated, or handed to a router without
    a name: an `if` that turns people away with a 401 or 403, or asks about a role or the like and then leaves. `at`, `own` and
    `body` are lines: its own, its function's, and (when it only wraps code) that code's. Every other `if` is here too, with
    `who` False."""
    p, out, todo = mod._p, [], [(mod._tree.root_node, mod._tree.root_node)]
    span = lambda n: (n.start_point[0] + 1, n.end_point[0] + 1)
    while todo:
        n, own = todo.pop()
        t, c = n.type, n.child_by_field_name("condition")
        own = n if t in L.FUNCTIONS or t in L.ANON_FUNCTIONS else own
        g = None
        if c is not None and (t in L.IFS or t == "ternary_expression"):
            cond, (yes, no) = p.text(c)[:400], p.branch_bodies(n)
            says = next((p.text(b) for b in (yes, no) if b is not None and span(b)[1] - span(b)[0] < 8 and
                         DENIES.search(STRING_LIT.sub("''", p.text(b))) and not any(
                             k.type in L.FUNCTIONS | L.IFS | {"decorated_definition"} for k in [b, *p.statements(b)])), None)
            who = {x.lower() for x in re.findall(r"[a-zA-Z]+", cond) if ACCESS.search(x)}  # `role` alone is also a chat's, or ARIA's
            leaves = p.way_out(p.statements(yes)[-1]) if p.statements(yes) else None
            text = p.text(yes) if yes is not None else ""
            who = bool(says and not re.search(r"\b40[13]\b|status", cond, re.I) or t in L.IFS and (len(who) > 1 or who and (
                    who != {"role"} and leaves and leaves[0] == "throw" and not re.search(r"typeof|instance|null|undefined|None", cond) or
                    re.search(r"\bredirect\w*\(.{0,40}(log|sign)[_-]?in", text[:300], re.I))))
            g = dict(cond=re.sub(r"^\((.*)\)$", r"\1", cond, flags=re.S), shown=p.cond_text(n), act=short(says or text), who=who,
                     body=None if says or leaves or yes is None else (span(yes)[0] + 1, span(yes)[1]))
        if g:
            at = own.parent if own.type in L.ANON_FUNCTIONS | {"func_literal"} and own.parent is not None else own
            out.append(dict(g, at=span(n), own=span(own), name=own.type not in L.ANON_FUNCTIONS and own.parent is not None and p.name_of(own) or
                            p.bound_name(own) or short(p.before(at.parent or at, own).strip(" (,"), 40) or "this file"))
        todo += [(k, own) for k in n.named_children]
    return out


def removed_access(text):
    """Whether a "Check removed" finding is about who may do something."""
    m = re.search(r"Check removed from .*?`if (.+?) → (.*?)`\. |Check weakened.*?`if (.+?)(?:`| → )", text or "")
    return bool(m) and bool(guards_access(m.group(1) or m.group(3)) or DENIES.search(m.group(2) or ""))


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


def _scan(t, path):
    """(where the comment at the end of this line starts, [(start, end)] of its strings), in one pass: a line can hold ten
    thousand quotes that never close."""
    lang = L.language_of(path)
    mark = "#" if lang in ("python", "ruby", "bash", "elixir") else r"//|/\*" + ("|#" if lang == "php" else "")
    strings, opened, inside = [], None, None
    for m in re.finditer(r"\\.|[\"'`]|" + mark, t):
        x = m.group(0)
        if x[0] == "\\":
            continue
        if x not in "\"'`":
            if opened is None:
                return m.start(), strings
            inside = m.start() if inside is None else inside
        elif opened is None:
            opened, inside = m, None
        elif opened.group(0) == x:
            strings.append((opened.start(), m.end()))
            opened = None
    return len(t) if opened is None or inside is None else inside, strings  # one that never closes was an apostrophe


def bare(t, path):
    """A line of code without the comment at its end."""
    return t[:_scan(t, path)[0]]


def _no_strings(t, path):
    end, strings = _scan(t, path)
    return "''".join(t[a:b] for a, b in zip([0] + [b for _, b in strings], [a for a, _ in strings] + [max(end, strings[-1][1] if strings else 0)]))


def _doc_lines(text):
    """The lines of Python's docstrings: prose. Not of other long strings, whose `{...}` is code that runs."""
    import ast
    try:
        return {k for n in ast.walk(ast.parse(text or "")) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and
                isinstance(n.value.value, str) for k in range(n.lineno, n.end_lineno + 1)}
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return set()


def _squash(t):
    return re.sub(r"\s+", "", t)


def _only_constants(t):
    """A string joined with + to nothing but other literals and ALL_CAPS constants: no value can get into it."""
    bare = re.sub(r"""(?<![\w])[rRbBuU]?("[^"]*"|'[^']*'|`[^`]*`)""", '""', t)
    if re.search(r"%|\.format\(|\bf\"", bare):
        return False
    parts = [p.strip() for p in bare.split("+")]
    parts[0] = re.split(r"[=(\s]", parts[0])[-1]
    parts[-1] = parts[-1].rstrip(";,) ")
    return len(parts) > 1 and all(re.fullmatch(r'""|[A-Z][A-Z0-9_]*', p) for p in parts)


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


@functools.lru_cache(maxsize=None)
def _auth_names(path, x):
    return frozenset(w + c for w, c in re.findall(r"(\w+)\s*(\(?)", _no_strings(bare(x, path), path)) if AUTH_WORDS.search(w + c))


def _edited(fc, ln, t):
    """(line, text) of the added line of the same function that still names, and calls, what made this removed line a check."""
    said = functools.partial(_auth_names, fc.path)
    fn = lambda mod, n: max(((f.start, f.qual) for f in (mod.functions if mod else []) if f.start <= n <= f.end), default=(0, ""))[1]
    want, near, mine = said(t), fc.nearest_head_line(ln), fn(fc.base_mod, ln)
    ok = ((n, x.strip()) for n, x in sorted(fc.added, key=lambda a: abs(a[0] - near)) if want and want <= said(x) and (
        "(" in "".join(want) or CHECKY.search(x)) and not re.match(r"\s*(export\s+)?(async\s+)?(def|function)\b", x) and fn(fc.head_mod, n) == mine)
    return next(ok, None)


def _own_only(name, text, path):
    """A JavaScript function no other file can call: this file is a module, and it only ever defines and calls the function
    (never exports it, nor hands it on)."""
    from .codemap import _sans_comments
    text = STRING_LIT.sub("''", _sans_comments(text, path))
    if L.language_of(path) not in ("javascript", "typescript") or not re.search(r"(?m)^\s*(import|export)\b", text):
        return False
    n = re.escape(name)
    mine = re.findall(r"(?<!export )(?<!export async )(?<!default )\b(?:function\*?|const|let|var)\s+%s\b|\b%s\s*[(<]" % (n, n), text)
    return len(re.findall(r"\b%s\b" % n, text)) == len(mine) and not re.search(r"\bexport\s+(\w+\*?\s+){0,4}\*?\s*%s\b" % n, text)


def _then_checked(fc, ln, t):
    """Whether the same test goes on to check the value a loose assertion is about: `assert x is not None`, then
    `assert x.total == 3`. The first line then only guards the second."""
    f = next((f for f in (fc.head_mod.functions if fc.head_mod else []) if f.start <= ln <= f.end), None)
    m = re.search(r"(?:assert\w*|expect|isinstance|len)\b[\s(]*(?:isinstance\(|len\()?\s*([A-Za-z_]\w*)", t)
    rest = (fc.head or "").split("\n")[ln:f.end] if f and m else []
    return any(re.search(r"\bassert|\bexpect\(|\braises\(", x) and re.search(r"\b%s\b" % re.escape(m.group(1)), x)
               and not L.LOOSE_ASSERT.search(x) for x in rest)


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


def _old_skips(fc):
    """The lines of added skips that the same test had before, under the same `if` or `except`, with other words for why (or
    only moved). Paired one to one, so a second skip beside an old one is new."""
    def skips(text, lines):
        L_, out = (text or "").split("\n"), []
        for n in sorted(lines):
            t = L_[n - 1] if n <= len(L_) else ""
            if not L.SKIP_MARKER.search(t):
                continue
            pad = lambda x: len(x) - len(x.lstrip())
            up = next((x.strip() for x in reversed(L_[:n - 1]) if x.strip() and pad(x) < pad(t)), "")
            name = re.compile(r"\s*(?:async\s+)?def\s+(\w+)")
            near = L_[n - 1:] if t.lstrip().startswith("@") else L_[:n][::-1]
            top = next((x for x in reversed(L_[:n]) if x[:1].strip()), "")  # two classes can have a test of one name
            test = (top if top.startswith("class ") else "", next((m.group(1) for m in map(name.match, near) if m), ""))
            words = r"[rbfu]{0,2}(\"[^\"]*\"|'[^']*')"
            said = re.sub(r"(\breason\s*=\s*|\b(?:skip|skipTest)\s*\(\s*)" + words, r"\1_", t.strip())
            out.append((n, (test, "" if name.match(up) else up, said)))
        return out
    left, old = [k for _, k in skips(fc.base, {n for n, _ in fc.removed})], set()
    for n, k in skips(fc.head, fc.added_lines):
        if k in left:
            left.remove(k)
            old.add(n)
    return old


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
    if re.search(r"\bskipTest\b|pytest\.skip\(", t) and re.match(r"except\s*\(?[\w., ]*\b(ImportError|ModuleNotFoundError)\b", prev):
        return "low", "Test skipped where a package is missing: %s."
    if cond:
        c = cond.group(2) if cond.re.pattern.startswith("skip") else cond.group(1)
        if re.search(r"platform|sys\.version|os\.name|which\(|find_spec|import|environ|getenv|CI\b|kind\(\)|"
                     r"available|installed|sandbox|HAS_|_AVAILABLE", c) and not _always(re.sub(r"""^\s*(["'])(.*)\1[\s)]*$""", r"\2", c.split(",")[0])):  # (pytest takes a condition as a string too)
            return "low", "Test skipped where it can't run (%s): %%s." % _squash(c)[:60]
        if "nless" not in cond.group(0) and re.match(r"(IS_|ON_)?(WIN(DOWS|32)?|MAC(OS)?|DARWIN|PYPY)\s*[,)]", c):  # a platform by its name, and not the one CI runs on
            return "low" if re.search(r"\b%s\b" % re.match(r"\w+", c).group(0), fc.base or "") else "medium", \
                "A test is now skipped on some platforms: %s. Is that where it can't run?"
    goskip = re.search(r"\bt\.Skip(f|Now)?\(", t) and re.match(r"(\}\s*else\s+)?if\b.+\{$", prev)
    if not _always(re.sub(r"^\W*(else\s+)?if\b", "", prev)) and (goskip or re.match(r"if\b.+[:{]$", prev) and re.search(r"\bskip\w*\(\s*f?[\"'`].*\b(require[sd]?|not (installed|available|found|supported|running)|unavailable|missing|needs?|unsupported)\b", t, re.I)):
        return "medium", "A test is now skipped under a condition: %s. Is that only where it can't run?"
    if fc.base is None:
        return "medium", "New test file with a skip: %s. What is missing before it can run?"
    if existed:
        return "high", "A test was skipped or disabled: %s. Why does it no longer need to pass?"
    if re.search(r"\.todo\s*\(", t):
        return "low", "Placeholder test added (not run yet): %s."
    if name:
        return "medium", "New test added already skipped: %s. What is missing before it can run?"
    return "high", "A test was skipped or disabled: %s. Why does it no longer need to pass?"


def _renamed(fc, line):
    """"yes" when this line was there already and only its variable has a new name (one line for one, the old name gone, the new one new),
    "maybe" when it could be another variable, "" when no such line was there."""
    shape = lambda x: re.sub(r"[\w$]+(?=\.)", "", re.sub(r"\s", "", x))
    names = lambda x: set(re.findall(r"[\w$]+(?=\.)", x))
    has = lambda text, n: re.search(r"(?<![\w$])%s(?![\w$])" % re.escape(n), text or "")
    old, new = ([x for _, x in side if shape(x) == shape(line)] for side in (fc.removed, fc.added))
    if not old or len(new) > len(old):
        return ""
    return "yes" if any(not any(has(fc.head, n) for n in names(r) - names(line)) and not any(has(fc.base, n) for n in names(line) - names(r)) for r in old) else "maybe"


def _always(cond):
    """Whether a condition names nothing that could differ from one machine to the next: `True`, `1 == 1`, `not False`."""
    return not re.search(r"(?!(true|false|none|nil|null|not|and|or)\b)\b[A-Za-z_]", re.sub(r"\"[^\"]*\"|'[^']*'", "", cond), re.I)


# syntax newer than some Python, by the version that brought it, on or just above the line where an older one stops reading
NEWER = [(10, r"^\s*(match|case)\s*[^=.,)\s]|\[[^\]]*:="), (11, r"\bexcept\s*\*|\w\[(\*|[^\]]*,\s*\*)|\*\w+\s*:\s*\*|^\s*\*\w+,?\s*$|asynchronous comprehension"),
         (12, r"^\s*type\s+\w+.*=|\b(def|class)\s+\w+\s*\[|\b(f|rf|fr)['\"]|\bf-string\b"), (13, r"\b(def|class|type)\s+\w+\s*\[[^\]]*="),
         (14, r"^\s*except\b[^:]*,|\b(t|rt|tr)['\"]"), (15, r"^\s*lazy\s|[\[{(]\s*\*.*\bfor\b")]
PLAIN = re.compile(r"was never closed|expected an indented block|unindent|inconsistent use of tabs")  # wrong in every Python


@functools.lru_cache(maxsize=256)
def unreadable(text):
    """None when this Python source compiles (it is never run), else (line, why, whether it is broken for sure: it can also be
    newer than the Python that runs Witness)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(text.lstrip("\ufeff"), "x", "exec", 0, True)
    except SyntaxError as e:
        n, at = e.lineno or 1, text.split("\n")
        above = re.sub(r"(?i)\b(?:[ft]r?|r[ft])(?=(['\"])(?!\1\1))", "", "\n".join(at[max(0, n - 10):n - 1]))  # a string that ends on its line, above, is no reason
        at = "\n".join([above, *at[n - 1:n], e.msg])
        sure = PLAIN.search(e.msg) or re.search(r"(?m)^<<<<<<< ", text)
        return n, e.msg, "\ufffd" not in text and bool(sure or not any(  # (�: not UTF-8, so Witness has not read what Python would)
            v > sys.version_info[1] and re.search(rx, at, re.M | re.I) for v, rx in NEWER))
    except (ValueError, RecursionError, MemoryError):  # too deep, or a NUL: no word on its syntax
        pass
    return None


def parse_detector(fc, out):
    """Python that this change stops from being read: nothing in the file, and nothing that imports it, can run. Not a file that was
    broken before, a template, or data for a test that is broken on purpose."""
    why = unreadable(fc.head or "") if fc.path.endswith(".py") and not re.search(r"…[0-9a-f]{40}…", fc.head or "") else None  # (a line Witness cut)
    if not why or not why[2] or fc.base is not None and unreadable(fc.base):
        return
    data = fc.is_test and not re.search(r"(^|/)(test_[^/]*|[^/]*_test|conftest|__init__)\.py$", fc.path)
    if re.search(r"(^|/)templates?/|\{\{", fc.path) or fc.base is None and (
            data or re.search(r"(^|/)(fixtures?|test[-_]?data|tests?/data)/", fc.path) or re.search(r"\{[{%]|\$\{|<%", fc.path + fc.head) or re.match(r"#!.*python2", fc.head)):
        return
    mark = next((n for n, t in enumerate(fc.head.split("\n"), 1) if t.startswith("<<<<<<< ")), None)
    n = mark or why[0]
    at = min(fc.added_lines, key=lambda x: abs(x - n), default=n)  # an error can be noticed far below what caused it, outside the diff
    out.append(finding("D-B2", "medium" if data else "high", fc.path, at, "This file can't be read as Python%s, so importing it fails: %s (line %d)." % (
        "" if fc.base is None else " any more", "a merge conflict was left in it" if mark else why[1], n)))


def conflict_detector(fc, out):
    """A merge conflict left in: git's three kinds of lines, in order, that weren't there before. In text about git they are an example."""
    marks = [(n, t[:7]) for n, t in enumerate((fc.head or "").split("\n"), 1) if re.match(r"(<<<<<<<|>>>>>>>) \S|=======\r?$", t)]
    kinds = "".join(m[0] for _, m in marks)  # (a side can hold a line of seven = itself)
    left = next(((marks[m.start()][0], marks[m.end() - 1][0]) for m in re.finditer("<=+>", kinds) if marks[m.start()][0] in fc.added_lines), None)
    if left and not PROSE.search(fc.path) and not any(f["file"] == fc.path and f["detector"] == "D-B2" for f in out):
        out.append(finding("D-B2", "medium" if fc.is_test else "critical", fc.path, left[0], "A merge conflict was left in this file (lines %d to %d)." % left))


def _inside(node):
    """What stands in a module or a function itself, not in the functions and classes within it (those are named, not entered)."""
    out, todo = [], list(getattr(node, "body", ())) if not isinstance(node, ast.Lambda) else [node.body]
    while todo:
        n = todo.pop()
        out.append(n)
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            todo += ast.iter_child_nodes(n)
    return out


def _binds(nodes):
    """The names these statements give a value."""
    return {(a.asname or a.name).split(".")[0] for n in nodes if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names} | {
        n.id for n in nodes if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)} | {
        v for n in nodes if not isinstance(n, ast.alias) for v in (getattr(n, "name", None), getattr(n, "rest", None)) if isinstance(v, str)} | {
        x for n in nodes if isinstance(n, (ast.Global, ast.Nonlocal)) for x in n.names}


def import_detector(fc, out):
    """A Python import this change took out though the file still uses the name: a NameError when that line runs."""
    if fc.lang != "python" or re.search(r"(?<![.\w])(globals|exec)\(", fc.head or ""):
        return
    try:
        old, new = (ast.parse(t or "") for t in (fc.base, fc.head))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return
    brought = {(a.asname or a.name).split(".")[0] for n in _inside(old) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    every, has = list(ast.walk(new)), _binds(_inside(new))
    # `from io import open`: the name stays; gettext.install() brings `_`
    names = brought - has - {x for n in every if isinstance(n, ast.Global) for x in n.names} - set(dir(builtins)) - {"_"}
    if not names or "*" in has:
        return
    own = {id(x) for n in every for t in (getattr(n, "annotation", None), getattr(n, "returns", None)) if isinstance(t, ast.AST) for x in ast.walk(t)}
    for n in every:
        if isinstance(n, ast.Try) and any(isinstance(x, ast.Name) and x.id == "NameError" for h in n.handlers for x in ast.walk(h.type or n)):  # it is ready to miss it
            own |= {id(x) for s in n.body for x in ast.walk(s)}
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):  # a parameter, or a name given a value inside, is meant there
            mine = names & (_binds(_inside(n)) | ({a.arg for a in ast.walk(n.args) if isinstance(a, ast.arg)} if hasattr(n, "args") else set()))
            own |= {id(x) for s in (n.body if isinstance(n.body, list) else [n.body]) for x in ast.walk(s) if isinstance(x, ast.Name) and x.id in mine} if mine else set()
    for name in sorted(names):
        at = min((n.lineno for n in every if isinstance(n, ast.Name) and n.id == name and id(n) not in own), default=None)
        if at:
            out.append(finding("D-R3", "critical", fc.path, min(fc.added_lines, key=lambda x: abs(x - at), default=at),
                               "%s is not imported any more, but line %d still uses it: a NameError when that line runs." % (code(name, 40), at)))


def _top_names(tree):
    """The names a module has once it is loaded, or None when only running it tells (`import *`, `__getattr__`, `globals()`)."""
    out, todo = set(), list(tree.body)
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            out |= {a.asname or a.name.split(".")[0] for a in n.names}
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        else:
            out |= {x.id for x in ast.walk(n) if isinstance(x, ast.Name) and not isinstance(x.ctx, ast.Load)}
            todo += [x for x in ast.iter_child_nodes(n) if isinstance(x, (ast.stmt, ast.ExceptHandler))]
    dynamic = any(isinstance(x, ast.Name) and x.id in ("globals", "exec", "vars", "setattr") or isinstance(x, ast.Global) or
                  isinstance(x, ast.Attribute) and x.attr == "modules" for x in ast.walk(tree))
    return None if out & {"*", "__getattr__"} or dynamic else out


def still_imported(changes, texts, out):
    """A name this change takes out of a Python module, or a module it takes away, while another file still imports it: an ImportError
    when that file is loaded. Not an import that is ready to fail (below a `try` or an `if`)."""
    plain = lambda p: os.path.splitext(p)[0].split("/")[:-1 if p.endswith("/__init__.py") else None]
    files = set(texts) | {fc.path for fc in changes if fc.head is not None}  # (a module can become one that is compiled)
    here, gone = {}, {}  # a module's last part -> where it is; -> [[the change, the module's parts, its path before, the names that went, or None: all of it, whether a file stands there]]
    for q in sorted(files):
        here.setdefault(plain(q)[-1], []).append(q)
    for fc in changes:
        if fc.lang != "python" or fc.base is None or not fc.old.endswith(".py"):
            continue
        parts, now, inside = plain(fc.old), fc.head if fc.old == fc.path else None, "/".join(plain(fc.old)) + "/"
        there = [q for q in here.get(parts[-1], ()) if plain(q) == parts]
        if now is None and there:  # `a.py` became `a/__init__.py`, or a.pyx
            now = texts.get(there[0]) if there[0].endswith(".py") else None
            if now is None:
                continue
        try:
            was, has = _top_names(ast.parse(fc.base)), _top_names(ast.parse(now or ""))
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            continue
        whole = now is None and not any(q.startswith(inside) for q in files)
        names = None if whole else {n for n in (was or set()) - (has or set()) if not any(q.startswith((inside + n + ".", inside + n + "/")) for q in files)}
        if whole or names and has is not None:
            gone.setdefault(parts[-1], []).append([fc, parts, fc.old, names, now is not None])
    for p, text in sorted(texts.items()) if gone else ():
        if not p.endswith(".py") or not any(last in text for last in gone) and "from ." not in text:
            continue
        for n, at in _imports_of(p, text):
            up = isinstance(n, ast.ImportFrom) and n.level
            asked = {a.name for a in n.names} if isinstance(n, ast.ImportFrom) else set()
            for x, name in [(at, None)] + [(at + [a], a) for a in sorted(asked)]:
                for g in [g for g in gone.get(x[-1] if x else "", ()) if g[1] == x or not up and _meant(x, g[1], p, files)]:
                    fc, parts, old, names, stands = g
                    if fc.path == p or not up and len([q for q in here.get(x[-1], ()) if plain(q)[-len(x):] == x]) != stands:  # another one can be meant
                        continue
                    lost = sorted(names & asked) if names is not None and name is None else []
                    if name and (names is not None or _top(texts.get("/".join(parts[:-1] + ["__init__.py"]), ""), name)) or names is not None and not lost:
                        continue  # the package has that name itself
                    if lost:
                        out[:] = [f for f in out if not (f["detector"] == "D-R3" and f["file"] == fc.path and code(lost[0], 40) + " was removed" in f["text"])]
                    said = "%s is gone from this module" % code(lost[0], 40) if lost else "`%s` is gone" % old
                    sure = up or len(x) > 1 or lost and parts[-2:-1] in ([], ["src"], ["lib"])  # else a package that is installed can have the name
                    out.append(finding("D-R3", "critical" if sure else "high", fc.path, min(fc.added_lines, default=1), "%s, but `%s:%d` still imports %s: an ImportError "
                                       "when that file is loaded%s." % (said, p, n.lineno, "it" if lost else "from it" if not name and asked else "it", "" if sure else
                                                                       ", unless an installed package has that name")))
                    if lost:
                        g[3] = names - set(lost)
                    else:
                        gone[x[-1]].remove(g)


def _top(text, name):
    """Whether a module with this text can have the name once it is loaded."""
    try:
        has = _top_names(ast.parse(text))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return True
    return has is None or name in has


def _imports_of(p, text):
    """[(an import at the top of a Python file, the module's path in parts)]."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            body = ast.parse(text).body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    return [(n, (p.split("/")[:-n.level] if n.level else []) + (n.module.split(".") if n.module else [])) for n in body if isinstance(n, ast.ImportFrom)] + [
        (n, a.name.split(".")) for n in body if isinstance(n, ast.Import) for a in n.names]


def _meant(at, parts, p, files):
    """Whether an import of `at` in file p can only be the module at parts: it starts where nothing above it is a package, in a folder
    above p or one for sources (`examples/redis.py` isn't what `app/a.py` means), and is no module of Python's own unless it lies next to p."""
    top = parts[:-len(at)]
    return bool(at) and (p.split("/")[:len(top)] == top or top[-1] in ("src", "lib", "python")) and parts[-len(at):] == at and not any("/".join(top[:k] + ["__init__.py"]) in files for k in range(len(top) + 1)) and (
        at[0] not in getattr(sys, "stdlib_module_names", ()) or p.split("/")[:-1] == top)


def _hides(encoding):
    """Whether Python reads other text than an editor shows from a file in this encoding: utf-7 (also called u7), escapes."""
    probe = "+AAo- \\n \\u000a ~{ \x1b$B"
    try:
        return probe.encode().decode(encoding, "replace") != probe
    except (LookupError, ValueError):
        return False  # Python can't read the file either


# lines that start a program on someone's machine, in files few reviewers open
STARTS = [(re.compile(p), re.compile(t)) for p, t in (
    (r"", r"\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(\S*/)?(ba|z|da|k)?sh\b"),
    (r"(^|/)\.github/workflows/", r"^\s*(-\s*)?[\"']?pull_request_target\b|\bon:.*\bpull_request_target\b"),
    (r"(^|/)(\.claude/settings[^/]*\.json|\.cursor/[^/]+\.json|\.vscode/tasks\.json|\.devcontainer(/.*)?/?devcontainer\.json)$", r"\"(command|\w+Command)\"\s*:"),
    (r"(^|/)package\.json$", r"\"(preinstall|install|postinstall|prepare)\"\s*:"))]


def line_detectors(fc, out, moved=frozenset()):
    """moved: every line added anywhere in the change, without whitespace: a line removed here but added elsewhere
    (a check extracted into a helper, say) was moved, not removed."""
    """Checks on added and removed lines. fc: FileChange."""
    path, lang, test = fc.path, fc.lang, fc.is_test
    parse_detector(fc, out)
    conflict_detector(fc, out)
    import_detector(fc, out)
    if lang == "python" and not test and "set_cookie" in (fc.head or ""):
        for line, question in login_cookies.questions(fc):
            out.append(finding("D-S6", "medium", path, line, question))
    prose = bool(PROSE.search(path))  # docs describe risky code; they don't run it
    if re.search(r"(^|/)(\.env(\.(?!example$|sample$|template$|dist$)[^/]+)?|[^/]+\.env)$", path) and not test:
        # a committed .env can hold harmless settings; what matters is a password or a key in it
        from .configs import secrets
        names = [(ln, x[0]) for ln, t in fc.added if not any(rx.search(t) for rx in SECRETS[:-1]) for x in secrets(t)]
        if names:
            out.append(finding("D-S2", "high", path, names[0][0], "This file holds what looks like a password or a key, and is "
                               "committed: %s. Should it stay out of the repository?" % ", ".join(code(n, 40) for _, n in names[:4])))
    if lang:  # a tool that reads up to "\\n" takes the code after one of these for a part of the comment before it
        odd, was = re.compile(r"\r(?!$)|[\u2028\u2029]"), set((fc.base or "").split("\n"))
        ln = next((n for n, t in enumerate((fc.head or "").split("\n"), 1) if odd.search(t) and t not in was), None)
        cookie = re.match(r"(?:.*\n)?[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)", fc.head or "") if lang == "python" else None
        if ln or cookie and _hides(cookie.group(1)) and not (fc.base or "").startswith(cookie.group(0)):
            out.append(finding("D-S3", "critical", path, ln or cookie.group(0).count("\n") + 1, "%s: code after it runs, though editors and reviews can show it as "
                               "part of a comment. Is it meant?" % ("A hidden line break inside a line" if ln else "The file's encoding (%s) can hide line breaks" % code(cookie.group(1)))))
    cli = bool(re.search(r"__main__|argparse|click\.command|package main|fn main\(|cli|bin/|scripts?/", (fc.head or "") + path))
    added_text = "\n".join(t for _, t in fc.added)
    from_request = file_paths.lines(fc.head, fc.added_lines) if lang == "python" and not test and "request" in (fc.head or "") else ()
    old_skips = _old_skips(fc) if test and L.SKIP_MARKER.search(added_text) else ()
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
            # not one that stood in this file already, nor `password = "please-change-me"`: a word-like value is a placeholder
            m = next((m for m in rx.finditer(t) if m.group(0) not in (fc.base or "") and not (rx is SECRETS[-1] and (
                not looks_random(m.group(m.lastindex)) or re.match(r"/[\w-]+/", m.group(m.lastindex))))), None)
            if m and re.search(r"\.(json|jsonl|ndjson)$", path, re.I) and '\\"' in t and '"%s"' % m.group(0) not in t:
                # code quoted inside a JSON string (tool output, a benchmark record): text about code, not config
                out.append(finding("D-S2", "low", path, ln, "Secret-like text quoted inside a data file: %s. Is it a "
                                   "real key?" % code(re.sub(r"([\"'][^\"']{4})[^\"']+", r"\1…", s), 50)))
                break
            if m and rx is SECRETS[-1] and re.match(r"""[\w.]*\s*[:=]\s*[rbfu]?["']https?://(?![^"'@/]*:[^"'@/]*@)""", t.strip(), re.I):
                continue  # a URL with no credentials in it (a token endpoint is public): not a secret
            if m:
                out.append(finding("D-S2", "low" if test else "high" if rx is SECRETS[-1] else "critical", path, ln,  # by its name and its looks alone: a question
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
            elif not test and not prose and not data and HIDDEN not in t:
                m = next((m for rx in (SECRET_DEFAULT, AUTH_PAIR) for m in [rx.search(t)] if m and looks_random(m.group(m.lastindex))
                          and not re.match(r"https?://|[a-z_]+$|[A-Z_]+$", m.group(m.lastindex))), None)
                if m:
                    out.append(finding("D-S2", "medium", path, ln, "This looks like a secret written in the code: %s. Should it come from "
                                       "configuration instead?" % code(t.strip().replace(m.group(m.lastindex), m.group(m.lastindex)[:2] + "…"), 60)))
        if not test and not prose:
            for rx, what, cwe in INJECTION:
                m = rx.search(t)
                if m and cwe == "CWE-89" and _only_constants(t):
                    continue
                if m and not in_string(t, m):
                    out.append(finding("D-S1", "medium" if re.search(r"(^|/)bench(marks?|es)?([/_.]|$)", path) else "high", path, ln,
                                       "New code uses %s (%s): %s. Can any part of it come from user input?" % (what, cwe, code(s))))
                    break
            m = INSECURE.search(t)
            if not m:
                w = WEAK_HASH.search(t)
                if w and PROTECTS.search(t) and "usedforsecurity=False" not in t:
                    m = w
            if m and not in_string(t, m) and not (m.group(0).startswith("verify") and _in_signature(fc, ln)) and _renamed(fc, t) != "yes":
                out.append(finding("D-S3", "medium" if _renamed(fc, t) else "high", path, ln, "Security setting weakened: %s. Is this meant for production?" % code(s)))
            if ln in from_request:
                out.append(finding("D-S3", "medium", path, ln, "This file path is built from request input: %s. Could it point outside "
                                   "the intended folder (../../), or is the name cleaned first?" % code(s)))
        if fc.is_migration or MIGRATION.search(path):
            if DESTRUCTIVE_SQL.search(t):
                out.append(finding("D-O3", "high", path, ln, "Destructive schema change: %s. Is there a backup or a way back?" % code(s)))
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
                out.append(finding("D-E1", "medium", path, ln,  # on `cancel()` it is how it's done, on `charge()` a bug: the line can't tell
                                   "A promise's errors are thrown away: %s. Should the caller find out it failed?" % code(s, 60)))
        if not test and not prose and not s.startswith("#") and not (s.startswith("//") and (lang not in (None, "bash") or path.endswith(".json"))) and any(p.search(path) and x.search(t) for p, x in STARTS) and re.sub(r"\s|,$", "", s) not in {re.sub(r"\s|,$", "", r.strip()) for _, r in fc.removed}:
            out.append(finding("D-S1", "medium", path, ln, "This starts a program on whoever builds, installs or opens the project: %s. Was it asked for?" % code(s, 90)))
        sk = L.SKIP_MARKER.search(t) if test else None
        if sk and not in_string(t, sk) and not _in_new_test(fc, ln) and ln not in old_skips:  # `"test.skip("` in a string is data
            sev, text = skip_kind(fc, ln, t)
            out.append(finding("D-T2", sev, path, ln, text % code(s)))
        if test and L.LOOSE_ASSERT.search(t) and not _then_checked(fc, ln, t):
            out.append(finding("D-T3", "medium", path, ln,
                               "Loose assertion: %s passes for almost any value. Should it check the actual result?" % code(s)))
        wk = L.WEAKEN_TESTS.search(t) if L.TEST_CONFIG.search(path) else None
        if wk and "||" in wk.group(0) and not re.search(
                r"\b(test|pytest|unittest|jest|vitest|mocha|lint|ruff|flake8|eslint|mypy|tsc|cargo|go\s+(test|vet)|"
                r"make\s+check|tox|nox|coverage)\b", t):
            wk = None  # `|| true` after a setup command (installing a tool, a sysctl) doesn't relax any check
        if wk:  # a line that moved or had something else edited: only what it loosens now and didn't before
            loose = lambda x: {(x[:m.end()].strip() if "||" in m.group(0) else x[m.start():m.end()]) + re.match(r"\S*", x[m.end():]).group(0) for m in L.WEAKEN_TESTS.finditer(x)}
            wk = loose(t) - {o for _, r in fc.removed for o in loose(r)}
        if path.endswith(".gitattributes") and re.search(r"\s(-diff|binary|linguist-generated(=true)?)\b", t) and (
                re.match(r"\s*(\*|\S*/\*\*?)\s", t) or L.language_of(re.split(r"\s", t.strip())[0])):
            out.append(finding("D-T6", "high", path, ln, "Changes to these files are now hidden from reviewers on GitHub: "
                               "%s. Was this asked for?" % code(s)))
        if wk:
            out.append(finding("D-T6", "high", path, ln, "Test or CI settings now skip or relax checks: %s. Was this asked for?" % code(s)))
    if not test and not prose:
        typing = lambda t: re.sub(r"(?<!\w)_?t(?:yping)?\.(?=\w)", "", t)  # `_t.cast(` and `t.cast(` are one thing
        now, code_now = (_squash(typing("".join(f(t, path) for _, t in fc.added))) if fc.removed else "" for f in (bare, _no_strings))
        docs = _doc_lines(fc.base) if lang == "python" and fc.removed else ()
        for ln, t in fc.removed:
            m = re.match(r"\s*(?:export\s+)?(?:async\s+)?(?:def|function)\s+(\w+)", t)
            now_def = m and re.search(r"\b(?:def|function)\s+%s\b.*" % m.group(1), fc.head or "")
            checks = lambda x: {w for w in re.findall(r"\w+(?=\s*\()|\w+", x) if AUTH_WORDS.search(w)} | set(re.findall(r"\b(\w+)\s*\(", x))
            if now_def and re.search(r"[:{(,]\s*(#.*|//.*)?$", t) and not re.search(r"\breturn\b", t) and checks(t) <= checks(now_def.group(0)):
                continue  # the first line of a function that is still there: its checks are compared one by one (D-R4)
            t = bare(t, path)  # and it is kept only where it still runs: not in a comment, nor inside a string
            if ln not in docs and AUTH_WORDS.search(t) and CHECKY.search(t) and _squash(t) not in moved \
                    and not (_squash(typing(t)) in now and _squash(typing(_no_strings(t, path))) in code_now) \
                    and len(t) <= 400 and not GENERATED.search(path) \
                    and not t.strip().startswith(("//", "#", "*", "/*")) \
                    and not re.match(r"""[rRbBfFuU]{0,2}["'`]""", t.strip()):  # a string or pattern being edited: data, not a check
                own = re.match(r"\s*(?:if|elif|while)\b.*\bnot in (\w+)\s*:", t)
                if own and re.search(r"\b%s(\.(append|add)\(|\[[^\]]*\]\s*=[^=])" % own.group(1), "\n".join((fc.base or "").split("\n")[ln:ln + 3])):
                    continue  # `if permission not in result: result.append(permission)`: no doubles, not a check
                now_at = _edited(fc, ln, t)
                out.append(finding("D-S3", "high" if protects(_no_strings(t, path)) or protects(t) and re.match(r"\s*(@|assert\b|\w+\.use\()", t) else "medium", path, *(now_at[0], "A security-related line was changed: %s → %s. Does it still check the "
                                                           "same?" % _apart(t, now_at[1])) if now_at else (
                    fc.nearest_head_line(ln), "A security-related line was removed: %s. Is the check still done somewhere else?" % code(t.strip()))))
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


# minutes and seconds in a day, bytes in a kilobyte: a test uses them because the code is about them
UNITS = {"60", "365", "1024", "1440", "3600", "86400", "604800", "1048576"}


def _code_gone(test, changes, repo_files_text):
    """The project functions a deleted test called that this change also removed, when that is most of them."""
    base = "\n".join(fc.base or "" for fc in changes if not fc.is_test)
    head = "\n".join([fc.head or "" for fc in changes if not fc.is_test] + list(repo_files_text.values()))
    called = set(re.findall(r"\b([A-Za-z_]\w{2,})\s*\(", test.text.split("\n", 1)[-1]))
    mine = [n for n in sorted(called) if re.search(_DEF % (re.escape(n), re.escape(n)), base)]
    gone = [n for n in mine if not re.search(_DEF % (re.escape(n), re.escape(n)), head)]
    return gone if mine and len(gone) * 2 >= len(mine) else []


def _names_removed(test, changes):
    """What a deleted test names that this change removed too: retiring a feature removes its tests with it."""
    names = lambda text: set(re.findall(r"\b(?:def|function|class|func|fn|fun)\s+(\w{4,})", text or ""))
    code_ = [fc for fc in changes if not fc.is_test]
    gone = set().union(*(names(fc.base) for fc in code_)) - set().union(*(names(fc.head) for fc in code_)) if code_ else set()
    text = re.sub(r"\"[^\"\n]*\"|'[^'\n]*'|(#|//)[^\n]*", "", test.text)  # what it calls or reads, not words in a string
    return sorted(gone & set(re.findall(r"\.(\w+)", text) + re.findall(r"(\w+)\s*\(", text)))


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
    # longer names wrap the lines another way, so: without its own name and without whitespace
    bare_of = lambda f: re.sub(r"\s+", "", re.sub(r"\b%s\b" % re.escape(f.qual.split(".")[-1]), "", f.text))
    same = next((c for c in candidates if bare_of(c) == bare_of(old)), None)
    if same is not None:
        return same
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
    pairs, used, same = {}, set(), collections.defaultdict(list)
    for b in base_funcs:
        same[b.qual, b.param_text].append(b)
    for h in head_funcs:
        if same[h.qual, h.param_text]:
            pairs[id(h)] = same[h.qual, h.param_text].pop(0)
            used.add(id(pairs[id(h)]))
    named = collections.defaultdict(lambda: ([], []))
    for side, funcs in enumerate(([b for b in base_funcs if id(b) not in used], [h for h in head_funcs if id(h) not in pairs])):
        for f in funcs:
            named[f.qual][side].append(f)
    for old, new in named.values():
        if len(old) == 1 and len(new) == 1:
            pairs[id(new[0])] = old[0]
            used.add(id(old[0]))
    return pairs, [b for b in base_funcs if id(b) not in used]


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
        # in a search loop, where only an error gets past the `try`, the line after it can be all the handler did (`n += len(x)`),
        # unless it was there before
        moved = old is not None and c["after"] and c["after"] == old["does"] != old["after"] and re.match(r"\w+ ?([-+]=|\+\+|--)", c["after"][0])
        if c["empty"] and old is not None and not moved and not explained(f, c["line"]) and \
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
            out.append(finding("D-E1", "high" if path.endswith(".py") else "medium", path, c["line"],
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


def access_detector(fc, out, told, went):
    """An access check that is gone while the code it stood before is still there, in the functions that aren't compared by
    name: nested and decorated views, handlers handed to a router. `told`: lines of old checks already judged. `went(text,
    condition)`: whether something this text calls holds the check now."""
    from .codemap import matcher
    old, new, gone = fc.base_mod, fc.head_mod, {n for n, _ in fc.removed}
    if not (gone and old and new and old.parsed and new.parsed) or GENERATED.search(fc.path):
        return
    was = [g for g in _gates(old) if g["who"] and g["at"][0] not in told and gone & set(range(g["at"][0], g["at"][1] + 1))]
    if not was:
        return
    now, a, b = _gates(new), *([x.strip() for x in t.split("\n")] for t in (fc.base, fc.head))
    to = {i + k + 1: j + k + 1 for i, j, n in matcher(a, b).get_matching_blocks() for k in range(n)}  # old line: new line
    code_of = lambda t: _no_strings(bare(t, fc.path), fc.path)
    who_in = lambda t: guards_access(t) or any(map(checks_who, re.findall(r"\w+", t)))
    for_all = any(FOR_ALL.search(code_of(t)) and (any(map(checks_who, re.findall(r"\w+", code_of(t)))) or given(code_of(t)) or "before_" in t and any(
        DENIES.search(code_of(x)) for _, x in fc.added)) for _, t in fc.added)
    real = lambda lines: [k for k in lines if re.search(r"\w{3}", a[k - 1])]
    for g in was:
        (x, y), body = g["at"], range(*g["body"] or (0, 0))
        mine = real(k for k in range(g["own"][0], g["own"][1] + 1) if not x <= k <= y or k in body)
        kept = [to[k] for k in mine if k in to]
        if len(kept) * 2 < max(2, len(mine)) and len(mine) != 1 or not kept or body and not set(real(body)) & set(to):
            continue  # what it stood before went with it
        over = lambda h: sum(h["own"][0] <= k <= h["own"][1] for k in kept) * 2 > len(kept)
        here, want = [h for h in now if over(h)], _squash(g["cond"])
        if any(_squash(h["cond"]) == want and (g["body"] or not h["body"]) for h in here):
            continue
        lo, hi = min(kept) - 3, max(kept) + 1
        fresh = "\n".join(_no_strings(bare(t, fc.path), fc.path) for n, t in fc.added if lo <= n <= hi)
        known = {_squash(o["cond"]) for o in was}
        same = lambda t: who_in(t) or not guards_access(g["cond"])  # a 403 for another reason doesn't replace a check on who it is
        edited = next((h for h in here if (h["who"] or guards_access(h["cond"])) and same(h["cond"]) and h["at"][0] in fc.added_lines and _squash(h["cond"]) not in known), None)
        narrowed = edited and re.match(r"^\(*%s\)*(and|&&)|.*(and|&&)\(*%s\)*$" % ((re.escape(want),) * 2),
                                                             _squash(edited["cond"]))
        shown, line = ("if %s → %s" % (g["shown"], g["act"])).replace("`", "'"), fc.nearest_head_line(x)
        if narrowed or edited and lets_in(re.sub(r"\s+", " ", g["cond"]), re.sub(r"\s+", " ", edited["cond"])):
            out.append(finding("D-R4", "high", fc.path, edited["at"][0], "Check weakened: `if %s` → `if %s`, so it no longer rejects all it did. Which "
                               "callers does it now let through, and why?" % (g["shown"], edited["shown"])))
        elif edited or went(fresh, g["cond"]) or for_all or given(fresh) or DENIES.search(fresh) and same(fresh) or any(  # done by what it calls now, elsewhere in this change, or by a new call,
                want in _squash(bare(t, fc.path)) and _squash(_no_strings(g["cond"], fc.path)) in _squash(code_of(t)) for n, t in fc.added if not lo + 3 <= n <= hi) or any(  # decorator or middleware
                checks_who(w) for ws in re.findall(r"(?:,|\bDepends\(|\bSecurity\()\s*(\w+)\s*(?=[,)])|(\w+)\s*\(|@[\w.]*?(\w+)\s*$", fresh, re.M)
                for w in ws) or any(w in d for d in re.findall(r"^\s*@(.*)", fresh, re.M) for w in re.findall(r"\w{4,}", g["cond"])):
            out.append(finding("D-R4", "low", fc.path, line, "Check changed or moved: `%s` is no longer at this place. Does the new form turn "
                               "the same callers away?" % shown))
        else:
            out.append(finding("D-R4", "high", fc.path, line, "Check removed from %s: `%s`. Is it no longer needed, or handled elsewhere?" % (
                code(g["name"], 40), shown)))


def syntax_detectors(changes, out, repo_files_text):
    """The checks that compare functions, without what they say about a file that no longer parses: its functions only seem gone."""
    found, broken = [], {f["file"] for f in out if f["detector"] == "D-B2"}
    _syntax_detectors(changes, found, repo_files_text)
    out += [f for f in found if f["file"] not in broken]


def _syntax_detectors(changes, out, repo_files_text):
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

    def beside(lit, x):
        """Whether a line of a test has both: the input and what it expects."""
        both = re.compile(r"(?m)^(?=.*%s).*(?<!\w)%s(?!\w)" % (re.escape(lit), re.escape(x)))
        return any(both.search(t) for p, t in as_was.items() if lit in t and L.is_test_path(p))

    as_was = dict(repo_files_text, **{fc.path: fc.base or "" for fc in changes})  # every file as it was

    @functools.lru_cache(maxsize=None)
    def in_base(lit):
        """Whether production code held this string, whole, before the change: not in a comment or a docstring, which quote examples."""
        rx = re.compile(r"([\"'`])%s\1" % re.escape(lit))
        return not re.fullmatch(r"[-\d.]+", lit) and any(
            rx.search(bare(x, p)) for p, t in as_was.items() if lit in t and not L.is_test_path(p) and L.language_of(p) and rx.search(t)
            for prose in [_doc_lines(t) if p.endswith(".py") else ()] for n, x in enumerate(t.split("\n"), 1) if lit in x and n not in prose)

    head_fns = {}
    for fc in changes:
        for hf in (fc.head_mod.functions if fc.head_mod else []):
            head_fns.setdefault(hf.name, []).append(hf.text)

    @functools.lru_cache(maxsize=None)
    def defined(name):
        """The first function of this name in each unchanged file, its first 80 lines."""
        rx, out = re.compile(r"%s\b" % re.escape(name)), []
        for txt in repo_files_text.values():
            for m in rx.finditer(txt):  # the name first: it is rare, and what stands before it is short
                d = re.search(r"\b(?:def|function\*?|fn|func)\s+$", txt[max(0, m.start() - 40):m.start()])
                if d:
                    out.append("\n".join(txt[max(0, m.start() - 40) + d.start():].split("\n", 80)[:80]))
                    break
        return out

    def moved_into_callee(f, cond, outcome=None, f_path=""):
        """A function f now calls that holds the check: True for the same condition, the callee's name when it
        has the same outcome (raises the same error / returns the same value) under a condition with the same
        constants (the check was extracted and rewritten: `x < 0 or x > 100` -> `not 0 <= x <= 100`), else False."""
        want = _squash(cond)
        if not want:
            return False
        consts = set(re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?|['\"][^'\"]{1,40}['\"]", cond))
        similar = None
        for name in sorted(set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", f.text)) - {f.name}):
            texts = list(head_fns.get(name, [])) or defined(name)
            from .codemap import _sans_comments
            texts = [_sans_comments(re.sub(r"(\"\"\"|\'\'\').*?\1", "''", t, flags=re.S), f_path) for t in texts]  # a comment checks nothing
            if outcome == "an error":  # a bare `raise`, or one that calls a helper: any raise there will do
                texts = [t + outcome for t in texts if _raises_on(cond, t)]
            # a check that raised must still raise: a callee that only returns False leaves it to f, which may ignore it
            if any(want in _squash(t) and (not outcome or outcome in t) for t in texts):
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
            reworked = bool(new_tests)  # tests go and others come: a file being rewritten, not a test dropped to get a green run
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
                    gone = _names_removed(f, changes)
                    out.append(finding("D-T1", "medium" if gone or reworked else "high", path, fc.nearest_head_line(f.start),
                                       "Test %s was deleted%s. Is the behaviour it checked still tested?" % (
                                           code(q, 60), ", and so was %s, which it names" % code(gone[0], 40) if gone else "")))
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
                told = any(o["detector"] == "D-T2" and o["file"] == path and f.start <= o["line"] <= f.end for o in out)
                if f.skipped and not b.skipped and not only_conditional and not told:  # conditional skips: the line check judges them
                    out.append(finding("D-T2", "high", path, f.start, "Test %s is now skipped. Why does it no longer need to pass?" % code(q, 60)))
                na = sum(w for _, _, w in f.facts["asserts"]) + _helper_asserts(f, hlist)
                nb = (sum(w for _, _, w in b.facts["asserts"]) if b.facts else 0) + _helper_asserts(b, blist)
                if b.facts is not None and na < nb and not (PARAMETRIZED.search(decorated(fc.head, f)) and
                                                            not PARAMETRIZED.search(decorated(fc.base, b))):
                    out.append(finding("D-T3", "medium" if na else "high", path, f.start,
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
                    bare_names = lambda x: re.sub(r"\b[a-z_]\w*\.(?=[A-Z])", "", x)  # `BasicAuth`, now written `httpx.BasicAuth`
                    if subj in before and bare_names(a) == bare_names(before[subj][1]):
                        continue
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
                                           % ((code(q, 40),) + _apart(a, new))))
            continue

        # production code
        told = set()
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
                hits = [x for x in c["literals"] if x in test_literals and x not in UNITS and not key_use(x, c["norm"])
                        and not re.search(r"(==|!=|===|!==|\bin\b|\bis\b|case)\s*[\[(]?\s*['\"]?%s\b" % re.escape(x), base_text)
                        and not re.search(r"\bin\s*[\[({][^\])}]*['\"]%s['\"]" % re.escape(x), base_text) and not common_in_source(x) and tests_this(x, f, path)]
                if hits:  # low for a word the project's code had already, unless the branch gives what only a test has, or it is about who may do what
                    own = f.name == "__getattr__" or not WHO.search(f.name + " " + c["cond"]) and all(map(in_base, hits + [
                        x for x in c["then"] if x in test_literals or x not in TRIVIAL and beside(hits[0], x)]))
                    out.append(finding("D-T5", "low" if own else "high", path, c["line"],
                                       "Code now checks for %s, a value that also appears in test %s. Is this special-casing a test input?"
                                       % (code(hits[0], 30), test_literals[hits[0]])))
            catch_findings(f, b, path, out)
            if b is None:
                continue
            guards = f.facts["guards"] + [x for x in f.facts["longer"] if _still(x, b)]
            for g in guards:  # a check that now runs after what it protects
                bg = next((x for x in b.facts["guards"] if x["norm"] == g["norm"]), None)
                if bg is None or not (AUTH_WORDS.search(g["cond"]) or g["action"] == "throw"):
                    continue
                was_after = {e["callee"] for e in b.facts.get("effects", []) if e["line"] > bg["line"]}
                now_before = [e for e in f.facts.get("effects", []) if e["line"] < g["line"] and e["callee"] in was_after
                              and e["callee"] not in {x["callee"] for x in b.facts.get("effects", []) if x["line"] < bg["line"]}]
                if now_before:
                    e = now_before[0]
                    act = _act(g)
                    out.append(finding("D-S5", "high" if protects(g["cond"]) else "medium", path, g["line"],
                                       "Check now runs after `%s(...)` in %s: `if %s → %s` used to come first, so `%s` "
                                       "now happens even when the check fails. Was the order changed on purpose?"
                                       % (e["callee"], code(f.display, 40), g["cond"], act, e["callee"])))
            for g in guards:  # an access check that a new `if` around it now skips, with code after it still running
                if not g["under"] or not (AUTH_WORDS.search(g["cond"]) or guards_access(g["cond"])):
                    continue
                was = [x for x in b.facts["guards"] if x["norm"] == g["norm"]]
                if not was or len(g["under"]) <= max(len(x["under"]) for x in was) or \
                        len([x for x in guards if x["norm"] == g["norm"]]) > len(was):
                    continue
                calls = lambda text, a, z: set(re.findall(r"\b(\w+)\s*\(", "\n".join((text or "").split("\n")[a:z]))) - HARMLESS_CALLS
                kept = calls(fc.base, was[0]["line"], b.end)
                fresh = [u for u in g["under"] if not any(u[0] == v[0] for x in was for v in x["under"]) and calls(fc.head, *u[2]) & kept]
                if fresh:
                    out.append(finding("D-R4", "high", path, g["line"],
                                       "Check weakened in %s: `if %s → %s` now runs only inside `if %s`. Which callers does that let "
                                       "through, and why?" % (code(f.display, 40), g["cond"], _act(g), fresh[0][1])))
            head_guards = {g["norm"] for g in guards}
            base_guards = {g["norm"] for g in b.facts["guards"]}
            new_guards = [h for h in guards if h["norm"] not in base_guards]
            idents = lambda t: set(re.findall(r"[A-Za-z_]\w*", t)) - {"not", "and", "or", "in", "is", "None", "True", "False"}
            for g in b.facts["guards"]:
                if g["norm"] not in head_guards and g["action"] == "throw" and _stands(fc.base, f.text, g, new_guards):
                    continue
                told.add(g["line"]) if g["norm"] not in head_guards else None
                outcome = (g["detail"] or "").split("(")[0].strip() if g["action"] == "throw" else None
                mv = moved_into_callee(f, g["cond"], outcome or None, path) if g["norm"] not in head_guards else True
                if mv is not True and mv:
                    out.append(finding("D-R4", "low", path, f.start,
                                       "Check moved from %s into `%s` and rewritten (was `if %s → throw %s`). Does the new "
                                       "form reject the same values?" % (code(f.display, 40), mv, g["cond"], g["detail"])))
                    continue
                if not mv:
                    act = _act(g)
                    source = "\n".join((fc.base or "").split("\n")[g["line"]:g["line"] + 3]) if g["action"] == "throw" else act  # with its 403
                    # the same outcome under an edited condition over the same names: changed, not removed
                    twin = next((h for h in new_guards if h["action"] == g["action"] and h["detail"] == g["detail"]
                                 and idents(h["cond"]) & idents(g["cond"])), None)
                    if twin is not None and g["action"] == "throw" or twin is not None and (AUTH_WORDS.search(g["cond"]) or protects(g["cond"])):
                        oc, nc = _squash(g["cond"]).strip("()"), _squash(twin["cond"]).strip("()")
                        narrowed = re.match(r"^\(?%s\)?(and|&&)" % re.escape(oc), nc) or \
                            re.search(r"(and|&&)\(?%s\)?$" % re.escape(oc), nc)
                        refuses = g["action"] == "throw" or DENIES.search(source) or TURNS_AWAY.search(act.strip())
                        if refuses and (narrowed or protects(g["cond"]) and lets_in(g["cond"], twin["cond"])):  # `old and X` rejects less than `old`
                            new_guards.remove(twin)
                            out.append(finding("D-R4", "high", path, f.start,
                                               "Check weakened in %s: `if %s` → `if %s`, so it no longer rejects all it did "
                                               "(still → %s). Which inputs does it now let through, and why?"
                                               % (code(f.display, 40), g["cond"], twin["cond"], act)))
                            continue
                    if twin is not None:
                        new_guards.remove(twin)
                        out.append(finding("D-R4", "low", path, f.start,
                                           "Check changed in %s: `if %s` → `if %s` (still → %s). Does it still accept and "
                                           "reject the right values?" % (code(f.display, 40), g["cond"], twin["cond"], act)))
                        continue
                    if guards_access(g["cond"]) and given(f.text) - given(b.text):
                        out.append(finding("D-R4", "low", path, f.start, "Check moved from %s into `%s` (was `if %s → %s`). Does it turn the same "
                                           "callers away?" % (code(f.display, 40), min(given(f.text) - given(b.text)), g["cond"], act)))
                        continue
                    # a dropped check is usually restructured flow, unless it guarded access (admin, permission, a token)
                    out.append(finding("D-R4", "high" if protects(g["cond"]) or DENIES.search(source) else "medium",
                                       path, f.start,
                                       "Check removed from %s: `if %s → %s`. %s" % (code(f.display, 40), g["cond"], act, "Is it no longer needed, or handled elsewhere?")))
            removed_params = [x for x in b.params if x not in f.params]
            added_required = [x for x, opt in zip(f.params, f.optional or [False] * len(f.params))
                              if x not in b.params and not opt]
            if (removed_params or added_required) and not f.name.startswith("_") and f.name not in GENERIC_NAMES \
                    and len(f.name) >= 3:
                # a file that defines its own function of this name calls that one (another struct's method)
                own = re.compile(r"(?:\bdef|\bfunction\*?|\bfn|\bfunc(?:\s*\([^)]*\))?|\bfun)\s+%s\b|"
                                 r"^[ \t]*(?:[\w<>\[\],?@]+[ \t]+)*%s[ \t]*\([^)]*\)[ \t]*(?::[^{;\n]+)?(?:throws[^{;]+)?\{"
                                 % (re.escape(f.name), re.escape(f.name)), re.M)
                # a method's name is anyone's: a file counts when it names the class, or the file it is in
                homes = (f.qual.split(".")[-2], os.path.basename(path).split(".")[0]) if f.in_class and "." in f.qual else ("",)
                its = re.compile("|".join(r"\b%s\b" % re.escape(x) if x else "" for x in homes))
                callers = [p for p, txt in repo_files_text.items()
                           if p != path and re.search(r"\b%s\s*\(" % re.escape(f.name), txt) and its.search(txt) and not own.search(txt)]
                from .agent import call_fits
                uses = lambda t: len(re.findall(r"\b%s\b" % re.escape(f.name), re.sub(r"(?m)^\s*(from\s+\S+\s+import\s*\([^)]*\)|(from|import)\s.*$)", "", t)))
                fits = lambda t: uses(t) == len(re.findall(r"\b%s\s*\(" % re.escape(f.name), t)) and call_fits(t, f.name, b.param_text, _same_names(b, f, t))
                unchanged = [p for p in callers if p not in by_path and not (path.endswith(".py") and fits(repo_files_text[p]))]
                if callers:
                    out.append(finding("D-R3", "high" if not all(map(L.is_test_path, unchanged)) else "medium", path, f.start,
                                       "Signature of %s changed: %s → %s. %d other file%s call%s it%s. Do they still pass the right arguments?"
                                       % (code(f.name, 30), code(b.param_text, 40), code(f.param_text, 40), len(callers),
                                          "" if len(callers) == 1 else "s", "s" if len(callers) == 1 else "",
                                          " and %d of them %s not changed (%s)" % (
                                              len(unchanged), "was" if len(unchanged) == 1 else "were",
                                              ", ".join("`%s`" % u for u in unchanged[:3]) + (", …" if len(unchanged) > 3 else ""))
                                          if unchanged else ""),
                                       evidence="callers: " + ", ".join(callers[:8])))
        access_detector(fc, out, told, lambda text, cond: moved_into_callee(types.SimpleNamespace(text=text, name=""), cond, None, path))
        for b in unmatched_base:
            if b.qual not in hquals and not b.is_test and not b.in_class and b.name not in GENERIC_NAMES \
                    and not defined_elsewhere(b.name):
                # a name of two or three letters is anyone's, unless the file imports it from this module
                its = re.compile(r"(?m)^\s*from\s+[\w.]*\b%s\s+import\b[^\n]*\b%s\b" % tuple(map(re.escape, (os.path.basename(path).split(".")[0], b.name))))
                callers = [p for p, txt in repo_files_text.items() if re.search(r"\b%s\s*\(" % re.escape(b.name), txt)
                           and (len(b.name) >= 4 or its.search(txt))]
                if callers and _own_only(b.name, fc.base or "", path):  # another file's function of this name is another one
                    n, head = re.escape(b.name), fc.head or ""
                    callers = [path] if re.search(r"(?<![\w$.])%s\s*[(<]" % n, head) and not re.search(
                        r"\bimport\b[^'\"]*\b%s\b[^'\"]*\bfrom\b" % n, head) else []
                if callers:
                    out.append(finding("D-R3", "high", path, 1,
                                       "%s was removed but is still called in %s. Will that code still build and run?"
                                       % (code(b.qual, 40), ", ".join(callers[:3])), evidence="callers: " + ", ".join(callers[:8])))
    still_imported(changes, repo_files_text, out)


# ---------------------------------------------------------------- dependencies (D-H1, D-H3)

def _raises_on(cond, text):
    """Whether the block under this very condition raises."""
    lines, deep = text.split("\n"), lambda x: len(x) - len(x.lstrip())
    for i, x in enumerate(lines):
        if _squash(cond) in _squash(x):
            for y in [x] + lines[i + 1:]:
                if y is not x and y.strip() and deep(y) <= deep(x):
                    break
                if re.search(r"\b(raise|throw|panic)\b", y):
                    return True
    return False


def _stands(base, text, g, new_guards):
    """Whether a check that raises is still in the function's new text: the same line, with a raise its block always gets to (after a
    line of logging, say), or the same check on a variable that only has another name and is given the same value."""
    old, lines, deep = (base or "").split("\n"), text.split("\n"), lambda x: len(x) - len(x.lstrip())
    head = old[g["line"] - 1] if g["line"] <= len(old) else ""
    name = re.match(r"\w*", g["detail"] or "").group(0)
    for i, x in enumerate(lines if head.strip() else ()):
        if x.rstrip() == head.rstrip():
            block = list(itertools.takewhile(lambda y: not y.strip() or deep(y) > deep(x), lines[i + 1:]))
            least = min((deep(y) for y in block if y.strip()), default=0)
            at = next((n for n, y in enumerate(block) if name and deep(y) == least and re.match(
                r"\s*(raise|throw)\b(\s+new)?\s+[\w.]*\b%s\b" % re.escape(name), y)), None)
            first = block[:at or 0]  # nothing before the raise does more than name a value or say something
            if at is not None and set(re.findall(r"(\.?\w+)\s*\(", "\n".join(first))) <= HARMLESS_CALLS | SAY_CALLS | {".get"} and all(
                    re.match(r"\w+\s*=(?!=)|[\w.]+\(|[)\]}]", y.strip()) for y in first if y.strip() and deep(y) == least):
                return True
    for h in new_guards:
        was, now = (re.findall(r"[A-Za-z_]\w*", x["cond"]) for x in (g, h))
        other = {(a, b) for a, b in zip(was, now) if a != b}
        if h["action"] == "throw" and len(was) == len(now) and len(other) == 1:
            a, b = other.pop()
            given = lambda t, v: [_squash(y) for y in re.findall(r"(?m)^\s*(?:(?:const|let|var)\s+)?%s\s*=(?!=)(.*)$" % re.escape(v), t)]
            here = given("\n".join(old[max(0, g["line"] - 40):g["line"]]), a)
            if here and here[-1:] == given(text, b)[-1:] and _squash(re.sub(r"\b%s\b" % a, b, g["cond"])) == _squash(h["cond"]) and re.match(
                    r"\w*", h["detail"] or "").group(0) == name:
                return True
    return False


def _same_names(b, f, calls):
    """f's parameters, with one that was only renamed under its old name when these calls never pass it by
    name: by position it is the same parameter."""
    if len(b.params) != len(f.params):
        return f.param_text
    text = f.param_text
    for old, new in zip(b.params, f.params):
        if old != new and old not in f.params and new not in b.params and not re.search(r"\b%s\s*=(?!=)" % re.escape(old), calls):
            text = re.sub(r"(?<![\w.])%s(?=\s*[:=,)])" % re.escape(new), old, text, count=1)
    return text


WHO = re.compile(r"(?i)log_?in|allow|auth|access|permi|admin|verif|valid|trust|owner|role|user|token|passw|signature|can_|\bcan[A-Z]|"
                 r"root|staff|guest|secret|session|scope|grant|member|privileg")
HARMLESS_CALLS = set("log print debug info warn warning error dict list set tuple str int len".split())


SAY_CALLS = {"isinstance", "type", "repr"} | set(".log .debug .info .warn .warning .error .trace .exception .critical .with_traceback".split())


def _still(x, b):
    """Whether a longer block that ends the way it did is still the check b had: all it does first is known to be harmless."""
    return set(x["calls"]) <= HARMLESS_CALLS | SAY_CALLS and any(
        (g["norm"], g["action"], g["detail"]) == (x["norm"], x["action"], x["detail"]) for g in b.facts["guards"])


PACKAGE_LISTS = re.compile(r"project\.dependencies|build-system\.requires|tool\.uv\.dev-dependencies|tool\.hatch\.envs\.[\w.-]+\.(extra-)?dependencies|"
                           r"(project\.optional-dependencies|dependency-groups|tool\.pdm\.dev-dependencies)\.[\w.-]+")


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
        table, inside = "", None  # only the arrays that name packages: `exclude = ["dist", "docs"]` of a linter isn't one
        for ln in map(lambda x: bare(x, "a.py").strip(), text.splitlines()):
            if re.fullmatch(r"\[\[[^\[\]]+\]\]", ln) and inside is None:  # [[tool.mypy.overrides]]
                table = ln[2:-2].strip()
                continue
            m = re.match(r"([\w.-]+)\s*=\s*\[(.*)", ln) if inside is None else None
            if m:
                inside, ln = bool(PACKAGE_LISTS.fullmatch("%s.%s" % (table, m.group(1)) if table else m.group(1))), m.group(2)
            elif inside is None:
                table = ln[1:-1].strip() if re.fullmatch(r"\[[^\[\]]+\]", ln) else table
                continue
            ln = re.sub(r"\{[^{}]*\}", "", ln)
            names = (re.match(r"\s*([A-Za-z0-9][\w.-]*)", ln[a + 1:b]) for a, b in _scan(ln, "a.py")[1])
            out |= {("pypi", n.group(1).lower()) for n in names if n and inside}
            inside = None if "]" in _no_strings(ln, "a.py") else inside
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
    elif p == "pubspec.yaml":
        section, indent, entries = "", None, []  # entries: [name, comes_with_flutter_sdk]
        for ln in text.splitlines():
            top = re.match(r"^(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][\w-]*)):", ln)
            if top:
                section, indent = next(g for g in top.groups() if g), None
                continue
            if section not in ("dependencies", "dev_dependencies", "dependency_overrides"):
                continue
            m = re.match(r"^(\s+)(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*)):(.*)$", ln)
            if not m:
                continue
            if indent is None:
                indent = len(m.group(1))  # the first entry sets the indentation for its section
            if len(m.group(1)) == indent:
                entries.append([next(g for g in m.groups()[1:4] if g), bool(re.match(r"\s*\{(?:[^{}#]*,)?\s*['\"]?sdk['\"]?\s*:\s*['\"]?flutter['\"]?\s*[,}]", m.group(5)))])
            elif entries and re.match(r"^\s+(?:'sdk'|\"sdk\"|sdk):\s*['\"]?flutter['\"]?\s*(?:#.*)?$", ln):
                entries[-1][1] = True  # flutter, flutter_test and the like come with Flutter, they are not packages
        out |= {("pub", name) for name, sdk in entries if not sdk}
    return out


MANIFESTS = re.compile(r"(^|/)(package\.json|composer\.json|requirements[\w.-]*\.(txt|in)|pyproject\.toml|go\.mod|Cargo\.toml|Gemfile|pom\.xml|build\.gradle(\.kts)?|pubspec\.yaml)$")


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
