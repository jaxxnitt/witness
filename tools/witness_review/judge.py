"""Judge a behaviour change Witness found by running code: a bug, or what the change meant to do?

Running the code finds the change (a real input, the old result, the new result); it can't say which result is right.
A model reads that evidence with the old and new code and decides. Judging one concrete case is a far easier task
than spotting bugs in a diff, and the evidence is something no reviewer reading the diff has.
"""
import json
import re
import os

from . import codemap as C
from . import explain as X

MODEL = os.environ.get("WITNESS_JUDGE_MODEL", "claude-opus-5-6")

SYSTEM = """You judge one behaviour change in a pull request. Witness ran the old and the new version of a function on
the same real input, recorded from the project's own code or tests, and they behave differently. Decide whether the new
behaviour is a regression (a bug the change introduces) or an intended change (a fix, a new feature, a deliberate
change of behaviour).

First look for what the project itself says should happen for this input: the docstring, comments next to the
changed lines (including quoted specs), error messages, type hints. When such text exists it decides, whichever way the
change goes: new behaviour that contradicts it is a regression, even if the edit looks deliberate or simplifies the
code; new behaviour that brings the code in line with it is intended. Quote that text in "why". If a STATED INTENT from
the author is given, judge against it the same way, but the project's own spec still wins over an intent that
contradicts it.

Text the pull request itself adds or rewrites (a new docstring, comment, name or message) was written together with the
change, by the same author, so it can't show the change is right: an agent that breaks a function rewrites its docstring
to match. Weigh it only as a claim to check against what callers, users and the project's older text and tests need.
The OLD version's docstrings and comments are the project's contract before this change: a pull request that deletes or
rewrites them does not cancel them. New behaviour that breaks what the old text promised (for example an __eq__ whose old
docstring said it ignores a field) is a regression, unless the callers' results show the new behaviour is the right one.

A change that removes or loosens a check (a validation, a clamp or bound, a permission or ownership test, an error for
bad input) is a regression unless the STATED INTENT, the pull request's own title or description, asks for exactly
that. A docstring, comment or test the same pull request rewrote to match is never such a statement.

Otherwise judge from the code and the concrete results: which result would the function's callers and its documented
purpose expect for this input? A change that makes a correct answer wrong, loses data, corrupts state, or turns working input
into an error is a regression. A change that makes a wrong answer right, or handles a case the old code got wrong, is
intended. If you can't tell, say unsure.

Answer with JSON only: {"verdict": "bug" | "intended" | "unsure", "severity": "high" | "medium" | "low", "why": "<one sentence a reviewer can check, standing on its own (never \"above\" or \"below\")>"}
Don't say where an input came from ("the recorded calls", "the tests"): Witness states that itself, and some inputs
are variants it made by changing one argument of a recorded call."""


def _code(root, rev, path, qual, via=()):
    """The function's source at rev (None: the working copy), followed by the module-level constants in `via`
    (names the function reads that the change edits), since its own body may not have changed at all."""
    text = C._show(root, "%s:%s" % (rev, path)) if rev else "\n".join(C._lines(root, path))
    info = C.scan_file(path, text or "")
    f = next((x for x in info["funcs"] if x["qual"] == qual), None)
    out = "\n".join((text or "").splitlines()[f["start"] - 1:f["end"]]) if f else "(not in this version)"
    if via:
        consts = C._module_consts(text, info["funcs"])
        out += "\n\n# module-level names this function reads, as defined in this version:\n" + "\n".join(
            consts.get(k, "# %s: not defined" % k) for k in via)
    return out


def _via(ctx, f):
    return tuple(ctx["g"].nodes[f["id"]].get("via") or ())


EXAMPLES = 32  # differing inputs the judge sees for one change: with fewer, one that shows a bug was left out, and a fix is only
#                sure when each input it leaves different was called meant
SYSTEM_ALL = SYSTEM.replace(
    "You judge one behaviour change in a pull request.",
    "You judge the behaviour changes found in one pull request. Judge them together: one change can explain another "
    "(a fix in one method changes what a second method returns).").replace(
    'Answer with JSON only: {"verdict": "bug" | "intended" | "unsure", "severity": "high" | "medium" | "low", "why": "<one sentence a reviewer can check, standing on its own (never \"above\" or \"below\")>"}',
    'Answer with JSON only: a list with one object per change, in order: '
    '[{"change": <n>, "verdict": "bug" | "intended" | "unsure", "severity": "high" | "medium" | "low", "why": "<one sentence a reviewer can check, standing on its own (never \"above\" or \"below\")>", '
    '"shows": [<for a bug: the numbers of the CALLs whose OLD and NEW results show that bug, the clearest first; [] if none does>], '
    '"meant": [<for a bug: the numbers of the CALLs whose NEW result is what the change means to do>]}]. '
    'A change can do what it means to and break something with it: then the verdict is bug, and why says both halves '
    '("the new threshold works, but the cap was lost with it"). '
    'Each why is shown to the developer on its own, next to that change only: never refer to another change by its '
    'number ("same as change 3"); name the function or say what it does instead.')


