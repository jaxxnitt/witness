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
MAX_CLAIMS = 3   # claims we try to prove
TRIES = 2        # attempts at a working test per claim
MODEL = os.environ.get("WITNESS_REVIEW_MODEL", "claude-sonnet-5-5")

PROPOSE_SYSTEM = """You review one changed function in a pull request, to find real bugs a human reviewer would want
to know about. You get the function before and after the change, the facts Witness read from the code (what changed
in its behaviour, who calls it, which tests reach it) and the lines that call it.

Report only bugs: inputs or situations where the new code does something wrong, crashes, or breaks a caller.
Not style, naming, performance, missing docs, or "consider adding a test". If you are not confident, report nothing.

Answer with JSON only: a list of at most 2 objects, or [] when you see no bug.
{"line": <line number in the new version where the bug is>,
 "trigger": "<the concrete input or situation, e.g. discount(100, 'SAVE10')>",
 "consequence": "<what goes wrong, concretely>",
 "expect": "<what correct code would do for that input>",
 "symbols": ["<every function, class or variable name your claim relies on>"]}"""

TEST_SYSTEM = """You write one small automated test that proves or disproves a suspected bug. The test must call the
code with the claim's trigger and assert the expected (correct) behaviour, so it FAILS if the bug is real and PASSES
if it is not. Follow the style, imports and framework of the example test file. One test, no comments, no mocks
unless the example uses them.

Answer with JSON only: {"path": "<repo-relative path for the new test file, next to the example>",
"content": "<the whole file>"}"""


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

def triage(ctx, k=K):
    """The k changed functions most worth an AI's attention: behaviour changed x used elsewhere x untested."""
    def score(f):
        s = 3 * bool(f["behaviour"]) + 2 * bool(f["outside"]) + 2 * (not f["tests"] and not f["routeTests"])
        s += 2 * (f["status"] == "A")  # new code has no history to compare with: worth a look
        return s
    fs = [f for f in ctx["facts"] if score(f) > 0]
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
    return "\n".join(out)


def propose(ctx, f, ask=X.ask):
    r = ask(ctx["root"], slice_for(ctx, f), system=PROPOSE_SYSTEM, model=MODEL)
    if r.get("error"):
        return [], r["error"], 0
    claims = _json(r.get("text"))
    claims = claims if isinstance(claims, list) else []
    for c in claims:
        c["fn"] = f
    return [c for c in claims if isinstance(c, dict)], None, r.get("cost") or 0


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
    changed = ctx["hunks"].get(f["path"], {}).get("RIGHT", set())
    if f["status"] == "M" and changed and not any(abs(line - x) <= 3 for x in changed):
        return False, "line %d is not near the change" % line
    text = slice_for(ctx, f)
    for s in claim.get("symbols") or []:
        s = str(s).split("(")[0].split(".")[-1].strip()
        if s and not re.search(r"\b%s\b" % re.escape(s), text):
            return False, "`%s` is not in the code" % s
    if not (claim.get("trigger") and claim.get("consequence")):
        return False, "no trigger or consequence"
    return True, None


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
    if ext == ".py":
        return "python -m pytest -q -x -p no:cacheprovider %s" % path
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
        for _ in range(TRIES):
            r = ask(root, prompt, system=TEST_SYSTEM, model=MODEL)
            cost += r.get("cost") or 0
            t = _json(r.get("text")) if not r.get("error") else None
            if not (isinstance(t, dict) and t.get("path") and t.get("content")):
                return {"verdict": "not proven", "why": r.get("error") or "no test written", "cost": cost}
            path = os.path.normpath(t["path"]).lstrip("/")
            if path.startswith("..") or not ASSERTS.search(t["content"]):
                return {"verdict": "not proven", "why": "the test asserts nothing", "cost": cost}
            cmd = test_command(root, path)
            if not cmd:
                return {"verdict": "not proven", "why": "don't know how to run %s" % path, "cost": cost}
            head, out = _with_file(root, path, t["content"], lambda: run(root, cmd))
            last = {"test": {"path": path, "content": t["content"]}, "output": out, "cost": cost}
            if head == "error":  # one more try, with the error
                prompt = base_prompt + "\n\nYOUR LAST TEST DID NOT RUN:\n%s\n\n%s" % (t["content"], out[-800:])
                continue
            if head == "pass":
                return dict(last, verdict="not proven", why="the test passes on this change")
            if f["status"] == "A":
                return dict(last, verdict="fails")  # new code: no base to compare with
            if wt is None:
                wt = tempfile.mkdtemp(prefix="witness-base-")
                C.git(root, "worktree", "add", "--detach", "-f", wt, ctx["base"])
            based, bout = _with_file(wt, path, t["content"], lambda: run(wt, cmd))
            if based == "pass":
                return dict(last, verdict="regression", baseOutput=bout)
            return dict(last, verdict="not proven", why="the test fails on the base branch too", baseOutput=bout)
        return dict(last or {}, verdict="not proven", why="the test did not run", cost=cost)
    finally:
        if wt:
            C.git(root, "worktree", "remove", "--force", wt)
            shutil.rmtree(wt, ignore_errors=True)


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

