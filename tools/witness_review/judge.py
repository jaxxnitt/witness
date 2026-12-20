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

Otherwise judge from the code and the concrete results: which result would the function's callers and its documented
purpose expect for this input? A change that makes a correct answer wrong, loses data, corrupts state, or turns working input
into an error is a regression. A change that makes a wrong answer right, or handles a case the old code got wrong, is
intended. If you can't tell, say unsure.

Answer with JSON only: {"verdict": "bug" | "intended" | "unsure", "why": "<one sentence a reviewer can check>"}"""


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


def judge(ctx, d, ask=X.ask, model=None):
    """{'verdict', 'why', 'cost'} for a finding from diffexec or replay."""
    from . import diffexec as D
    f = d["fn"]
    qual = ctx["g"].nodes[f["id"]].get("qual") or f["name"]
    prompt = ("FUNCTION %s in %s\n\nCALL: %s (%s)\nOLD VERSION: %s\nNEW VERSION: %s\n\nOLD CODE:\n%s\n\nNEW CODE:\n%s"
              % (qual, f["path"], d["call"], d.get("how", ""), D._say(d["before"]), D._say(d["after"]),
                 _code(ctx["root"], ctx["base"], f["path"], qual, _via(ctx, f)), _code(ctx["root"], None, f["path"], qual, _via(ctx, f))))
    r = ask(ctx["root"], prompt, system=SYSTEM, model=model or MODEL)
    if r.get("error"):
        return {"verdict": "unsure", "why": "no judge: %s" % r["error"][:120], "cost": 0}
    try:
        t = r.get("text") or ""
        j = json.loads(t[t.index("{"):t.rindex("}") + 1])
    except ValueError:
        return {"verdict": "unsure", "why": "unreadable answer", "cost": r.get("cost") or 0}
    v = j.get("verdict") if j.get("verdict") in ("bug", "intended", "unsure") else "unsure"
    return {"verdict": v, "why": C.clip(j.get("why"), 600), "cost": r.get("cost") or 0}


SYSTEM_ALL = SYSTEM.replace(
    "You judge one behaviour change in a pull request.",
    "You judge the behaviour changes found in one pull request. Judge them together: one change can explain another "
    "(a fix in one method changes what a second method returns).").replace(
    'Answer with JSON only: {"verdict": "bug" | "intended" | "unsure", "why": "<one sentence a reviewer can check>"}',
    'Answer with JSON only: a list with one object per change, in order: '
    '[{"change": <n>, "verdict": "bug" | "intended" | "unsure", "why": "<one sentence a reviewer can check>"}]. '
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
                qual, _code(ctx["root"], ctx["base"], f["path"], qual, _via(ctx, f)), qual, _code(ctx["root"], None, f["path"], qual, _via(ctx, f))))
    if ctx.get("intent"):  # the author's own words: a task prompt, a PR description, an issue
        parts.insert(0, "STATED INTENT (from the author of the change):\n%s" % ctx["intent"][:4000])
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
        d["judge"] = {"verdict": verdict, "why": C.clip(v.get("why") or r.get("error"), 600)}
    return r.get("cost") or 0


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
command refused up front), so no user meets it.

Probes run in a sandbox where new processes and file writes are blocked, with two exceptions you can call directly:
REAL(cmd, files={...}) runs git in a fresh temporary directory that holds `files` and returns (exit code, output); cmd
is one command (["git", "status"]) or a list of commands run in order. SCRATCH({path: text}) writes files into a fresh
temporary directory and returns its path: use it when the code needs real files to exist (a path it checks or opens).
Reply with one ```probe block that defines PROBE(), a zero-argument function returning what you want to see (catch
exceptions and return them as strings); you will see its result on the old and the new version. You may run up to
three probes. When you are done, answer with JSON only:
{"verdict": "bug" | "intended" | "unsure", "why": "<one sentence a reviewer can check, citing what the experiments showed>"}"""


def refute(ctx, diffs, ask=X.ask, model=None, python=None):
    """Re-check every finding judged a bug with experiments that try to disprove it; updates d['judge']. Returns cost."""
    import re
    import shutil
    import sys
    import tempfile
    from . import diffexec as D
    from . import explore as E
    bugs = [d for d in diffs if (d.get("judge") or {}).get("verdict") == "bug"]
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
            ex = d.get("examples") or [(d["call"], d["before"], d["after"], "", "")]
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
            verdict = None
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
                    show = lambda o: str(o.get("probe") or o.get("__error__") or "didn't run")[:3000]
                    prompt += "\n\nYOUR PROBE:\n%s\nRESULT ON THE OLD VERSION: %s\nRESULT ON THE NEW VERSION: %s" % (
                        pm.group(1)[:2000], show(po), show(pn))
                    continue
                try:
                    verdict = json.loads(t[t.index("{"):t.rindex("}") + 1])
                except ValueError:
                    verdict = None
                break
            if verdict and verdict.get("verdict") in ("intended", "unsure"):
                d["judge"] = {"verdict": verdict["verdict"], "why": C.clip(verdict.get("why"), 600),
                              "refuted": d["judge"]["why"]}
            elif verdict and verdict.get("verdict") == "bug":
                d["judge"]["why"] = C.clip(verdict.get("why") or d["judge"]["why"], 600)
                d["judge"]["checked"] = True
        return cost
    finally:
        C.worktree_remove(root, wt)
        shutil.rmtree(wt, ignore_errors=True)