def judge_all(ctx, diffs, ask=X.ask, model=None):
    """Sets d['judge'] on every finding, with one AI call for the whole pull request. Returns the cost."""
    from . import diffexec as D
    if not diffs:
        return 0
    parts, seen = [], set()
    for k, d in enumerate(diffs):
        f = d["fn"]
        qual = ctx["g"].nodes[f["id"]].get("qual") or f["name"]
        lines = []
        for m, (call, b, a, sb, sa) in enumerate(examples(d)):
            lines.append("CALL %d: %s\n  OLD VERSION: %s%s\n  NEW VERSION: %s%s" % (
                m + 1, call, D._say(b), ("; then self is " + sb) if sb and sb != sa else "", D._say(a),
                ("; then self is " + sa) if sa and sb != sa else ""))
        parts.append("### CHANGE %d: %s in %s (%s; %d of %d inputs behave differently)\n%s" % (
            k + 1, qual, f["path"], d.get("how", ""), d.get("differing", 1), d.get("tried", 1), "\n".join(lines)))
        if f["id"] not in seen:
            seen.add(f["id"])
            parts.append("OLD CODE of %s:\n%s\n\nNEW CODE of %s:\n%s" % (
                qual, _code(ctx["root"], ctx["base"], f["path"], qual, _via(ctx, f)), qual, _code(ctx["root"], None, f["path"], qual, _via(ctx, f))))
    if ctx.get("intent"):  # the author's own words: a task prompt, a PR description, an issue
        parts.insert(0, "STATED INTENT (from the author of the change):\n%s" % ctx["intent"][:4000])
    r = ask(ctx["root"], "\n\n".join(parts), system=SYSTEM_ALL, model=model or MODEL)
    verdicts = []
    if not r.get("error"):
        try:
            t = r.get("text") or ""
            verdicts = C.answer(json.loads(t[t.index("["):t.rindex("]") + 1]))
        except ValueError:
            verdicts = []
    for k, d in enumerate(diffs):
        v = next((x for x in verdicts if isinstance(x, dict) and x.get("change") == k + 1), {})
        verdict = v.get("verdict") if v.get("verdict") in ("bug", "intended", "unsure") else "unsure"
        d["judge"] = {"verdict": verdict, "why": C.clip(v.get("why") or r.get("error"), 600), "severity": _sev(v)}
        if verdict == "bug":
            ex = examples(d)
            label(d, [ex[n][0] for n in _numbers(v.get("shows"), ex)], [ex[n][0] for n in _numbers(v.get("meant"), ex)])
    return r.get("cost") or 0


def no_old_result(before):
    """Whether the old version could not even take the call: it has no such parameter."""
    from .proofs import CANT_CALL
    return before[0] == "raises" and str(before[1]).startswith("TypeError") and bool(CANT_CALL.search(str(before[1])))


# One finding per function holds every difference seen in it: "examples" [(call, old, new, self after old, self after new)],
# "runs" (what a fix runs again: {"old", "new", "calls": {call: its key in both}}, by replay or by a script) and "of"
# {call: where that input came from}. What the finding shows is one of them: "call", "before", "after", "recheck".

def examples(d):
    return d.get("examples") or [(d["call"], d["before"], d["after"], "", "")]


def runs(d):
    return d.get("runs") or [r for r in [d.get("recheck")] if r]


def _source(d):
    return {k: d.get(k) for k in ("how", "via", "variant")}


def together(*found):
    """The findings of several stages, one per function: the first stage's is the one shown until the judge picks."""
    from .diffexec import precision_only
    by = {}
    for d in sorted((d for ds in found for d in ds), key=precision_only):  # more decimal places never lead a real change
        at = by.setdefault(d["fn"]["id"], d)
        if at is d:
            continue
        have = {x[0] for x in examples(at)}
        at["of"] = dict({x[0]: d.get("of", {}).get(x[0]) or _source(d) for x in examples(d)},
                        **{x[0]: at.get("of", {}).get(x[0]) or _source(at) for x in examples(at)})
        at["runs"] = runs(at) + runs(d)
        at["examples"] = examples(at) + [x for x in examples(d) if x[0] not in have]
        at["tried"] = at.get("tried", 1) + d.get("tried", 1)
        at["differing"] = at.get("differing", 1) + len(at["examples"]) - len(have)
        at["variant"] = bool(at.get("variant") and d.get("variant"))
    return list(by.values())


def _numbers(v, of):
    """The places in the list `of` that a model's answer names (it counts from 1), without the ones that aren't there."""
    names = {str(x[0]): k + 1 for k, x in enumerate(of) if isinstance(x, (list, tuple)) and x}
    v = [names.get(str(x), x) for x in (v if isinstance(v, list) else [v])]
    return list(dict.fromkeys(P_int(x) - 1 for x in v if 0 < P_int(x) <= len(of)))


