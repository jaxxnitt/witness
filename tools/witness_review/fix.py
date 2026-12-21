"""A fix Witness has checked. For a bug it reproduced with inputs an AI wrote, a model proposes a small edit to the
new code; Witness applies it to a copy of the change, runs the same inputs again, and keeps the edit only if the input
that showed the bug gives the old result again, every input that behaved the same before and after still does, and
every input whose new result was judged intended keeps it. A fix that fails this is never shown."""
import json
import os
import re
import shutil
import sys
import tempfile

from .detectors import HIDDEN
from . import codemap as C, diffexec as D, explain as X, explore as E, judge as J, proofs as P, replay as R, sandbox as SB, tree as T

MODEL = os.environ.get("WITNESS_FIX_MODEL", os.environ.get("WITNESS_JUDGE_MODEL", "claude-opus-5-6"))
MAX_LINES = 12
MAX_TESTS, TESTS_LIMIT = 8, 120  # test files of the pull request run on a fix, and the seconds they get
SYSTEM = """You fix one bug in a pull request with the smallest edit. You get the function before the change, the
function after it with line numbers, and an input whose result changed, with the old result (correct) and the new one
(wrong). Replace a contiguous range of the NEW function's lines so that this input gives the old result again. Keep
everything else the pull request does: don't revert the whole change, don't touch other functions. When the bug is
code the change added (a new try/except, a new early return) or a check it removed, restore the old behaviour fully:
remove the added code or put the check back, rather than narrowing it. You may replace the def line only to put
it back exactly as it was before the change (a parameter or default the change removed).
Answer with JSON only: {"start": <first line to replace>, "end": <last line to replace>, "code": "<the lines that
replace them, with their indentation>"}. At most %d lines replaced. If no small edit fixes it, answer {}.""" % MAX_LINES


def _cases(o):
    return {k: v for k, v in (o or {}).items() if E._is_case(k, v)}


def _params(line):
    """The parameter names a one-line def declares (empty when it can't be read: then nothing counts as kept)."""
    import ast
    try:
        a = ast.parse(line.strip() + " pass").body[0].args
    except (SyntaxError, IndexError, AttributeError):
        return {None}
    return {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs} | {x.arg for x in (a.vararg, a.kwarg) if x}


def sure(fix):
    """Whether the fix was held to what the pull request means to change: without that it can quietly undo it. A result
    it puts back that the judge saw and called neither the bug nor meant ("open") leaves that unknown."""
    return bool(fix["meant"] and not fix.get("open") and whole(fix))


def whole(fix):
    """Whether every input Witness ran gives the old result again with the fix, or is meant to change."""
    return not (fix.get("differ") or fix.get("lost"))