def run_all(ctx, ask=X.ask, run=_run, log=lambda s: None):
    """{'proven': [claim+proof], 'unproven': [claim+why], 'cost'} for the change in ctx."""
    claims, cost, dropped = [], 0, []
    for f in triage(ctx):
        cs, err, c = propose(ctx, f, ask)
        cost += c
        if err:
            log("witness: AI unavailable: %s" % err)
            return {"proven": [], "unproven": [], "dropped": [], "cost": cost, "error": err}
        for cl in cs:
            ok, why = check(ctx, cl)
            (claims if ok else dropped).append(cl if ok else dict(cl, why=why))
    proven, unproven = [], []
    for cl in claims[:MAX_CLAIMS]:
        p = prove(ctx, cl, ask, run)
        cost += p.get("cost") or 0
        (proven if p["verdict"] in ("regression", "fails") else unproven).append(dict(cl, proof=p))
        log("witness: %s:%s %s (%s)" % (cl["fn"]["path"], cl.get("line"), p["verdict"], p.get("why", "")))
    unproven += [dict(cl, proof={"verdict": "not tried"}) for cl in claims[MAX_CLAIMS:]]
    return {"proven": proven, "unproven": unproven, "dropped": dropped, "cost": round(cost, 4)}


FENCE = {".py": "python", ".java": "java", ".kt": "kotlin", ".go": "go", ".ts": "ts", ".js": "js"}


def comment_for(ctx, cl):
    """A review comment for a proven bug, with the test that proves it."""
    p, f = cl["proof"], cl["fn"]
    how = ("It passes on the base branch and fails on this pull request." if p["verdict"] == "regression"
           else "It fails on this pull request. This is new code, so check the expected behaviour below is right.")
    lang = FENCE.get(os.path.splitext(p["test"]["path"])[1], "")
    body = ("🔴 **Proven bug** in `%s`: %s\n\n**When:** %s\n**Expected:** %s\n\n"
            "Witness had this test written and ran it. %s\n\n<details><summary>Test: <code>%s</code></summary>\n\n"
            "```%s\n%s\n```\n\n</details>\n\n<details><summary>Output</summary>\n\n```\n%s\n```\n\n</details>") % (
        f["name"], cl["consequence"], cl["trigger"], cl.get("expect") or "see the test", how,
        p["test"]["path"], lang, p["test"]["content"].rstrip(), p["output"].strip()[-1200:])
    import hashlib
    key = "%s::%s::proof::%s" % (f["path"], f["name"], hashlib.sha1(
        (str(cl.get("trigger")) + str(cl.get("consequence"))).encode()).hexdigest()[:8])
    return {"path": f["path"], "line": int(cl["line"]), "side": "RIGHT", "body": body, "key": key, "risk": 10000}


def question_for(ctx, cl):
    """At most one unproven, grounded claim is posted, as a question."""
    f = cl["fn"]
    body = ("❓ **Possible bug, not proven** in `%s`: %s when %s. Witness couldn't prove this with a test (%s), "
            "so treat it as a question.") % (f["name"], cl["consequence"], cl["trigger"],
                                              cl["proof"].get("why") or cl["proof"]["verdict"])
    import hashlib
    key = "%s::%s::q::%s" % (f["path"], f["name"], hashlib.sha1(str(cl.get("consequence")).encode()).hexdigest()[:8])
    return {"path": f["path"], "line": int(cl["line"]), "side": "RIGHT", "body": body, "key": key, "risk": 5}