def label(d, shows, meant):
    """The evidence a comment shows is an input whose results show the bug, not just the first input that differed: a
    bug shown next to an intended difference reads as proof of nothing. If none does, "shown" says so. A fix is checked
    on that input, and against every input whose new result is meant."""
    # first one a fix can be checked on, then one a reader can type (it hides no object); else in the judge's order
    shows = sorted(shows, key=lambda x: (not any(x in r["calls"] for r in runs(d)), " object>" in x))
    d["judge"].update(shown=bool(shows), shows=shows, meant=[x for x in meant if x not in shows])
    if not shows:
        return
    d["call"], d["before"], d["after"], was, now = next(x for x in examples(d) if x[0] == shows[0])
    if d["before"] == d["after"]:
        d["before"], d["after"] = ["leaves", "`self` as " + was], ["leaves", now]
    d.update(d.get("of", {}).get(shows[0]) or {})
    d["runs"] = runs(d)
    d["recheck"] = next((r for r in d["runs"] if shows[0] in r["calls"]), None)
    if d["recheck"]:
        d["recheck"]["key"] = d["recheck"]["calls"][shows[0]]


REFUTE = """You judged a behaviour change in a pull request to be a regression. Before it is reported to the developer,
try hard to prove yourself wrong, by running code: a false bug report costs the developer's trust.

Check the claim behind your verdict with experiments on the old and the new version, for example: does the old code
itself behave the same way on equivalent inputs (the same content reordered, renamed or split differently), so the
new behaviour is the consistent one? Does a reference implementation installed in this environment (the standard
library, a well-known package) agree with the old result or the new one? Do the project's docs, docstrings or tests
say which is right? Do not rely on memory of a spec when an experiment can settle it.

Change your verdict only on POSITIVE evidence that the new behaviour is right: an experiment showing it is the
consistent one, a reference implementation agreeing with it, or the project's docs or tests asking for it. Failing to
find a natural way to produce the input is NOT evidence: searches miss inputs, callers construct objects directly, and
tests set attributes by hand. If the old code handled this case on purpose (a guard, a comment, a specific exception or
return value), its authors expected the case to happen, and dropping that handling stays a regression unless the
project says otherwise. Turning a defined result into a crash, or raising a different exception type than the
documented one, is a regression.

Also check whether the difference reaches anyone. If the function is internal to the project (a private helper, or a
hook or plugin method that the project's own code calls, not an API its users call directly), run the same input
through the project's callers listed below (when none are listed, the project may load and call it by name, as
plugins and hooks are: a probe can read the project's source to find where). If through every caller the old and the new version end the same way (for
example the caller catches the new exception and falls back to exactly the result the old value led to), the change is
not a regression that anyone can meet: that is positive evidence, so answer "intended". A caught exception that changes
the outcome (a different result, a lost value, a skipped step) is still a regression, and so is one the caller shows to
the user (a logged warning, a printed traceback, an error message): read what the caller does with it. Also positive
evidence for "intended": the program's entry point rejects the input before it can reach this code (for example an empty
command refused up front), so no user meets it. A removed or loosened check (a validation, a bound, a permission test)
stays a bug unless the pull request's own title or description asks for it: a docstring it rewrote to match is no evidence.

Probes run in a sandbox where new processes and file writes are blocked, with two exceptions you can call directly:
REAL(cmd, files={...}) runs git in a fresh temporary directory that holds `files` and returns (exit code, output); cmd
is one command (["git", "status"]) or a list of commands run in order. SCRATCH({path: text}) writes files into a fresh
temporary directory and returns its path: use it when the code needs real files to exist (a path it checks or opens).
Reply with one ```probe block that defines PROBE(), a zero-argument function returning what you want to see (catch
exceptions and return them as strings); you will see its result on the old and the new version. You may run up to
three probes. When you are done, answer with JSON only:
{"verdict": "bug" | "intended" | "unsure", "severity": "high" | "medium" | "low", "why": "<one sentence a reviewer can check, standing on its own (never \"above\" or \"below\"), citing what the experiments showed>"}"""