def verified(ctx, d, edit, python):
    """The edit's replacement lines if the fixed code passes the check in the module docstring, else None."""
    f, node = d["fn"], ctx["g"].nodes[d["fn"]["id"]]
    lines = C._lines(ctx["root"], f["path"])
    try:
        a, b, new = int(edit["start"]), int(edit["end"]), str(edit["code"]).rstrip("\n").split("\n")
    except (KeyError, TypeError, ValueError):
        return None
    qual = node.get("qual") or f["name"]
    was = J._code(ctx["root"], ctx["base"], f["path"], qual).split("\n")
    # the def line is the function's API: a fix may only put back the one callers had before this change
    back = a == node["line"] and bool(new) and new[0].strip() == was[0].strip() and \
        _params(lines[a - 1]) <= _params(was[0])  # puts back what callers lost, never drops what the change added
    if not ((node["line"] < a or back) and a <= b <= node["end"]) or b - a >= MAX_LINES or lines[a - 1:b] == new:
        return None
    if any(re.match(r"\s*(async\s+)?def ", x) for x in (new[1:] if back else new)) or any(HIDDEN in x for x in new):
        return None
    if f["path"].endswith(".py") and D._parses("\n".join(lines)) and not D._parses("\n".join(lines[:a - 1] + new + lines[b:])):
        return None  # (code newer than Witness's own Python can't be asked) every test would fail with it, and the comment would blame the first
    tmp = tempfile.mkdtemp(prefix="witness-fix-", dir=SB.scratch())
    try:
        dst = os.path.join(tmp, "w")
        T.copy(ctx["root"], dst)
        # the tests this pull request changes, those that reach the function first (Python). One that passes on its code and not on
        # the fixed code: the fix breaks what the change was for, or the test was changed to expect the bug. Either way, no fix
        near = f.get("tests") or []
        mine = sorted((t for t in C.names(ctx["root"], "diff", "--name-only", ctx["base"]) if t.endswith(".py") and os.path.isfile(
            os.path.join(dst, t)) and (t in near or re.search(r"(^|/)test_[^/]*$|_test\.py$", t))), key=lambda t: t not in near)
        files, known = sorted(mine[:MAX_TESTS]), ctx.setdefault("own_tests", {})
        tests = lambda: files and R._pytest(dst, files, python, TESTS_LIMIT)[0] or {}
        if tuple(files) not in known:
            known[tuple(files)] = [t for t, r in tests().items() if r[0] == "PASSED"]
        had = known[tuple(files)]
        T.put(dst, f["path"], "\n".join(lines[:a - 1] + new + lines[b:]) + "\n")
        now = tests() if had else {}
        bad = lambda res, t: R.fails(res, t) or R.fails(res, R._file(t))  # no result (out of time, a name that changes) is no failure
        broke = [t for t in had if bad(now, t)]
        if broke:  # twice, as everywhere: a test that fails only sometimes proves nothing
            twice = tests()
            broke = [t for t in broke if bad(twice, t)]
        still = sum(now.get(t, ("",))[0] == "PASSED" for t in had)
        if broke:
            d["fix_broke"] = broke[0]  # said on the comment: the fix or the test is wrong, and the author knows which
            return None
        span = (node["line"], node["end"] + len(new) - (b - a + 1), [])

        def again(rc):  # the inputs of one finding, run on the fixed code
            if "replay" in rc:  # the calls the project's tests made, replayed into the fixed function
                res = R._replay(dst, [rc["replay"]], python) or [{}]
                return {z["id"]: [z["r"], z["state"]] for z in res[0].get("res", [])}
            run = E._run(dst, rc["code"], python, span, f["path"], probe=bool(rc["probe"]), name=rc["probe"]) or {}
            if rc.get("whole"):
                return {"probe": run.get("probe")}
            return J.calls_of([run]) if rc["probe"] else _cases(run)
        ran_again = [(r, again(r)) for r in J.runs(d)]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    eq = lambda x, y: json.dumps(x, default=str) == json.dumps(y, default=str)  # a tuple and a list are the same result
    j, rc, kept, meant, undone, differ, lost = d["judge"], d["recheck"], 0, set(), set(), {}, 0
    known = lambda v: (v[0][0] if isinstance(v[0], (list, tuple)) and v[0] else v[0]) not in ("skip", "unknown") if v else False
    for r, got in ran_again:
        old, new_, at = r["old"], r["new"], dict(r.get("names") or {}, **{k: call for call, k in (r.get("calls") or {}).items()})
        if r is rc and not eq(got.get(r["key"]), old[r["key"]]):
            return None
        for k in [k for k in old if r is not rc or k != r["key"]]:
            if eq(old[k], new_.get(k)):
                if not eq(got.get(k), old[k]):
                    return None
                kept += 1
            elif at.get(k) in (j.get("meant") or []):
                if not eq(got.get(k), new_.get(k)):  # it undoes what the change is for
                    return None
                meant.add(at[k])
            elif at.get(k) not in (j.get("shows") or []) and k in new_ and eq(got.get(k), old[k]):
                undone.add(at.get(k) or k)  # changed by the pull request, put back by the fix, and nobody said which is right
            elif eq(got.get(k), old[k]) or not known(old[k]):
                continue
            elif not known(got.get(k)):  # it didn't run, or never ended
                lost += 1
            else:  # an input that is still not what it was: the fix may be only a part of one
                call = at.get(k) or "another input"
                differ[call] = (old[k], got[k], call in (j.get("shows") or []))
    now = lines[node["line"] - 1:a - 1] + new + lines[b:node["end"]]
    # said, not hidden: a fix that puts the function back as it was passes any such check
    return {"start": a, "end": b, "lines": new, "kept": kept, "meant": len(meant), "undone": len(undone),
            "open": len(undone & {x[0] for x in J.examples(d)}), "differ": [(c, *v) for c, v in differ.items()], "lost": lost,
            "tests": still, "changed_tests": len(mine), "reverts": [x.strip() for x in was] == [x.strip() for x in now]}


def suggest(ctx, diffs, ask=X.ask, python=None, limit=6):
    """Adds d["fix"] = {start, end, lines, kept} to proven bugs it can fix and check. Returns the AI cost."""
    python = python or os.environ.get("WITNESS_PYTHON") or sys.executable
    cost = 0
    todo = [d for d in diffs if (d.get("judge") or {}).get("verdict") == "bug" and d.get("recheck")
            and d["judge"].get("shown", True) and not J.no_old_result(d["before"])]
    for d in todo[:limit]:
        f, node = d["fn"], ctx["g"].nodes[d["fn"]["id"]]
        qual = node.get("qual") or f["name"]
        prompt = ("FUNCTION %s in %s\n\nBEFORE THE CHANGE:\n%s\n\nAFTER THE CHANGE (numbered):\n%s\n\nINPUT: %s\n"
                  "OLD RESULT (correct): %s\nNEW RESULT (wrong): %s\nWHY IT IS A BUG: %s\n\nHOW THE INPUT WAS RUN:\n%s" % (
                      qual, f["path"], J._code(ctx["root"], ctx["base"], f["path"], qual),
                      P._numbered(C._lines(ctx["root"], f["path"]), node["line"], node["end"]),
                      d["call"], d["before"], d["after"], d["judge"].get("why", ""), str(d["recheck"].get("code") or d.get("how") or "")[:3000]))
        r = ask(ctx["root"], prompt, system=SYSTEM, model=MODEL)
        cost += r.get("cost") or 0
        edit = P._json(r.get("text") or "")
        fix = verified(ctx, d, edit, python) if isinstance(edit, dict) and edit else None
        # a side effect of a change the author described: only a fix that leaves what they meant to do is one
        fix = fix if fix and (sure(fix) or not d["judge"].get("stated")) else None
        if fix:
            d["fix"], d["judge"]["stated"] = fix, False  # it comes apart from what they meant to do: a bug, not its price
        print("witness: fix for %s: %s" % (qual, "checked, lines %d-%d" % (fix["start"], fix["end"]) if fix else
                                           "none passed the check" if edit else "no small fix offered"), file=sys.stderr)
    return cost
