"""Proof-carrying review: an AI proposes bugs, Witness checks them, and only proven ones are posted as bugs.

  1. Triage: the few changed functions most worth a look (behaviour changed, used elsewhere, no test reaches it).
  2. Proposal: an AI reads only those functions, with their callers and tests, and answers with structured claims.
  3. Check: Witness drops claims about lines outside the change or names that aren't in the code.
  4. Proof: for each claim left, the AI writes a test; Witness runs it on the base branch and on the change.
     Passes on base and fails on the change: a proven regression. Fails on the change with its assertion, where
     the function is new: a proven failure. Anything else is not posted as a bug.

The AI is optional and runs on the user's own Claude login or API key (see explain.py). Nothing here runs unless
`--ai` is given.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile

from . import codemap as C
from . import explain as X

K = 5            # functions sent to the AI
MAX_CLAIMS = 5   # claims we try to prove
TRIES = 2        # attempts at a working test per claim
# A cheap model proposes and writes tests: a wrong guess costs little, because nothing is posted as a bug unless
# a test proves it. The stronger model is used only when the cheap one's test won't run.
MODEL = os.environ.get("WITNESS_REVIEW_MODEL", "claude-haiku-5-5")
STRONG = os.environ.get("WITNESS_REVIEW_STRONG_MODEL", "claude-sonnet-5-5")
# An open model on this machine (e.g. "local:qwen3-coder:30b" via Ollama), free: it adds claims and tries each
# test first. It never decides what is posted; running the test does.
LOCAL = os.environ.get("WITNESS_REVIEW_LOCAL_MODEL", "")

PROPOSE_SYSTEM = """You review one changed function in a pull request, to find real bugs a human reviewer would want
to know about. You get the function before and after the change, the facts Witness read from the code (what changed
in its behaviour, who calls it, which tests reach it) and the lines that call it.

Report only bugs: inputs or situations where the new code does something wrong, crashes, or breaks a caller.
Not style, naming, performance, missing docs, or "consider adding a test". If you are not confident, report nothing.