def refute(ctx, diffs, ask=X.ask, model=None, python=None):
    """Re-check every finding judged a bug with experiments that try to disprove it; updates d['judge']. Returns cost."""
    import shutil
    import sys
    import tempfile
    from . import diffexec as D
    from . import explore as E
    # what no input shows stays in the judge's own words: a sentence about these runs would read as its proof
    bugs = [d for d in diffs if (d.get("judge") or {}).get("verdict") == "bug" and d["judge"].get("shown", True)]
    if not bugs:
        return 0
    python = python or os.environ.get("WITNESS_PYTHON") or sys.executable
    root, cost = ctx["root"], 0
    wt = tempfile.mkdtemp(prefix="witness-refute-base-")
    try:
        C.worktree_add(root, wt, ctx["base"])
        for d in bugs:
            f = d["fn"]
            qual = ctx["g"].nodes[f["id"]].get("qual") or f["name"]
            ex = sorted(examples(d), key=lambda x: x[0] != d["call"])[:EXAMPLES]
            prompt = "CHANGE: %s in %s (%s)\n%s\n\nYOUR VERDICT: bug, because %s\n\nOLD CODE:\n%s\n\nNEW CODE:\n%s" % (
                qual, f["path"], d.get("how", ""),
                "\n".join("CALL: %s\n  OLD VERSION: %s\n  NEW VERSION: %s" % (c, D._say(b), D._say(a))
                          for c, b, a, _, _ in ex),
                d["judge"]["why"], _code(root, ctx["base"], f["path"], qual, _via(ctx, f)), _code(root, None, f["path"], qual, _via(ctx, f)))
            if d.get("code"):
                prompt += "\n\nTHE INPUTS THAT SHOWED THE CHANGE:\n%s" % d["code"][:3000]
            g = ctx["g"]
            callers = sorted({"%s (%s)" % (g.nodes[c].get("qual") or g.nodes[c]["name"], g.nodes[c]["path"])
                              for c in g.nodes[f["id"]].get("callers") or [] if not g.nodes[c].get("test")})
            if callers:
                prompt += "\n\nTHE PROJECT'S CALLERS OF %s:\n%s" % (qual, "\n".join(callers[:12]))
            verdict, tried = None, []
            for step in range(4):
                r = ask(root, prompt, system=REFUTE, model=model or MODEL)
                cost += r.get("cost") or 0
                if r.get("error"):
                    break
                t = r.get("text") or ""
                pm = re.search(r"```probe\n(.*?)```", t, re.S)
                if pm and step < 3:
                    code = pm.group(1) + "\nCASES = [('probe', PROBE)]\n"
                    po = E._run(wt, code, python, probe=True) or {}
                    pn = E._run(root, code, python, probe=True) or {}
                    tried.append((pm.group(1), code, po.get("probe"), pn.get("probe")))
                    show = lambda o: str(o.get("probe") or o.get("__error__") or "didn't run")[:3000]
                    prompt += "\n\nYOUR PROBE:\n%s\nRESULT ON THE OLD VERSION: %s\nRESULT ON THE NEW VERSION: %s" % (
                        pm.group(1)[:2000], show(po), show(pn))
                    continue
                verdict = _verdict(t)
                break
            if verdict and verdict.get("verdict") in ("intended", "unsure"):
                d["judge"] = {"verdict": verdict["verdict"], "why": C.clip(verdict.get("why"), 600),
                              "refuted": d["judge"]["why"]}
            elif verdict and verdict.get("verdict") == "bug":
                d["judge"]["why"] = C.clip(verdict.get("why") or d["judge"]["why"], 600)
                d["judge"]["checked"] = True
                # its reason is about these runs, not the one the comment shows: they go with it, when each version gave the same twice
                d["judge"]["probes"] = [(src, a, b) for src, code, a, b in tried if a and b and a != b and "skip" not in (a[0], b[0]) and not re.search(
                    r"getsource|format_exc|\b__code__\b", src) and [
                    (E._run(at, code, python, probe=True) or {}).get("probe") for at in (wt, root)] == [a, b]] if verdict.get("why") else []
                d["judge"].update(severity=worst(_sev(verdict), d["judge"].get("severity")), run_said=_sev(verdict))
        return cost
    finally:
        C.worktree_remove(root, wt)
        shutil.rmtree(wt, ignore_errors=True)


# ---- leads and the prosecutor -------------------------------------------------------------------------------------
# A strong model reviewing the diff alone sometimes sees a bug the judge waved through as "intended", or one in a
# function where no input showed a difference. Its claims are leads, never findings: the prosecutor must show each one
# by running code before it is reported. So Witness never misses what the model alone would catch and can prove, and
# never posts what it can't.
LEAD_MODEL = os.environ.get("WITNESS_LEAD_MODEL", "claude-opus-5-6")
LEAD_EFFORT = os.environ.get("WITNESS_LEAD_EFFORT", "high")

PROSECUTE = """A pull request changes the code below. Witness ran the old and the new version, and so far nothing shows a
bug: either the behaviour change it found was judged intended, or no input it tried behaved differently. An independent
reviewer, reading only the diff, raised this concern:

  {lead}

Settle the concern by running code, on the old and the new version. Chase the consequence the way the project's users
and callers would meet it: through the public API, the attributes and return values they use (len(), attribute access,
iterating, the data passed downstream), with ordinary arguments.

Decide which result is right for a user meeting this input, the old one or the new one. Text the pull request itself
adds or rewrites (docstrings, comments, names, the way the new code is written) was written with the change by the same
author and can't show it is right: a broken edit always looks like it aims for its own result. Settle it with evidence
from outside the edit:
- what callers and users get: run the input through the project's callers and public API, and see whether a result
  they relied on (a suggestion, a setting, an equality, a value) is lost, overridden, or turned into a crash;
- the real environment: when the code matches, parses or builds input for another program (git, a shell, a compiler,
  a web format), your FIRST probe runs that program with REAL(...) (or calls a reference implementation), to see what it really prints or accepts today, and feeds that real output to both versions. Don't
  reason from memory about what a program prints;
- the project's text and tests that existed before this change: the OLD docstrings and comments are the contract, and a
  pull request that deletes or rewrites them doesn't cancel them; the old code's own handling (a guard, a fallback, a
  specific return value) shows its authors expected the case;
- a caught exception still counts when the caller shows it to the user (a logged warning, a printed traceback, an error
  message): a crash the program catches and prints is a regression. An input the program rejects before it reaches this
  code (an empty command refused at the entry point, say) is not realistic: check the entry point when unsure.

Answer "bug" when a probe shows the old version gives the right result on a realistic input and the new one gives a
wrong result, loses a result, ignores a user's setting or crashes, however deliberate the edit looks. Answer "intended"
when the evidence shows the new result is the right one (the old result was wrong for that input, e.g. a rule firing on
a command it shouldn't). If the concern can't be shown with a probe, it is not a bug.

Not finding an input is not evidence that none exists: never answer "intended" because your inputs behaved the same;
answer "unsure" then. When the concern is about removed handling (a try/except, a guard, a conversion of one error
into another), don't sample inputs at random: read the code that runs before the changed line (the parser, tokenizer
or validator in front of it), work out an input that passes those earlier checks and still reaches the changed line,
and probe with that input.

Probes run in a sandbox where new processes and file writes are blocked, with two exceptions you can call directly:
REAL(cmd, files={...}) runs git in a fresh temporary directory that holds `files` and returns (exit code, output); cmd
is one command (["git", "status"]) or a list of commands run in order. SCRATCH({path: text}) writes files into a fresh
temporary directory and returns its path: use it when the code needs real files to exist (a path it checks or opens).
Reply with one ```probe block that defines PROBE(), a zero-argument function returning what you want to see (catch
exceptions and return them as strings, e.g. "AttributeError: ..."); you will see its result on the old and the new
version. The developer will read it as the proof: keep it short, one scenario, and return only what a caller sees. You
have the code above: a probe that reads source or signatures, or touches a private name (inspect, getattr, _x), differs
for any edit and proves nothing. You may run up to three probes. When you are done, answer with JSON only:
{"verdict": "bug" | "intended" | "unsure", "severity": "high" | "medium" | "low", "why": "<one sentence a reviewer can check, standing on its own (never \"above\" or \"below\"), citing what the probe showed>",
  "stated": <true when the author's STATED INTENT describes this change and what you showed is a side effect of it
             elsewhere (another result or caller changes along with it); false otherwise, and always false for a
             removed check, a swallowed error, a crash or a security problem>,
  "lead": <the number of the concern this verdict is about (the one your probe tested)>,
  "shown": [<for a bug: the numbers of the recorded calls that show it, the clearest first, from CALLS ... WITNESS RECORDED. "script N" there is the whole result of your Nth probe: cite it only when no single call shows the bug>],
  "meant": [<the numbers of the recorded calls whose new result is what the change means to do>],
  "call": "<the use that shows it, as one short line of code>"}"""


