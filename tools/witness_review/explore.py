"""Explore: when no recorded input shows a difference, have a model write inputs, and let the old code be the oracle.

The model writes calls that exercise the changed code through the project's own API: inputs only, nothing about what
the answer should be. Witness runs them on the old version (twice: anything not deterministic is dropped) and the new
version, in the same sandbox as replay. A difference is a fact; the judge then decides whether it is a bug. A bad input
costs time, never a false claim.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import codemap as C
from . import explain as X
from . import replay as R

MODEL = os.environ.get("WITNESS_EXPLORE_MODEL", "claude-sonnet-5-5")
MAX_FUNCS = 4

SYSTEM = """You write inputs that exercise a changed function, so its old and new versions can be run side by side.
You do NOT decide what the right answer is, and you write no assertions: the old version's actual behaviour is the
reference.

Write Python that defines CASES: a list of (name, zero-argument function) pairs, 6 to 15 of them. Each function calls
the changed code through the project's own API (import it as the example test does) with an input that runs the changed
lines, including their edge cases: empty, zero, one, boundaries, duplicates, unusual characters, the cases the new code
treats differently. Each function returns what a user would observe: the return value, the object's resulting state,
or the serialized text. Build objects the way real users of this library do. No files, network, randomness, time or
printing.

Answer with one ```python block and nothing else."""

HARNESS = R.REPLAYER[:R.REPLAYER.index("def _by_code(")] + r'''
src = _open(sys.argv[1]).read()
env = {"__name__": "witness_explore"}
out = {}
try:
    exec(compile(src, "witness_explore.py", "exec"), env)
    cases = list(env.get("CASES") or [])[:20]
except BaseException as e:
    cases = []
    out["__error__"] = ("raises", "%s: %s" % (type(e).__name__, str(e)[:200]))
for name, fn in cases:
    signal.alarm(3)
    try:
        r = ("returns", canon(fn()))
    except TimeoutError:
        r = ("skip", "timeout")
    except BaseException as e:
        r = ("raises", "%s: %s" % (type(e).__name__, re.sub(r" at 0x[0-9a-fA-F]+", "", str(e))[:200]))
    finally:
        signal.alarm(0)
    out[str(name)] = r
json.dump(out, _open(sys.argv[2], "w"))
'''


def _example(root, module):
    """A test file that imports the module, as a guide to its API."""
    mod = module.rsplit(".", 1)[-1]
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if not d.startswith(".")]
        for name in sorted(fn):
            rel = os.path.relpath(os.path.join(dp, name), root)
            if name.endswith(".py") and R.TEST.search(rel):
                text = open(os.path.join(dp, name), errors="replace").read()
                if re.search(r"^\s*(from|import)\s+[\w.]*\b%s\b" % re.escape(mod), text, re.M):
                    return rel, "\n".join(text.splitlines()[:70])
    return None, ""


def _changed_lines(root, base, path, n):
    """The diff of this one function, old lines with -, new with +."""
    diff = C.git(root, "diff", "-U2", base, "--", path)
    out, keep, new = [], False, 0
    for ln in diff.splitlines():
        m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", ln)
        if m:
            new = int(m.group(1))
            size = int(m.group(2) or 1)
            keep = new <= n["end"] and new + size >= n["line"]
            continue
        if keep and not ln.startswith(("+++", "---")):
            out.append(ln)
    return "\n".join(out[:80]) or "(only whitespace or moved lines)"


def _run(cwd, code, python):
    d = tempfile.mkdtemp(prefix="witness-explore-")
    try:
        src, out, h = os.path.join(d, "cases.py"), os.path.join(d, "out.json"), os.path.join(d, "harness.py")
        open(src, "w").write(code)
        open(h, "w").write(HARNESS)
        try:
            subprocess.run([python, h, src, out], cwd=cwd, capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1"))
        except subprocess.TimeoutExpired:
            return None
        return json.load(open(out)) if os.path.exists(out) else None
    finally:
        shutil.rmtree(d, ignore_errors=True)


def check(ctx, skip=(), ask=X.ask, python=None, model=None):
    """([{fn, call, before, after, how, tried}], notes, cost) for changed Python functions not in skip."""
    from . import judge as J
    python = python or os.environ.get("WITNESS_PYTHON") or sys.executable
    root, base, g = ctx["root"], ctx["base"], ctx["g"]
    fs = [f for f in ctx["facts"] if f["status"] == "M" and f["path"].endswith(".py") and not R.TEST.search(f["path"])
          and f["id"] not in skip][:MAX_FUNCS]
    found, notes, cost = [], [], 0
    if not fs:
        return found, notes, cost
    wt = tempfile.mkdtemp(prefix="witness-explore-base-")
    try:
        C.git(root, "worktree", "add", "--detach", "-f", wt, base)
        for f in fs:
            qual = g.nodes[f["id"]].get("qual") or f["name"]
            module = R._module(f["path"])
            ex_path, ex = _example(root, module)
            prompt = ("CHANGED FUNCTION %s in %s (module %s)\n\nOLD CODE:\n%s\n\nNEW CODE:\n%s\n\nEXAMPLE TEST (%s):\n%s"
                      % (qual, f["path"], module, J._code(root, base, f["path"], qual), J._code(root, None, f["path"], qual),
                         ex_path or "none found", ex))
            changed = _changed_lines(root, base, f["path"], g.nodes[f["id"]])
            prompt += "\n\nTHE LINES THAT CHANGED:\n%s" % changed
            code, a, b, h, diffs = None, None, None, None, []
            for attempt in range(2):  # a second try when no input reached the change
                r = ask(root, prompt, system=SYSTEM, model=model or MODEL)
                cost += r.get("cost") or 0
                if r.get("error"):
                    notes.append("explore: %s: %s" % (qual, r["error"][:120]))
                    break
                m = re.search(r"```(?:python)?\n(.*?)```", r.get("text") or "", re.S)
                code = m.group(1) if m else (r.get("text") or "")
                a, b, h = _run(wt, code, python), _run(wt, code, python), _run(root, code, python)
                if not (a and b and h) or ("__error__" in a and "__error__" in h):
                    why = (a or h or {}).get("__error__", ("", "didn't run"))[1][:300]
                    prompt += "\n\nYOUR LAST CODE FAILED: %s\nFix it." % why
                    continue
                diffs = [k for k in h if k in a and k in b and a[k] == b[k] and a[k][0] != "skip"
                         and h[k][0] != "skip" and a[k] != h[k]]
                notes.append("explore: %s: %d inputs, %d differ" % (qual, len(h), len(diffs)))
                if diffs:
                    break
                prompt += ("\n\nNONE OF YOUR LAST INPUTS BEHAVED DIFFERENTLY ON THE OLD AND NEW CODE, so they never "
                           "reached the changed lines above. Write new inputs that do:\n" + code[:3000])
            if not diffs:
                continue
            if diffs:
                diffs.sort(key=lambda k: a[k][0] == "raises")  # inputs the old code handled come first
                k = diffs[0]
                found.append({"fn": f, "call": "%s: %s" % (qual, k), "before": list(a[k]), "after": list(h[k]),
                              "how": "an input an AI wrote to exercise the change (no expected answer; the old "
                                     "version is the reference)", "tried": len(h), "by": "explore",
                              "code": code[:4000], "differing": len(diffs),
                              "examples": [("%s: %s" % (qual, x), list(a[x]), list(h[x]), "", "") for x in diffs[:3]]})
        return found, notes, cost
    finally:
        C.git(root, "worktree", "remove", "--force", wt)
        shutil.rmtree(wt, ignore_errors=True)