You may get several functions, each under "### FUNCTION <n>". Answer with JSON only: a list of at most 2 objects
per function, or [] when you see no bug.
{"function": <n>,
 "line": <line number in the new version where the bug is>,
 "trigger": "<the concrete input or situation, e.g. discount(100, 'SAVE10')>",
 "consequence": "<what goes wrong, concretely>",
 "expect": "<what correct code would do for that input>",
 "symbols": ["<every function, class or variable name your claim relies on>"],
 "reached_from": "<where this input really comes from: a 'path:line' copied from CALLED FROM or TEST CALLS whose
   code can pass this exact input (a literal, or a value the code there clearly allows), or 'entry' if the function
   itself receives outside input (a request handler, a command line, a public library function), or 'none'>"}

Be strict about reached_from: a caller that only passes a variable through does not count unless you can see where
the value comes from. A bug that needs an input nothing passes is still worth reporting, with reached_from 'none'."""

# Pass 1 is a plain review, exactly what the model would say alone: Witness keeps all of it, so it never finds less
# than the model alone. Pass 2 adds what only Witness has (facts from the whole repo, results of running the code).
PLAIN_SYSTEM = """You are an expert code reviewer. Review the pull request diff for bugs: logic errors, wrong behaviour,
crashes, regressions. Report only real bugs the change introduces, not style or suggestions.
Answer with JSON only: {"bugs": [{"file": "path", "line": <line number in the new version>, "issue": "one sentence"}]}
Use an empty list if the change looks correct."""

# The reviewer: a strong model reads the whole diff, with the facts Witness read from the code, and proposes bugs.
# What it proposes is proven or demoted by Witness, never posted on its word alone.
REVIEWER = os.environ.get("WITNESS_REVIEW_REVIEWER", "claude-sonnet-5-5")
REVIEW_SYSTEM = """You are an expert code reviewer. Find the real bugs this pull request introduces: logic errors,
wrong behaviour, crashes, regressions, broken callers. Not style, naming, performance or suggestions.
Witness read facts from the whole repository (who calls each changed function, which tests reach it, how its
behaviour changed); use them, they are exact.

Answer with JSON only: {"bugs": [
 {"file": "<path>", "line": <line number in the new version>,
  "trigger": "<a concrete input or situation, e.g. discount(100, 'SAVE10')>",
  "consequence": "<what goes wrong, concretely>",
  "expect": "<what correct code would do for that input>",
  "symbols": ["<every function, class or variable name your claim relies on>"],
  "reached_from": "<a 'path:line' that calls this code with that input, or 'entry' if the code receives outside
   input directly, or 'none'>"}]}
Use an empty list if the change looks correct."""

TEST_SYSTEM = """You write one small automated test that proves or disproves a suspected bug. The test must call the
code with the claim's trigger and assert the expected (correct) behaviour, so it FAILS if the bug is real and PASSES
if it is not. Follow the style, imports and framework of the example test file. One test, no comments, no mocks
unless the example uses them.

Answer with JSON only: {"path": "<repo-relative path for the new test file, next to the example>",
"content": "<the whole file>"}"""


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return -99


def _json(text):
    """The first JSON value in an AI answer (it may wrap it in a code fence)."""
    m = re.search(r"```(?:json)?\s*(.*?)```", text or "", re.S)
    t = (m.group(1) if m else text or "").strip()
    for start in (t.find("["), t.find("{")):
        if start < 0:
            continue
        for end in range(len(t), start, -1):
            try:
                return json.loads(t[start:end])
            except ValueError:
                continue
    return None


# ---- 1. triage -------------------------------------------------------------------------------------

def triage(ctx, k=K, skip=()):
    """The k changed functions most worth an AI's attention: behaviour changed x used elsewhere x untested.
    Functions in skip (already proven another way) are left out: no AI cost for what is already known."""
    def score(f):
        s = 3 * bool(f["behaviour"]) + 2 * bool(f["outside"]) + 2 * (not f["tests"] and not f["routeTests"])
        s += 2 * (f["status"] == "A")  # new code has no history to compare with: worth a look
        return s
    fs = [f for f in ctx["facts"] if score(f) > 0 and f["id"] not in skip]
    fs.sort(key=lambda f: -score(f))
    return fs[:k]


# ---- 2. proposal -----------------------------------------------------------------------------------

def _numbered(lines, a, b):
    return "\n".join("%5d  %s" % (i, lines[i - 1]) for i in range(max(1, a), min(len(lines), b) + 1))


def slice_for(ctx, f):
    """The text an AI gets for one function: small on purpose (more context made reviewers worse)."""
    g, root, n = ctx["g"], ctx["root"], ctx["g"].nodes[f["id"]]
    head = C._lines(root, f["path"])
    out = ["FILE %s, function %s (lines %d-%d of the new version)" % (f["path"], f["name"], n["line"], n["end"]),
           "", "NEW VERSION:", _numbered(head, n["line"], n["end"])]
    if f["status"] == "M":
        before = C._show(root, "%s:%s" % (ctx["base"], f["path"])) or ""
        info = C.scan_file(f["path"], before)
        old = next((x for x in info["funcs"] if x["qual"] == n.get("qual")), None)
        if old:
            out += ["", "OLD VERSION:", _numbered(before.splitlines(), old["start"], old["end"])]
    else:
        out += ["", "(new function)"]
    if f["behaviour"]:
        out += ["", "WHAT CHANGED (read by Witness):"] + f["behaviour"]
    if f["outside"]:
        out += ["", "CALLED FROM:"]
        for c, ln in f["outside"][:5]:
            cl = C._lines(root, g.nodes[c]["path"])
            out.append("%s:%d  %s" % (g.nodes[c]["path"], ln, cl[ln - 1].strip() if 0 < ln <= len(cl) else ""))
    tests = f["tests"] or [re.sub(r"^- |\s·.*$", "", t) for t in f["routeTests"]]
    out += ["", "TESTS THAT REACH IT: " + (", ".join(tests[:5]) if tests else "none")]
    calls = _test_calls(ctx, f)
    if calls:
        out += ["", "TEST CALLS:"] + calls
    return "\n".join(out)


def _test_calls(ctx, f, limit=6):
    """'path:line  code' for lines in tests that call the function by name."""
    name = f["name"].rsplit(".", 1)[-1]
    rx = re.compile(r"\b%s\s*\(" % re.escape(name))
    out = []
    for p, info in ctx["g"].files.items():
        if not info.get("test"):
            continue
        for ln, t in enumerate(C._lines(ctx["root"], p), 1):
            if rx.search(t):
                out.append("%s:%d  %s" % (p, ln, t.strip()))
                if len(out) >= limit:
                    return out
    return out


def propose(ctx, fs, ask=X.ask, model=None):
    """One AI call for all the functions: the instructions are paid for once."""
    if isinstance(fs, dict):
        fs = [fs]
    prompt = "\n\n".join("### FUNCTION %d\n%s" % (k + 1, slice_for(ctx, f)) for k, f in enumerate(fs))
    r = ask(ctx["root"], prompt, system=PROPOSE_SYSTEM, model=model or MODEL)
    if r.get("error"):
        return [], r["error"], 0
    claims = _json(r.get("text"))
    out = []
    for c in claims if isinstance(claims, list) else []:
        if not isinstance(c, dict):
            continue
        try:
            k = int(c.get("function", 1)) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= k < len(fs):
            c["fn"] = fs[k]
            out.append(c)
    return out, None, r.get("cost") or 0


def _facts_text(ctx):
    out = []
    for f in ctx["facts"]:
        bits = ["%s `%s` (%s:%d)" % ({"A": "new", "M": "changed", "D": "removed"}.get(f["status"], f["status"]),
                                      f["name"], f["path"], f["line"])]
        if f["behaviour"]:
            bits.append("behaviour: " + "; ".join(map(str, f["behaviour"]))[:300])
        if f["outside"]:
            g = ctx["g"]
            bits.append("called from outside this PR: " + ", ".join(
                "%s:%s" % (g.nodes[c]["path"], ln) for c, ln in f["outside"][:4]))
        bits.append("tests reaching it: %d" % (len(f["tests"]) + len(f["routeTests"])) if f["tests"] or f["routeTests"]
                    else "no test reaches it")
        out.append("- " + " · ".join(bits))
    return "\n".join(out)


def _runs_text(diffs):
    if not diffs:
        return ""
    from . import diffexec as D
    return "\n\nWITNESS RAN THE OLD AND NEW CODE ON INPUTS TAKEN FROM THE CODE, AND THE RESULTS DIFFER:\n" + \
        "\n".join("- %s: old %s, new %s%s" % (d["call"], D._say(d["before"]), D._say(d["after"]),
                                              " (through %s)" % d["via"] if d.get("via") else "") for d in diffs[:12])


# The plain pass reads only the files a reviewer reads as code (WITNESS_REVIEW_PATHSPEC, e.g. "*.py"; all by default).
PATHSPEC = [p for p in os.environ.get("WITNESS_REVIEW_PATHSPEC", "").split(",") if p]

SECOND_SYSTEM = REVIEW_SYSTEM + """

A first review already reported the bugs listed under FIRST REVIEW. Do not repeat them. Look for what it missed:
callers that now get a different result, edge cases (empty, None, zero, negative, unicode, escapes, boundaries),
changed defaults, error handling, and every other changed function in the diff."""


def review_propose(ctx, ask=X.ask, model=None, diffs=None, passes=None):
    """Pass 1: the plain review the model would give alone, kept in full. Pass 2: the model again, now with the facts
    Witness read from the whole repository and what running the old and new code showed, told what pass 1 found and
    asked for what it missed. Each bug is tied to the changed function its line falls in; bugs outside every changed
    function are kept apart (shown, never proven)."""
    passes = passes or int(os.environ.get("WITNESS_REVIEW_PASSES", "2"))
    model = model or REVIEWER
    bugs, cost = [], 0
    plain = C.git(ctx["root"], "diff", "-U30", ctx["base"], "--", *PATHSPEC)
    r = ask(ctx["root"], "Pull request diff:\n\n" + plain[:120000], system=PLAIN_SYSTEM, model=model)
    if r.get("error"):
        return [], [], r["error"], 0
    cost += r.get("cost") or 0
    j = _json(r.get("text"))
    for b in (j.get("bugs") if isinstance(j, dict) else j if isinstance(j, list) else []) or []:
        if isinstance(b, dict):
            issue = str(b.get("issue") or "")
            bugs.append(dict(b, trigger=b.get("trigger") or issue, consequence=b.get("consequence") or issue, **{"pass": 1}))
    if passes > 1:
        diff = C.git(ctx["root"], "diff", "-U30", ctx["base"], "--")
        first = "\n".join("- %s:%s %s" % (b.get("file"), b.get("line"), b.get("consequence")) for b in bugs)
        prompt = "FACTS WITNESS READ FROM THE CODE:\n%s%s\n\nPULL REQUEST DIFF:\n%s\n\nFIRST REVIEW:\n%s" % (
            _facts_text(ctx), _runs_text(diffs), diff[:150000], first or "(no bugs reported)")
        r = ask(ctx["root"], prompt, system=SECOND_SYSTEM, model=model)
        if not r.get("error"):
            cost += r.get("cost") or 0
            j = _json(r.get("text"))
            for b in (j.get("bugs") if isinstance(j, dict) else j if isinstance(j, list) else []) or []:
                if isinstance(b, dict):
                    bugs.append(dict(b, **{"pass": 2}))
    r = {"cost": cost}
    claims, loose = [], []
    for b in bugs or []:
        if not isinstance(b, dict):
            continue
        ln = _int(b.get("line"))
        f = next((f for f in ctx["facts"] if f["path"] == b.get("file") and
                  ctx["g"].nodes[f["id"]]["line"] <= ln <= ctx["g"].nodes[f["id"]]["end"]), None)
        if f:
            claims.append(dict(b, fn=f))
        else:
            loose.append(b)
    return claims, loose, None, r.get("cost") or 0


# ---- 3. check --------------------------------------------------------------------------------------

def check(ctx, claim):
    """(ok, why not). Grounded: the line is in the function and near the change, and every name it relies on is
    in the code the claim is about."""
    f = claim["fn"]
    n = ctx["g"].nodes[f["id"]]
    try:
        line = int(claim.get("line"))
    except (TypeError, ValueError):
        return False, "no line"
    if not (n["line"] <= line <= n["end"]):
        return False, "line %d is outside %s" % (line, f["name"])
    text = slice_for(ctx, f)
    whole = text + "\n" + "\n".join(C._lines(ctx["root"], f["path"]))  # a name may be defined elsewhere in the file
    for s in claim.get("symbols") or []:
        s = str(s).split("(")[0].split(".")[-1].strip()
        if s and not re.search(r"\b%s\b" % re.escape(s), whole):
            return False, "`%s` is not in the code" % s
    if not (claim.get("trigger") and claim.get("consequence")):
        return False, "no trigger or consequence"
    claim["reach"] = reach(ctx, claim, text)
    return True, None


ENTRY_ROLE = re.compile(r"^(Runs when a request arrives|Program start|Runs on a schedule|Handles the message)", re.I)


def reach(ctx, claim, text=None):
    """'call <path:line>' when the claim cites a real line that calls the function, 'entry' when the function takes
    outside input, otherwise 'edge': nothing known passes the input that triggers it."""
    f = claim["fn"]
    n = ctx["g"].nodes[f["id"]]
    src = str(claim.get("reached_from") or "").strip()
    m = re.match(r"`?([\w./-]+):(\d+)", src)
    if m:
        path, ln = m.group(1), int(m.group(2))
        lines = C._lines(ctx["root"], path)
        name = f["name"].rsplit(".", 1)[-1]
        if 0 < ln <= len(lines) and re.search(r"\b%s\s*\(" % re.escape(name), lines[ln - 1]) and \
                "%s:%d" % (path, ln) in (text or slice_for(ctx, f)):
            return "call %s:%d" % (path, ln)
        return "edge"
    if src.lower() == "entry":
        role = (n.get("does") or {}).get("role") or ""
        if ENTRY_ROLE.search(role) or not n.get("callers"):
            return "entry"
    named = _named_value(ctx, claim)
    if named:
        return "named " + named
    return "edge"


NULLS = re.compile(r"\b(None|null|nil|undefined)\b")


def _named_value(ctx, claim):
    """A value in the trigger that the function's own code (old or new) names: the author meant to handle it.
    String literals and null-like values only; numbers are everywhere."""
    f = claim["fn"]
    n = ctx["g"].nodes[f["id"]]
    code = "\n".join(C._lines(ctx["root"], f["path"])[n["line"] - 1:n["end"]])
    if f["status"] == "M":
        before = C._show(ctx["root"], "%s:%s" % (ctx["base"], f["path"])) or ""
        old = next((x for x in C.scan_file(f["path"], before)["funcs"] if x["qual"] == n.get("qual")), None)
        if old:
            code += "\n" + "\n".join(before.splitlines()[old["start"] - 1:old["end"]])
    trig = str(claim.get("trigger") or "")
    for q, v in re.findall(r"(['\"])(.+?)\1", trig):
        if re.search(r"(['\"])%s\1" % re.escape(v), code):
            return "%s%s%s" % (q, v, q)
    m = NULLS.search(trig)
    if m and re.search(r"\b%s\b" % m.group(1), code):
        return m.group(1)
    return None


# ---- 4. proof --------------------------------------------------------------------------------------

def _example_test(ctx, f):
    """A test file that already reaches the function (or one next to its code), as a style example."""
    g, root = ctx["g"], ctx["root"]
    paths = list(f["tests"])
    for t in f["routeTests"]:  # "- `path:12` · code" or "- [name:12](…/blob/<sha>/path#L12) · code"
        m = re.search(r"/blob/[^/]+/([^#)]+)#L\d+", t) or re.search(r"`([^`]+):\d+`", t)
        if m:
            paths.append(m.group(1))
    paths = [p for p in paths if p and os.path.exists(os.path.join(root, p))]
    if not paths:
        lang = g.files.get(f["path"], {}).get("lang")
        paths = sorted((p for p, i in g.files.items() if i.get("test") and i.get("lang") == lang),
                       key=lambda p: -len(os.path.commonprefix([p, f["path"]])))
    return paths[0] if paths else None


def test_command(root, path):
    """How to run one test file, by what the repository uses. None if unknown."""
    if os.environ.get("WITNESS_TEST_CMD"):
        return os.environ["WITNESS_TEST_CMD"].replace("{file}", path)
    ext = os.path.splitext(path)[1]
    has = lambda f: os.path.exists(os.path.join(root, f))  # noqa: E731
    if ext == ".py":  # the Python Witness runs on (or WITNESS_PYTHON), not whatever `python` is first on PATH
        import shlex
        import sys
        return "%s -m pytest -q -x -p no:cacheprovider %s" % (
            shlex.quote(os.environ.get("WITNESS_PYTHON") or sys.executable), path)
    if ext in (".java", ".kt"):
        cls = os.path.splitext(os.path.basename(path))[0]
        if has("mvnw") or has("pom.xml"):
            return "%s -q -Dtest=%s -Dsurefire.failIfNoSpecifiedTests=false test" % ("./mvnw" if has("mvnw") else "mvn", cls)
        if has("gradlew") or has("build.gradle") or has("build.gradle.kts"):
            return "%s test --tests '*%s'" % ("./gradlew" if has("gradlew") else "gradle", cls)
    if ext == ".go":
        return "go test ./%s" % os.path.dirname(path)
    if ext in (".js", ".ts", ".tsx", ".jsx", ".mjs"):
        return "npx --no-install vitest run %s || npx --no-install jest %s" % (path, path)
    return None


# the test runner itself is missing: no test can prove or disprove anything, so say so instead of guessing
NO_RUNNER = re.compile(r"No module named pytest|command not found|is not recognized as an internal or external command|"
                       r"npx: command not found|could not determine executable to run")

ERRORS = re.compile(r"\b(ImportError|ModuleNotFoundError|SyntaxError|NameError|IndentationError)\b|COMPILATION ERROR|"
                    r"cannot find symbol|(?<![A-Za-z])error: |Cannot find module|undefined: |errors? during collection")
FAILED_ASSERT = re.compile(r"AssertionError|AssertionFailedError|ComparisonFailure|expected:? ?<|Expected:|"
                           r"assert .* ==|expect\(.*\)\.|--- FAIL:|\bFAILED\b.*assert", re.I)
ASSERTS = re.compile(r"\bassert|expect\(|should|assertThat|assertEquals|t\.(Error|Fatal)|require\.", re.I)


def _run(cwd, cmd, timeout=600):
    """'pass', 'fail' (an assertion failed) or 'error' (it didn't build or run), and the output's tail."""
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "error", "timed out"
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0:
        return "pass", out[-1500:]
    if r.returncode == 127 or NO_RUNNER.search(out):
        return "no-runner", out[-1500:]
    if FAILED_ASSERT.search(out):
        return "fail", out[-1500:]
    return ("error" if ERRORS.search(out) else "fail"), out[-1500:]


def prove(ctx, claim, ask=X.ask, run=_run):
    """{'verdict': 'regression'|'fails'|'not proven', 'test': {path, content}, 'output', 'cost'}"""
    f, root = claim["fn"], ctx["root"]
    example = _example_test(ctx, f)
    if not example:
        return {"verdict": "not proven", "why": "no test to learn from", "cost": 0}
    ex = "\n".join(C._lines(root, example)[:80])
    base_prompt = ("SUSPECTED BUG in %s (%s):\n%s\n\nCODE:\n%s\n\nEXAMPLE TEST FILE (%s):\n%s" % (
        f["name"], f["path"], json.dumps({k: claim.get(k) for k in ("line", "trigger", "consequence", "expect")}),
        slice_for(ctx, f), example, ex))
    prompt, cost, last = base_prompt, 0, None
    wt = None
    try:
        writers = ([LOCAL] if LOCAL else []) + [MODEL, STRONG]
        for attempt in range(len(writers) if LOCAL else TRIES):
            r = ask(root, prompt, system=TEST_SYSTEM, model=writers[attempt])
            if r.get("error") and writers[attempt] == LOCAL:
                continue  # the local model isn't running: go on with the hosted ones
            cost += r.get("cost") or 0
            t = _json(r.get("text")) if not r.get("error") else None
            if not (isinstance(t, dict) and t.get("path") and t.get("content")):
                return {"verdict": "not proven", "why": r.get("error") or "no test written", "cost": cost}
            path = os.path.normpath(t["path"]).lstrip("/")
            if path.startswith("..") or not ASSERTS.search(t["content"]):
                return {"verdict": "not proven", "why": "the test asserts nothing", "cost": cost}
            if SWALLOWS.search(t["content"]):  # a test that hides an error can pass on base for the wrong reason
                prompt = base_prompt + "\n\nYOUR LAST TEST CAUGHT AN ERROR TO PASS. Don't catch errors: a crash must " \
                                       "fail the test.\n" + t["content"]
                continue
            cmd = test_command(root, path)
            if not cmd:
                return {"verdict": "not proven", "why": "don't know how to run %s" % path, "cost": cost}
            head, out = _with_file(root, path, t["content"], lambda: run(root, cmd))
            last = {"test": {"path": path, "content": t["content"]}, "output": out, "cost": cost}
            if head == "no-runner":
                return dict(last, verdict="not proven", error=True,
                            why="could not run the tests: the test runner is missing (%s)" % out.strip().splitlines()[-1][:120])
            if head == "error":  # one more try, with the error
                prompt = base_prompt + "\n\nYOUR LAST TEST DID NOT RUN:\n%s\n\n%s" % (t["content"], out[-800:])
                continue
            if head == "pass":
                if writers[attempt] == LOCAL:  # a weak test proves nothing either way: let a hosted model try
                    continue
                return dict(last, verdict="not proven", why="the test passes on this change")
            why = _wrong_failure(ctx, claim, out)
            if why:
                return dict(last, verdict="not proven", why=why)
            if f["status"] == "A":
                return dict(last, verdict="fails")  # new code: no base to compare with
            if wt is None:
                wt = tempfile.mkdtemp(prefix="witness-base-")
                C.worktree_add(root, wt, ctx["base"])
            based, bout = _with_file(wt, path, t["content"], lambda: run(wt, cmd))
            if based == "no-runner":
                return dict(last, verdict="not proven", error=True,
                            why="could not run the tests on the base branch: the test runner is missing")
            if based == "pass":
                return dict(last, verdict="regression", baseOutput=bout)
            last = dict(last, verdict="not proven", why="the test fails on the base branch too", baseOutput=bout)
            # the test itself may be wrong: one more try, showing how it failed on the base branch
            prompt = base_prompt + ("\n\nYOUR LAST TEST FAILED ON THE OLD (BASE) VERSION TOO, SO IT PROVES NOTHING. "
                                    "Test only the behaviour the change broke:\n%s\n\n%s" % (t["content"], bout[-800:]))
            continue
        if last and last.get("verdict") == "not proven":
            return dict(last, cost=cost)
        return dict(last or {}, verdict="not proven", why="the test did not run", cost=cost)
    finally:
        if wt:
            C.worktree_remove(root, wt)
            shutil.rmtree(wt, ignore_errors=True)


SWALLOWS = re.compile(r"except\b[^\n]*:\s*\n?\s*(return|pass)\b|catch\s*\([^)]*\)\s*\{\s*(return;?\s*)?\}")
EXC = re.compile(r"\b([A-Z]\w*(?:Error|Exception))\b")


def _wrong_failure(ctx, claim, out):
    """Why a failing test still proves nothing, or None. The failure must be the one the claim predicted (a claim
    that names an exception must see it raised), and an error the change raises on purpose is not a bug."""
    said = set(EXC.findall(str(claim.get("consequence") or ""))) - {"AssertionError"}
    seen = set(EXC.findall(out)) - {"AssertionError", "DeprecationWarning"}
    if said and seen and not (said & seen):  # it crashed, but with another error than the claim predicted
        return "the test failed, but not with %s as claimed" % "/".join(sorted(said))
    added = [ln[1:] for ln in C.git(ctx["root"], "diff", "-U0", ctx["base"], "--", claim["fn"]["path"]).splitlines()
             if ln.startswith("+") and not ln.startswith("+++")]
    for m in re.finditer(r"\b([A-Z]\w*(?:Error|Exception))\b:? ?([^\n]{0,60})", out):
        exc, msg = m.group(1), m.group(2).strip()
        for i, ln in enumerate(added):
            if re.search(r"\braise\s+%s\b|\bthrow\s+new\s+%s\b" % (exc, exc), ln):
                near = " ".join(added[i:i + 3])
                if not msg or msg[:20].strip("'\" ") in near:
                    return "the change raises %s on purpose" % exc
    return None


def _with_file(root, path, content, fn):
    """Run fn with a file written into the checkout, then take it away again."""
    full = os.path.join(root, path)
    existed = os.path.exists(full)
    old = open(full).read() if existed else None
    os.makedirs(os.path.dirname(full) or root, exist_ok=True)
    with open(full, "w") as fh:
        fh.write(content)
    try:
        return fn()
    finally:
        if existed:
            with open(full, "w") as fh:
                fh.write(old)
        else:
            os.remove(full)


# ---- the whole run ---------------------------------------------------------------------------------

def run_all(ctx, ask=X.ask, run=_run, log=lambda s: None, skip=(), diffs=None):
    """{'proven': [claim+proof], 'unproven': [claim+why], 'cost'} for the change in ctx."""
    claims, cost, dropped, loose = [], 0, [], []
    fs = triage(ctx, skip=skip)
    if REVIEWER and ctx["facts"]:
        cs, loose, err, cost = review_propose(ctx, ask, diffs=diffs)
        if err:
            log("witness: AI unavailable: %s" % err)
            return {"proven": [], "edges": [], "unproven": [], "dropped": [], "loose": [], "cost": cost, "error": err}
        for cl in cs:
            if cl["fn"]["id"] in skip:  # already shown by running both versions
                continue
            ok, why = check(ctx, cl)
            (claims if ok else dropped).append(cl if ok else dict(cl, why=why))
    elif fs:
        cs, err, c = propose(ctx, fs, ask)
        cost += c
        if LOCAL and not err:  # a second, free proposer: more claims, all still have to be proven
            more, lerr, _ = propose(ctx, fs, ask, model=LOCAL)
            if lerr:
                log("witness: local model unavailable: %s" % lerr)
            for m in more:
                if not any(c["fn"] is m["fn"] and abs(_int(c.get("line")) - _int(m.get("line"))) <= 2 for c in cs):
                    m["by"] = "local"
                    cs.append(m)
        risky = [f for f in fs if not f["tests"] and not f["routeTests"]]
        if not err and not cs and risky:  # the cheap model saw nothing where no test looks: ask the stronger one
            cs, err, c = propose(ctx, risky, ask, model=STRONG)
            cost += c
        if err:
            log("witness: AI unavailable: %s" % err)
            return {"proven": [], "edges": [], "unproven": [], "dropped": [], "cost": cost, "error": err}
        for cl in cs:
            ok, why = check(ctx, cl)
            (claims if ok else dropped).append(cl if ok else dict(cl, why=why))
    proven, unproven, edges = [], [], []
    claims.sort(key=lambda cl: cl.get("reach", "edge") == "edge")  # reachable claims get the proof budget first
    for cl in claims[:MAX_CLAIMS]:
        p = prove(ctx, cl, ask, run)
        cost += p.get("cost") or 0
        if p["verdict"] in ("regression", "fails") and cl.get("reach", "edge") == "edge":
            edges.append(dict(cl, proof=p))
        else:
            (proven if p["verdict"] in ("regression", "fails") else unproven).append(dict(cl, proof=p))
        log("witness: %s:%s %s (%s)" % (cl["fn"]["path"], cl.get("line"), p["verdict"], p.get("why", "")))
    unproven += [dict(cl, proof={"verdict": "not tried"}) for cl in claims[MAX_CLAIMS:]]
    return {"proven": proven, "edges": edges, "unproven": unproven, "dropped": dropped, "loose": loose,
            "cost": round(cost, 4)}


FENCE = {".py": "python", ".java": "java", ".kt": "kotlin", ".go": "go", ".ts": "ts", ".js": "js"}


def comment_for(ctx, cl):
    """A review comment for a proven bug, with the test that proves it."""
    p, f = cl["proof"], cl["fn"]
    how = ("It passes on the base branch and fails on this pull request." if p["verdict"] == "regression"
           else "It fails on this pull request. This is new code, so check the expected behaviour below is right.")
    lang = FENCE.get(os.path.splitext(p["test"]["path"])[1], "")
    body = ("🔴 **Proven bug** in `%s`: %s\n\n**When:** %s\n**Expected:** %s\n\n"
            "%s\n\nWitness had this test written and ran it. %s\n\n<details><summary>Test: <code>%s</code></summary>\n\n"
            "```%s\n%s\n```\n\n</details>\n\n<details><summary>Output</summary>\n\n```\n%s\n```\n\n</details>") % (
        f["name"], cl["consequence"], cl["trigger"], cl.get("expect") or "see the test", _where_from(cl), how,
        p["test"]["path"], lang, p["test"]["content"].rstrip(), p["output"].strip()[-1200:])
    import hashlib
    key = "%s::%s::proof::%s" % (f["path"], f["name"], hashlib.sha1(
        (str(cl.get("trigger")) + str(cl.get("consequence"))).encode()).hexdigest()[:8])
    return {"path": f["path"], "line": int(cl["line"]), "side": "RIGHT", "body": body, "key": key, "risk": 10000, "kind": "ai-proven"}


def _where_from(cl):
    r = cl.get("reach", "")
    if r.startswith("call "):
        return "**Reached from:** `%s`, which can pass this input." % r[5:]
    if r == "entry":
        return "**Reached from:** outside input; this function receives it directly."
    if r.startswith("named "):
        return "**A real input:** the code names `%s` itself, so it is meant to handle it." % r[6:]
    return ""


def question_for(ctx, cl):
    """At most one unproven, grounded claim is posted, as a question."""
    f = cl["fn"]
    body = ("🟠 **Possible bug (AI review, not proven)** in `%s`: %s when %s. Witness tried to prove it with a test "
            "and couldn't (%s), so check it yourself.") % (f["name"], cl["consequence"], cl["trigger"],
                                                           cl["proof"].get("why") or cl["proof"]["verdict"])
    import hashlib
    key = "%s::%s::q::%s" % (f["path"], f["name"], hashlib.sha1(str(cl.get("consequence")).encode()).hexdigest()[:8])
    return {"path": f["path"], "line": int(cl["line"]), "side": "RIGHT", "body": body, "key": key, "kind": "ai-unproven", "risk": AI_OPEN,
            "claim": True}


AI_OPEN = 300  # an AI finding Witness couldn't prove: after proven bugs and broken callers, before static checks