LEAD_PASSES = int(os.environ.get("WITNESS_LEAD_PASSES", "2"))
# Each pass is one independent sample of the plain review. One sample of a strong model misses bugs at random that
# another sample of the same model catches; leads are only leads (the prosecutor drops any it can't prove by running
# code), so taking the union of passes raises recall without letting through a single unproven claim.
LEAD_ASKS = ["Pull request diff:\n\n",
             "Pull request diff. Review it independently: think about the inputs and states the change's author "
             "did not consider (empty, missing, escaped, combined or boundary values, other platforms, other "
             "callers):\n\n"]


def record_leads(ctx, ls):
    ctx["leads"] = [{"function": l["fn"]["name"], "path": l["fn"].get("path"), "id": l["fn"]["id"], "line": l["line"],
                     "issue": l["issue"], "severity": l.get("severity", ""), "again": l.get("again") or [], "pass": l.get("pass")} for l in ls]


def leads(ctx, ask=X.ask, model=None):
    """[{fn, line, issue}]: what a strong model reviewing the diff alone flags, over LEAD_PASSES independent passes,
    tied to the changed function each line falls in. Returns (leads, cost)."""
    from . import proofs as P
    root = ctx["root"]
    plain, left = C.pr_diff(root, ctx["base"], 120000, P.PATHSPEC)
    ctx.setdefault("left_out", []).extend(left)
    if not plain.strip():
        return [], 0
    found, cost = [], 0
    for n, head in enumerate(LEAD_ASKS[:max(1, LEAD_PASSES)]):
        r = ask(root, head + plain, system=P.PLAIN_SYSTEM, model=model or LEAD_MODEL, effort=LEAD_EFFORT)
        cost += r.get("cost") or 0
        said = []
        for b in P.bugs_in(ctx, r, "review of the diff"):
            if not b.get("file") or not b.get("issue"):
                continue  # one malformed finding costs that finding, not the stage
            ln = b["line"]
            f = next((f for f in ctx["facts"] if f["path"] == b.get("file") and
                      ctx["g"].nodes[f["id"]]["line"] <= ln <= ctx["g"].nodes[f["id"]]["end"]), None)
            said.append({"fn": f, "path": b["file"], "line": ln, "issue": C.clip(b["issue"], 700), "severity": _sev(b), "pass": n})
        found = merge(found, said)
    # outside any changed function Witness can run (module level, a workflow, config): nothing to prove
    # it with, but the finding is still the reviewer's and is posted, marked not proven
    ctx["loose_leads"] = [l for l in found if not l["fn"]]
    return [l for l in found if l["fn"]], cost