# ---- leads and the prosecutor -------------------------------------------------------------------------------------
# A strong model reviewing the diff alone sometimes sees a bug the judge waved through as "intended", or one in a
# function where no input showed a difference. Its claims are leads, never findings: the prosecutor must show each one
# by running code before it is reported. So Witness never misses what the model alone would catch and can prove, and
# never posts what it can't.
LEAD_MODEL = os.environ.get("WITNESS_LEAD_MODEL", "claude-opus-5-5")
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
version. You may run up to three probes. When you are done, answer with JSON only:
{"verdict": "bug" | "intended" | "unsure", "why": "<one sentence a reviewer can check, citing what the probe showed>",
  "lead": <the number of the concern this verdict is about (the one your probe tested)>,
  "shown": <for a bug: the number of the recorded call that shows it, from CALLS ... WITNESS RECORDED; else 0>,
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
                     "issue": l["issue"]} for l in ls]


def leads(ctx, ask=X.ask, model=None):
    """[{fn, line, issue}]: what a strong model reviewing the diff alone flags, over LEAD_PASSES independent passes,
    tied to the changed function each line falls in. Returns (leads, cost)."""
    import sys
    from . import proofs as P
    root = ctx["root"]
    plain = C.git(root, "diff", "-U30", ctx["base"], "--", *P.PATHSPEC)
    if not plain.strip():
        return [], 0
    out, cost, seen = [], 0, set()
    for head in LEAD_ASKS[:max(1, LEAD_PASSES)]:
        r = ask(root, head + plain[:120000], system=P.PLAIN_SYSTEM, model=model or LEAD_MODEL, effort=LEAD_EFFORT)
        cost += r.get("cost") or 0
        if r.get("error"):
            ctx.setdefault("notes", []).append("leads: " + str(r["error"])[:200])
            print("witness: leads failed: %s" % str(r["error"])[:200], file=sys.stderr)
            continue
        j = P._json(r.get("text"))
        for b in (j.get("bugs") if isinstance(j, dict) else j if isinstance(j, list) else []) or []:
            if not isinstance(b, dict):
                continue
            ln = P._int(b.get("line"))
            f = next((f for f in ctx["facts"] if f["path"] == b.get("file") and
                      ctx["g"].nodes[f["id"]]["line"] <= ln <= ctx["g"].nodes[f["id"]]["end"]), None)
            issue = C.clip(b.get("issue"), 700)
            # the passes word the same bug differently: one finding per function and spot (within two lines)
            if f and not any(o["fn"]["id"] == f["id"] and abs(o["line"] - ln) <= 2 for o in out):
                out.append({"fn": f, "line": ln, "issue": issue})
            elif not f and b.get("file") and ln and issue and not any(
                    x["path"] == b["file"] and abs(x["line"] - ln) <= 2 for x in ctx.get("loose_leads") or []):
                # outside any changed function Witness can run (module level, a workflow, config): nothing to prove
                # it with, but the finding is still the reviewer's and is posted, marked not proven
                seen.add((b["file"], ln))
                ctx.setdefault("loose_leads", []).append({"path": b["file"], "line": ln, "issue": issue})
    return out, cost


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
    def stable(runs):
        maps = [{} for _ in runs]
        for m, o in zip(maps, runs):
            for c in o.get("__calls__") or []:
                m.setdefault(c["args"], tuple(c["out"]))
        return {a: v for a, v in maps[0].items() if all(m.get(a) == v for m in maps[1:])}
    old, new = stable(olds), stable(news)
    got = [(a, v, new[a]) for a, v in old.items() if a in new and new[a] != v]
    return got if every else (got[0] if got else None)


