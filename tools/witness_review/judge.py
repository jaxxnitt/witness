"""Judge a behaviour change Witness found by running code: a bug, or what the change meant to do?

Running the code finds the change (a real input, the old result, the new result); it can't say which result is right.
A model reads that evidence with the old and new code and decides. Judging one concrete case is a far easier task
than spotting bugs in a diff, and the evidence is something no reviewer reading the diff has.
"""
import json
import os

from . import codemap as C
from . import explain as X

MODEL = os.environ.get("WITNESS_JUDGE_MODEL", "claude-opus-5-5")

SYSTEM = """You judge one behaviour change in a pull request. Witness ran the old and the new version of a function on
the same real input, recorded from the project's own code or tests, and they behave differently. Decide whether the new
behaviour is a regression (a bug the change introduces) or an intended change (a fix, a new feature, a deliberate
change of behaviour).

Judge from the code and the concrete results: which result would the function's callers and its documented purpose
expect for this input? A change that makes a correct answer wrong, loses data, corrupts state, or turns working input
into an error is a regression. A change that makes a wrong answer right, or handles a case the old code got wrong, is
intended. If you can't tell, say unsure.

Answer with JSON only: {"verdict": "bug" | "intended" | "unsure", "why": "<one sentence a reviewer can check>"}"""


def _code(root, rev, path, qual):
    text = C._show(root, "%s:%s" % (rev, path)) if rev else "\n".join(C._lines(root, path))
    f = next((x for x in C.scan_file(path, text or "")["funcs"] if x["qual"] == qual), None)
    return "\n".join((text or "").splitlines()[f["start"] - 1:f["end"]]) if f else "(not found)"


def judge(ctx, d, ask=X.ask, model=None):
    """{'verdict', 'why', 'cost'} for a finding from diffexec or replay."""
    from . import diffexec as D
    f = d["fn"]
    qual = ctx["g"].nodes[f["id"]].get("qual") or f["name"]
    prompt = ("FUNCTION %s in %s\n\nCALL: %s (%s)\nOLD VERSION: %s\nNEW VERSION: %s\n\nOLD CODE:\n%s\n\nNEW CODE:\n%s"
              % (qual, f["path"], d["call"], d.get("how", ""), D._say(d["before"]), D._say(d["after"]),
                 _code(ctx["root"], ctx["base"], f["path"], qual), _code(ctx["root"], None, f["path"], qual)))
    r = ask(ctx["root"], prompt, system=SYSTEM, model=model or MODEL)
    if r.get("error"):
        return {"verdict": "unsure", "why": "no judge: %s" % r["error"][:120], "cost": 0}
    try:
        t = r.get("text") or ""
        j = json.loads(t[t.index("{"):t.rindex("}") + 1])
    except ValueError:
        return {"verdict": "unsure", "why": "unreadable answer", "cost": r.get("cost") or 0}
    v = j.get("verdict") if j.get("verdict") in ("bug", "intended", "unsure") else "unsure"
    return {"verdict": v, "why": str(j.get("why") or "")[:300], "cost": r.get("cost") or 0}


SYSTEM_ALL = SYSTEM.replace(
    "You judge one behaviour change in a pull request.",
    "You judge the behaviour changes found in one pull request. Judge them together: one change can explain another "
    "(a fix in one method changes what a second method returns).").replace(
    'Answer with JSON only: {"verdict": "bug" | "intended" | "unsure", "why": "<one sentence a reviewer can check>"}',
    'Answer with JSON only: a list with one object per change, in order: '
    '[{"change": <n>, "verdict": "bug" | "intended" | "unsure", "why": "<one sentence a reviewer can check>"}]')


def judge_all(ctx, diffs, ask=X.ask, model=None):
    """Sets d['judge'] on every finding, with one AI call for the whole pull request. Returns the cost."""
    from . import diffexec as D
    if not diffs:
        return 0
    parts, seen = [], set()
    for k, d in enumerate(diffs):
        f = d["fn"]
        qual = ctx["g"].nodes[f["id"]].get("qual") or f["name"]
        ex = d.get("examples") or [(d["call"], d["before"], d["after"], "", "")]
        lines = []
        for call, b, a, sb, sa in ex:
            lines.append("CALL: %s\n  OLD VERSION: %s%s\n  NEW VERSION: %s%s" % (
                call, D._say(b), ("; then self is " + sb) if sb and sb != sa else "", D._say(a),
                ("; then self is " + sa) if sa and sb != sa else ""))
        parts.append("### CHANGE %d: %s in %s (%s; %d of %d inputs behave differently)\n%s" % (
            k + 1, qual, f["path"], d.get("how", ""), d.get("differing", 1), d.get("tried", 1), "\n".join(lines)))
        if f["id"] not in seen:
            seen.add(f["id"])
            parts.append("OLD CODE of %s:\n%s\n\nNEW CODE of %s:\n%s" % (
                qual, _code(ctx["root"], ctx["base"], f["path"], qual), qual, _code(ctx["root"], None, f["path"], qual)))
    r = ask(ctx["root"], "\n\n".join(parts), system=SYSTEM_ALL, model=model or MODEL)
    verdicts = []
    if not r.get("error"):
        try:
            t = r.get("text") or ""
            verdicts = json.loads(t[t.index("["):t.rindex("]") + 1])
        except ValueError:
            verdicts = []
    for k, d in enumerate(diffs):
        v = next((x for x in verdicts if isinstance(x, dict) and x.get("change") == k + 1), {})
        verdict = v.get("verdict") if v.get("verdict") in ("bug", "intended", "unsure") else "unsure"
        d["judge"] = {"verdict": verdict, "why": str(v.get("why") or r.get("error") or "")[:300]}
    return r.get("cost") or 0