def merge(known, said):
    """What one review of a diff said, added to what the reviews before it said. One review names each bug once, so two of
    its own are never one, however near. One of each are the same bug in other words when each is the other's closest: over
    117 saved pairs of reviews (485 bugs) this joined no two bugs, where one per function and spot joined 44. The worse one leads, and
    keeps the other under "again": words can't always tell, so what it said is still told."""
    from .prcomments import alike

    def share(a, b):  # () when they can't be one: another place, or too few words in common
        off = abs(a["line"] - b["line"])
        s = alike(a["issue"], b["issue"]) if a["path"] == b["path"] and a["fn"] is b["fn"] else 0
        return (s, -off) if s >= (0.45 if off <= 2 else 0.6) else ()
    out = list(known)
    for b in said:
        k = max(range(len(known)), key=lambda k: share(known[k], b), default=None)
        if k is None or not share(known[k], b) or b is not max(said, key=lambda x: share(known[k], x)):
            out.append(b)
        else:
            lead, other = (known[k], b) if worst(b["severity"], known[k]["severity"]) == known[k]["severity"] else (b, known[k])
            out[k] = dict(lead, again=[*lead.get("again", []), *other.get("again", []), other])
    return out


def worst(*said):
    """The worst of these ratings of one bug, or ""."""
    order = ["critical", "high", "medium", "low"]
    return min((x for x in (str(s or "").lower() for s in said) if x in order), key=order.index, default="")


def _sev(j):
    """"high" | "medium" | "low" | "": how bad the model says the bug is ("critical" is high); anything else it wrote counts as unsaid."""
    w = str((j or {}).get("severity") or "").strip().lower()[:6]
    return "high" if w == "critic" else next((x for x in ("high", "medium", "low") if w.startswith(x)), "")


def _verdict(t):
    """The model's verdict object with the fields the pipeline reads in the shapes it expects, or None: a model can
    answer with a list, a nested object or a number where a word belongs, and none of that may reach a comment."""
    try:
        v = C.answer(json.loads(t[t.index("{"):t.rindex("}") + 1]))
    except ValueError:
        return None
    if not isinstance(v, dict):
        return None
    v["verdict"] = v["verdict"] if isinstance(v.get("verdict"), str) else "no answer"
    for k in ("why", "call"):
        if k in v and not isinstance(v[k], str):
            v[k] = json.dumps(v[k])[:600] if v[k] is not None else ""
    return v


def P_int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def observed(olds, news, every=False):
    """(arguments, old outcome, new outcome) for a call into the changed function that Witness itself recorded
    (explore's tracer) with the same arguments in both versions, giving the same outcome in both runs of each version
    and a different outcome between versions; None if there is none. This, not what an AI-written probe returns, is
    what "shown by running code" rests on."""
    shown = {}
    old, new = calls_of(olds, shown), calls_of(news, shown)
    got = [(shown[a], v, new[a]) for a, v in old.items() if a in new and new[a] != v]
    return got if every else (got[0] if got else None)


# what a script may not look at: the source, a signature or a private name differs between versions with nothing wrong
_PEEKS = {"inspect", "open", "hasattr", "getattr", "vars", "dir", "globals", "locals", "eval", "exec", "REAL",
          "__file__", "__doc__"}


def script_shows(probe, olds, news):
    """(old result, new result) of a whole script when they differ and that says something about the changed function;
    else None. For what no single call can show: an object with a state, one call that spoils the next. Every run must
    go through the changed function, agree with the other run of its version, and use only what a caller can."""
    import ast
    from .proofs import CANT_CALL
    got = [(o.get("probe") or ["", ""]) for o in olds + news]
    a, b = got[0], got[-1]
    if not all(o.get("__calls__") for o in olds + news) or any(x != a for x in got[:len(olds)]) or \
            any(x != b for x in got[len(olds):]) or a == b or a[0] != "returns" or b[0] == "skip" or CANT_CALL.search(str(a[1])):
        return None
    for n in ast.walk(ast.parse(probe)):
        name = n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else \
            " ".join(x.name for x in n.names) if isinstance(n, (ast.Import, ast.ImportFrom)) else ""
        if set(name.split()) & _PEEKS or isinstance(n, ast.Attribute) and name.startswith("_") and \
                name not in ("__name__", "__class__"):
            return None
    return tuple(a), tuple(b)


def calls_of(runs, shown=None):
    """{input: outcome} for the recorded calls that gave the same outcome in every one of these runs of one version.
    `shown` collects each input's printed arguments."""
    maps = [{} for _ in runs]
    for m, o in zip(maps, runs):
        for c in o.get("__calls__") or []:
            k = c.get("key", c["args"])  # the arguments' full state; their printed form can hide a difference
            if k is None or c["out"][0] == "unknown":
                continue
            if shown is not None:
                shown.setdefault(k, c["args"])
            out = tuple(c["out"])
            # the same input giving two outcomes within one run depends on something else: not evidence
            m[k] = out if m.get(k, out) == out else None
    return {a: v for a, v in maps[0].items() if v is not None and all(m.get(a) == v for m in maps[1:])}