def prosecute(ctx, diffs, ask=X.ask, model=None, python=None, max_targets=int(os.environ.get("WITNESS_PROSECUTE_MAX", "6"))):
    """Try to prove each lead on a function Witness found no bug in, by running code. A proven lead turns the
    function's finding into a bug (adding the probe as its example), or adds a new finding where there was none.
    Everything it convicts still goes through refute() after it. Returns cost."""
    import re
    import shutil
    import sys
    import tempfile
    from . import diffexec as D
    from . import explore as E
    ls, cost = leads(ctx, ask)
    record_leads(ctx, ls)
    tried = ctx.setdefault("lead_verdicts", {})  # fn id -> (verdict, why): which leads the evidence cleared
    bug_fns = {d["fn"]["id"] for d in diffs if (d.get("judge") or {}).get("verdict") == "bug"}
    targets, seen = [], set()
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
    for d in diffs:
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
            for d in mine[:1]:
                jd = d.get("judge") or {}
                prompt += "\n\nWHAT WITNESS SAW: for %s the old version %s, the new one %s; judged %s: %s" % (
                    d["call"], D._say(d["before"]), D._say(d["after"]), jd.get("verdict", "unsure"), jd.get("why", ""))
                if d.get("code"):
                    prompt += "\n\nTHE INPUTS WITNESS TRIED:\n%s" % d["code"][:3000]
            system = PROSECUTE.replace("{lead}", "\n  ".join("%d. %s" % (k + 1, x) for k, x in enumerate(issues)))
            verdict, last, recorded = None, None, []  # recorded: every difference Witness saw, across all probes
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
                    short = qual.split(".")[-1]
                    runs = [E._run(d, code, python, r, f["path"], probe=True, name=short) or {} if runnable else {}
                            for d, r in ((wt, r_old), (wt, r_old), (root, r_new), (root, r_new))]
                    po, pn = runs[0], runs[2]
                    show = lambda o: str(o.get("probe") or o.get("__error__") or "didn't run")[:3000]
                    last = (pm.group(1), show(po), show(pn))
                    for x in observed(runs[:2], runs[2:], every=True) if r_old[1] and r_new[1] else []:
                        if x not in [y[:3] for y in recorded]:
                            recorded.append(x + (pm.group(1),))
                    prompt += "\n\nYOUR PROBE:\n%s\nRESULT ON THE OLD VERSION: %s\nRESULT ON THE NEW VERSION: %s" % (
                        pm.group(1)[:2000], last[1], last[2])
                    prompt += "\n\nCALLS OF %s THAT WITNESS RECORDED GIVING A DIFFERENT RESULT (same arguments, stable " \
                              "across two runs of each version; a bug verdict must cite one of these by number):\n%s" % (
                                  short, "\n".join("%d. %s(%s): old %s, new %s" % (
                                      k + 1, short, a[:300], " ".join(o)[:300], " ".join(n)[:300])
                                      for k, (a, o, n, _) in enumerate(recorded)) or "none")
                    if step == 2:
                        prompt += "\n\nThat was your last probe: answer now with the JSON only."
                    continue
                try:
                    verdict = json.loads(t[t.index("{"):t.rindex("}") + 1])
                except ValueError:
                    verdict = None
                break
            # a conviction needs an execution that behaves differently, its own probe or the run Witness already
            # showed for this function: the claim alone is never enough
            # convicted only on a recorded difference the verdict cites: the evidence shown is the one the claim
            # rests on, not whichever call happened to differ (an intended change touched on the way)
            cite = P_int((verdict or {}).get("shown"))
            seen_pair = recorded[cite - 1][:3] if 0 < cite <= len(recorded) else None
            shown = seen_pair is not None
            print("witness: prosecuted %s: %s, probe %s (%s)" % (
                qual, (verdict or {}).get("verdict", "no answer"), "differs" if shown else "same or none",
                str((verdict or {}).get("why") or "")[:200]), file=sys.stderr)
            n_lead = P_int((verdict or {}).get("lead"))
            about = issues[n_lead - 1] if 0 < n_lead <= len(issues) else issues[0] if len(issues) == 1 else ""
            tried[f["id"]] = ((verdict or {}).get("verdict") or "no answer", C.clip((verdict or {}).get("why"), 600),
                              about)
            if not (verdict and verdict.get("verdict") == "bug" and shown):
                continue
            call = "%s(%s)" % (qual.split(".")[-1], seen_pair[0]) if shown else ""
            judge = {"verdict": "bug", "why": C.clip(verdict.get("why"), 600), "prosecuted": about}
            ex = (call, tuple(seen_pair[1]), tuple(seen_pair[2]), "", "") if shown else None
            if mine:
                d = mine[0]
                d["judge"] = judge
                if ex:
                    d["examples"] = [ex] + list(d.get("examples") or [(d["call"], d["before"], d["after"], "", "")])[:2]
                    d["call"], d["before"], d["after"] = ex[0], ex[1], ex[2]
                    d["how"] = "an experiment Witness ran to check a reviewer's concern (an input the AI wrote)"
                    d["variant"] = False
            else:
                diffs.append({"fn": f, "call": call, "before": ex[1], "after": ex[2], "examples": [ex],
                              "how": "an experiment Witness ran to check a reviewer's concern (an input the AI wrote)",
                              "tried": 1, "by": "prosecute", "code": recorded[cite - 1][3][:3000], "judge": judge})
        return cost
    finally:
        C.worktree_remove(root, wt)
        shutil.rmtree(wt, ignore_errors=True)