def prosecute(ctx, diffs, ask=X.ask, model=None, python=None, max_targets=int(os.environ.get("WITNESS_PROSECUTE_MAX", "6"))):
    """Try to prove each lead on a function Witness found no bug in, by running code. A proven lead turns the
    function's finding into a bug (adding the probe as its example), or adds a new finding where there was none.
    Everything it convicts still goes through refute() after it. Returns cost."""
    import shutil
    import sys
    import tempfile
    from . import diffexec as D
    from . import explore as E
    ls, cost = leads(ctx, ask)
    record_leads(ctx, ls)
    tried = ctx.setdefault("lead_verdicts", {})  # fn id -> (verdict, why): which leads the evidence cleared
    is_bug = lambda d, shown: (d.get("judge") or {}).get("verdict") == "bug" and d["judge"].get("shown", True) == shown
    bug_fns = {d["fn"]["id"] for d in diffs if is_bug(d, True)}
    # a bug the judge read in the code and no input shows comes first, with what the leads say about that function
    targets = [(d["fn"], [d["judge"]["why"]] + [x["issue"] for x in ls if x["fn"]["id"] == d["fn"]["id"]])
               for d in diffs if is_bug(d, False)]
    seen = {f["id"] for f, _ in targets}
    for l in ls:
        fid = l["fn"]["id"]
        if fid in bug_fns or fid in seen:
            continue
        seen.add(fid)
        if not str(l["fn"].get("path", "")).endswith(".py"):
            continue  # nothing to run it with: posted as not proven, saying why, without paying for probes
        targets.append((l["fn"], [x["issue"] for x in ls if x["fn"]["id"] == fid]))
    # a behaviour change Witness ran and saw, but judged intended without any probe, is a concern too: the judge
    # reads only the code, and the code of a broken edit always looks like it means its own result
    from . import diffexec as D0
    # one that now fails where it used to answer goes first: a description can talk the judge into "intended"
    for d in sorted(diffs, key=lambda d: not (d["after"][0] == "raises" != d["before"][0])):
        fid = d["fn"]["id"]
        if fid in bug_fns or fid in seen:
            continue
        seen.add(fid)
        targets.append((d["fn"], ["Witness ran both versions: for %s the old version %s, the new one %s. Is the new "
                                  "result right for the callers and users who meet this input, or a regression?" % (
                                      d["call"], D0._say(d["before"]), D0._say(d["after"]))]))
    if not targets:
        return cost
    python = python or os.environ.get("WITNESS_PYTHON") or sys.executable
    root = ctx["root"]
    wt = tempfile.mkdtemp(prefix="witness-prosecute-base-")
    try:
        C.worktree_add(root, wt, ctx["base"])
        for f, issues in targets[:max_targets]:
            qual = ctx["g"].nodes[f["id"]].get("qual") or f["name"]
            mine = [d for d in diffs if d["fn"]["id"] == f["id"]]
            prompt = "CHANGED: %s in %s\n\nOLD CODE:\n%s\n\nNEW CODE:\n%s" % (
                qual, f["path"], _code(root, ctx["base"], f["path"], qual, _via(ctx, f)), _code(root, None, f["path"], qual, _via(ctx, f)))
            if ctx.get("intent"):  # the author's own words: the change they describe is theirs to make; its side
                prompt = ("STATED INTENT (from the author of the change):\n%s\n\n" % ctx["intent"][:3000]) + prompt  # effects are still checked

            for d in mine[:1]:
                jd = d.get("judge") or {}
                prompt += "\n\nWHAT WITNESS SAW: for %s the old version %s, the new one %s; judged %s: %s" % (
                    d["call"], D._say(d["before"]), D._say(d["after"]), jd.get("verdict", "unsure"), jd.get("why", ""))
                if d.get("code"):
                    prompt += "\n\nTHE INPUTS WITNESS TRIED:\n%s" % d["code"][:3000]
            system = PROSECUTE.replace("{lead}", "\n  ".join("%d. %s" % (k + 1, x) for k, x in enumerate(issues)))
            verdict, last, short = None, None, qual.split(".")[-1]
            # every difference Witness saw, those known before the first probe included: (call, old, new, the probe or None)
            recorded = [x[:3] + (None,) for d in mine for x in examples(d) if x[1] != x[2]]
            listed = lambda: "\n\nCALLS OF %s THAT WITNESS RECORDED GIVING A DIFFERENT RESULT (same arguments, stable " \
                "across two runs of each version; a bug verdict must cite one of these by number):\n%s" % (
                    short, "\n".join("%d. %s: old %s, new %s" % (k + 1, a[:300], " ".join(o)[:300], " ".join(n)[:300])
                                     for k, (a, o, n, _) in enumerate(recorded)) or "none")
            prompt += listed() if recorded else ""
            # a probe counts as running the changed code only if Witness traced it into that function, in both
            # versions; a probe that reads source text, or code Witness can't run (not Python), proves nothing
            runnable = f["path"].endswith(".py")
            r_old = E._range(root, ctx["base"], f["path"], qual) if runnable else (0, 0, [])
            r_new = E._range(root, None, f["path"], qual) if runnable else (0, 0, [])
            if runnable and not r_old[1]:
                tried[f["id"]] = ("new", "", "")  # no old version to compare it with: no probes paid for
                continue
            for step in range(4):
                r = ask(root, prompt, system=system, model=model or MODEL)
                cost += r.get("cost") or 0
                if r.get("error"):
                    break
                t = r.get("text") or ""
                pm = re.search(r"```probe\n(.*?)```", t, re.S)
                if pm and step < 3:
                    code = pm.group(1) + "\nCASES = [('probe', PROBE)]\n"
                    ran = [E._run(d, code, python, r, f["path"], probe=True, name=short) or {} if runnable else {}
                            for d, r in ((wt, r_old), (wt, r_old), (root, r_new), (root, r_new))]
                    po, pn = ran[0], ran[2]
                    show = lambda o: str(o.get("probe") or o.get("__error__") or "didn't run")[:3000]
                    last = (pm.group(1), show(po), show(pn))
                    for a, o, n in observed(ran[:2], ran[2:], every=True) if r_old[1] and r_new[1] else []:
                        if "%s(%s)" % (short, a) not in [y[0] for y in recorded]:
                            recorded.append(("%s(%s)" % (short, a), o, n, pm.group(1)))
                    whole = script_shows(pm.group(1), ran[:2], ran[2:]) if r_old[1] and r_new[1] else None
                    if not whole and last[1] != last[2]:
                        prompt += "\n\nThis probe's own result can't be cited: it doesn't run %s in both versions, isn't the " \
                            "same twice, or looks at the code itself (inspect, getattr, a private name, a parameter the " \
                            "old version lacks)." % short
                    if whole:
                        recorded.append(("script %d" % (step + 1),) + whole + (pm.group(1),))
                    prompt += "\n\nYOUR PROBE:\n%s\nRESULT ON THE OLD VERSION: %s\nRESULT ON THE NEW VERSION: %s" % (
                        pm.group(1)[:2000], last[1], last[2])
                    prompt += listed()
                    if step == 2:
                        prompt += "\n\nThat was your last probe: answer now with the JSON only."
                    continue
                verdict = _verdict(t)
                break
            # convicted only after a probe, and only on a recorded difference the verdict cites: the claim alone is never
            # enough, and the evidence shown is the one it rests on, not whichever call happened to differ
            shows, meant = ([recorded[n] for n in _numbers((verdict or {}).get(k), recorded)] for k in ("shown", "meant"))
            shown = bool(shows and last)
            print("witness: prosecuted %s: %s, probe %s (%s)" % (
                qual, (verdict or {}).get("verdict", "no answer"), "differs" if shown else "same or none",
                str((verdict or {}).get("why") or "")[:200]), file=sys.stderr)
            n_lead = P_int((verdict or {}).get("lead"))
            about = issues[n_lead - 1] if 0 < n_lead <= len(issues) else issues[0] if len(issues) == 1 else ""
            tried[f["id"]] = ((verdict or {}).get("verdict") or "no answer", C.clip((verdict or {}).get("why"), 600),
                              about)
            if mine and is_bug(mine[0], False) and last and (verdict or {}).get("verdict") == "intended":
                mine[0]["judge"] = {"verdict": "intended", "why": C.clip(verdict.get("why"), 600), "refuted": mine[0]["judge"]["why"]}
            if not (verdict and verdict.get("verdict") == "bug" and shown):
                continue
            rated = worst(_sev(verdict), *(l["severity"] for l in ls if l["fn"]["id"] == f["id"] and l["issue"] == about))
            judge = {"verdict": "bug", "why": C.clip(verdict.get("why"), 600), "prosecuted": about, "severity": rated, "run_said": _sev(verdict),
                     "stated": verdict.get("stated") is True}
            # what a fix must pass: each cited probe run again, the shown call back to its old outcome, the rest unchanged
            again = []
            for probe in dict.fromkeys(x[3] for x in shows + meant if x[3]):
                pcode, names = probe + "\nCASES = [('probe', PROBE)]\n", {}
                run = lambda d, r: E._run(d, pcode, python, r, f["path"], probe=True, name=short) or {}
                olds, news = [run(wt, r_old) for _ in "12"], [run(root, r_new) for _ in "12"]
                om, nm = calls_of(olds, names), calls_of(news, names)
                again.append({"code": pcode, "probe": short, "script": probe, "old": om, "new": nm, "calls": {
                    "%s(%s)" % (short, names[k]): k for k in reversed(list(om)) if k in nm and om[k] != nm[k]},
                    "names": {k: "%s(%s)" % (short, names[k]) for k in om}})
                for x in shows + meant:  # the script as a whole: its own result is what a fix has to bring back
                    if x[3] == probe and x[0].startswith("script "):
                        a, b = (list(E._run(d, pcode, python, r, f["path"], probe=True, name=short).get("probe") or [])
                                for d, r in ((wt, r_old), (root, r_new)))
                        again.append({"code": pcode, "probe": short, "script": probe, "whole": True, "old": {"probe": a},
                                      "new": {"probe": b}, "calls": {x[0]: "probe"}})
            new = [x for x in shows + meant if x[3]]
            mined = {"fn": f, "examples": [x[:3] + ("", "") for x in dict.fromkeys(new)], "runs": again, "by": "prosecute",
                     "how": "an experiment Witness ran to check a reviewer's concern (an input the AI wrote)", "tried": 1}
            if new:
                mined.update(zip(("call", "before", "after"), new[0][:3]), code=new[0][3][:3000])
            was = (mine[0].get("judge") or {}) if mine else {}
            before = [x[0] for x in examples(mine[0])] if was.get("verdict") == "intended" else was.get("meant") or []
            d = together(mine[:1], [mined] if new else [])[0]
            d["judge"] = judge
            label(d, [x[0] for x in shows], [x[0] for x in meant] + before)
            if not mine:
                diffs.append(d)
        return cost
    finally:
        C.worktree_remove(root, wt)
        shutil.rmtree(wt, ignore_errors=True)
