"""Explore: when no recorded input shows a difference, have a model write inputs, and let the old code be the oracle.

The model writes calls that exercise the changed code through the project's own API: inputs only, nothing about what
the answer should be. Witness runs them on the old version (twice: anything not deterministic is dropped) and the new
version, in the same sandbox as replay. A difference is a fact; the judge then decides whether it is a bug. A bad input
costs time, never a false claim.
"""
import os
import re
import shutil
import sys
import tempfile

from . import codemap as C
from . import explain as X
from . import replay as R

MODEL = os.environ.get("WITNESS_EXPLORE_MODEL", "claude-sonnet-5-6")
HARD_MODEL = os.environ.get("WITNESS_EXPLORE_HARD_MODEL", "claude-opus-5-6")  # takes over when MODEL's inputs miss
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
# What the changed function did on these inputs: per line, how often it ran and the kinds of values its variables held.
_path, _lo, _hi = sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
_probe = len(sys.argv) > 6 and sys.argv[6] == "probe"  # an experiment: show its result in full
_fname = sys.argv[7] if len(sys.argv) > 7 else ""  # record calls of this function only (not code nested in it)
_hits, _vals, _budget, _calls = {}, {}, [30000], []


def _clean(s, n=500):
    return here(s)[:n]


def _raised(frame):
    """True when this frame is being left by an exception, not a return: read from the instruction it stops at
    (a `finally` that runs on the way out must not make a raise look like `return None`)."""
    try:
        import dis
        op = dis.opname[frame.f_code.co_code[frame.f_lasti]]
    except Exception:
        return None
    return not op.startswith(("RETURN", "YIELD"))


def _shown(v):
    try:
        return _clean(repr(v))
    except BaseException as e:
        return "<%s: repr failed: %s>" % (type(v).__name__, type(e).__name__)


_known = {}


def _defaults(co):
    """{parameter: its default} of the function this code belongs to."""
    if co not in _known:
        import gc
        import types
        fn = next((x for x in gc.get_referrers(co) if isinstance(x, types.FunctionType)), None)
        d = (fn and fn.__defaults__) or ()
        _known[co] = dict(zip(co.co_varnames[co.co_argcount - len(d):co.co_argcount], d), **((fn and fn.__kwdefaults__) or {}))
    return _known[co]


def _tracer(frame, event, arg):
    co = frame.f_code
    if not co.co_filename.replace("\\", "/").endswith(_path) or not (_lo <= co.co_firstlineno <= _hi):
        return None
    # what the changed function itself was called with and gave back: Witness's own record of a run, which an
    # AI-written probe can't dress up (its return value can hold anything: source text, a clock, an address)
    rec = None
    # a comprehension or generator expression inside the function is not a call of it (its hidden argument is the
    # iterator it loops over)
    if len(_calls) < 200 and (not _fname or co.co_name == _fname) and not co.co_name.startswith("<"):
        n = co.co_argcount + co.co_kwonlyargcount
        names = list(co.co_varnames[:n])
        if co.co_flags & 0x04:  # *args
            names.append(co.co_varnames[n])
            n += 1
        if co.co_flags & 0x08:  # **kwargs
            names.append(co.co_varnames[n])
        # an argument left at its default was not passed: a parameter the change adds doesn't make a call another call
        names = [k for k in names if k not in _defaults(co) or frame.f_locals.get(k) is not _defaults(co)[k]]
        rec = {"args": ", ".join("%s=%s" % (k, _shown(frame.f_locals.get(k))) for k in names)}
        try:  # what tells two calls apart is the arguments' full state, not how they print: two objects that both
            # an iterator argument is described, never read: reading it here would leave the function nothing to read
            rec["key"] = repr([(k, ("iterator %s" % type(v).__name__) if hasattr(v, "__next__") else canon(v))
                               for k, v in ((k, frame.f_locals.get(k)) for k in names)])  # show as <Invoice object> are different
        except BaseException:
            rec["key"] = None  # can't tell this call's input from another's: never used as evidence
        _calls.append(rec)

    def line(frame, event, arg):
        if rec is not None:
            if event == "exception":
                rec["exc"] = "%s: %s" % (arg[0].__name__, _clean(str(arg[1]), 200))
            elif event == "return":
                gone = _raised(frame) if arg is None else False
                if gone is None:  # can't tell how it left: say nothing rather than something false
                    rec["out"] = ["unknown", ""]
                elif gone and "exc" in rec:
                    rec["out"] = ["raises", rec.pop("exc")]
                elif frame.f_code.co_flags & 0x220:  # a generator: what it yields isn't what the call returned
                    rec["out"] = ["unknown", ""]
                else:
                    rec["out"] = ["returns", _shown(arg)]
        if event == "line" and _budget[0] > 0:
            _budget[0] -= 1
            n = frame.f_lineno
            _hits[n] = _hits.get(n, 0) + 1
            seen = _vals.setdefault(n, {})
            for k, v in list(frame.f_locals.items())[:12]:
                if k == "self":
                    continue
                try:
                    r = "%s %s" % (type(v).__name__, repr(v)[:40])
                except BaseException:
                    r = type(v).__name__
                bucket = seen.setdefault(k, [])
                if r not in bucket and len(bucket) < 4:
                    bucket.append(r)
        return line
    return line


src = _open(sys.argv[1]).read()
env = {"__name__": "witness_explore"}
out = {}
try:
    exec(compile(src, "witness_explore.py", "exec"), env)
    cases = list(env.get("CASES") or [])[:20]
except BaseException as e:
    cases = []
    out["__error__"] = ("raises", "%s: %s" % (type(e).__name__, str(e)[:200]))
def _save():
    out["__trace__"] = {"hits": _hits, "vals": _vals}
    out["__calls__"] = [c for c in _calls if "out" in c]
    with _open(sys.argv[2], "w") as fh:
        json.dump(out, fh)


for name, fn in cases:
    out[str(name)] = ("skip", "it crashed Python itself")  # saved first: such a case takes the process with it
    _save()
    signal.alarm(3)
    try:
        sys.settrace(_tracer)
        try:
            v = fn()
        finally:
            sys.settrace(None)
        r = ("returns", _clean(repr(v), 3000) if _probe else canon(v))
    except TimeoutError:
        r = ("skip", "timeout")
    except BaseException as e:
        r = ("raises", "%s: %s" % (type(e).__name__, re.sub(r" at 0x[0-9a-fA-F]+", "", str(e))[:200]))
    finally:
        signal.alarm(0)
    out[str(name)] = r
_save()
'''


def _example(root, module):
    """A test file that imports the module, as a guide to its API."""
    mod = module.rsplit(".", 1)[-1]
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if not d.startswith(".")]
        for name in sorted(fn):
            rel = os.path.relpath(os.path.join(dp, name), root)
            if name.endswith(".py") and R.TEST.search(rel):
                text = C.read_text(os.path.join(dp, name)) or ""
                if re.search(r"^\s*(from|import)\s+[\w.]*\b%s\b" % re.escape(mod), text, re.M):
                    return rel, "\n".join(text.splitlines()[:70])
    return None, ""


def _routes(ctx, fid, depth=5, most=2):
    """How the project's public API reaches a function, from the call graph: [[(caller node, call-site lines)...]]."""
    g, root = ctx["g"], ctx["root"]
    rev = ctx.setdefault("_callers", {})
    if not rev:
        for (a, b) in g.edges:
            if g.nodes[a].get("kind") == "fn" and g.nodes[b].get("kind") == "fn":
                rev.setdefault(b, []).append(a)
    public = lambda n: not n["name"].startswith("_") and not R.TEST.search(n.get("path", ""))
    out, queue, seen = [], [[fid]], {fid}
    while queue and len(out) < most:
        path = queue.pop(0)
        callers = [c for c in rev.get(path[-1], []) if c not in seen and not R.TEST.search(g.nodes[c].get("path", ""))]
        if (len(path) > 1 and public(g.nodes[path[-1]])) or (not callers and len(path) > 1) or len(path) > depth:
            out.append(path)
            continue
        for c in callers[:4]:
            seen.add(c)
            queue.append(path + [c])
    text = []
    for path in out:
        hops = []
        for callee, caller in zip(path, path[1:]):
            n = g.nodes[caller]
            lines = C._lines(root, n["path"])
            at = [lines[k - 1].strip() for k in sorted(g.sites.get((caller, callee), []))[:2] if 0 < k <= len(lines)]
            hops.append("%s (%s) calls %s:  %s" % (n.get("qual") or n["name"], n["path"],
                                                   g.nodes[callee].get("qual") or g.nodes[callee]["name"],
                                                   " | ".join(at)[:200]))
        text.append("\n".join("  " + h for h in reversed(hops)))
    return "\n\n".join(text)


def _changed_lines(root, base, path, n):
    """The diff of this one function, old lines with -, new with +."""
    diff = C.file_diff(root, base, path, 2)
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


def _range(root, rev, path, qual):
    text = C._show(root, "%s:%s" % (rev, path)) if rev else "\n".join(C._lines(root, path))
    f = next((x for x in C.scan_file(path, text or "")["funcs"] if x["qual"] == qual), None)
    return (f["start"], f["end"], (text or "").splitlines()) if f else (0, 0, [])


def _trace_report(label, out, rng, changed):
    """What the code did on the inputs, for the lines that changed, so the next inputs can reach what these missed."""
    lo, hi, lines = rng
    t = (out or {}).get("__trace__") or {}
    hits, vals = {int(k): v for k, v in t.get("hits", {}).items()}, {int(k): v for k, v in t.get("vals", {}).items()}
    rows = []
    for n in range(lo, hi + 1):
        src = lines[n - 1].rstrip() if 0 < n <= len(lines) else ""
        if not src.strip() or src.strip().startswith("#") or src.strip() not in changed:
            continue
        v = "; ".join("%s: %s" % (k, " | ".join(x)) for k, x in sorted(vals.get(n, {}).items()))[:300]
        rows.append("  %4s runs  %s%s" % (hits.get(n, 0), src.strip()[:90], ("   [" + v + "]") if v else ""))
    return "%s VERSION, the changed lines (how often each ran on your inputs, and the values seen there):\n%s" % (
        label, "\n".join(rows[:40]) or "  (none of the changed lines ran)")


PROBE = """

Your inputs have not reached the change yet. Before writing more CASES, run experiments, as a developer would at a REPL: call the parser, an inner function or a
constructor directly, inspect intermediate values, try candidate inputs. Reply with one ```probe block that defines
PROBE(), a zero-argument function returning what you want to see (a dict or list of results is best; catch
exceptions and return them as strings). You will see PROBE()'s result on the old and the new version. When you know
inputs that make the old and new versions behave differently, reply with the ```python CASES block instead."""


def _is_case(k, v):
    return not str(k).startswith("__") and isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[0], str)


def _run(cwd, code, python, rng=None, path="", probe=False, name=""):
    """Run AI-written cases against the code in cwd: in the OS sandbox (no network, writes only to its own folder,
    the environment filtered of tokens and keys), like every other run of a pull request's code."""
    from . import sandbox as SB
    lo, hi = (rng or (0, 0, []))[:2]
    cwd = R.twin(cwd)
    with SB.Box({"cases.py": code, "harness.py": HARNESS}) as b:
        b.run([python, os.path.join(b.inp, "harness.py"), os.path.join(b.inp, "cases.py"), os.path.join(b.out, "out.json"),
               path, str(lo), str(hi)] + (["probe" if probe else "cases", name] if name or probe else []), cwd, 120,
              extra={"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"})
        got = R._json(b.took("out.json"))
        return got if isinstance(got, dict) else None


PLAIN = {"str": str, "int": int, "float": (int, float), "bool": bool, "list": list, "dict": dict, "bytes": bytes,
         "tuple": tuple, "set": set}


def breaks_hints(root, f, args):
    """Whether a call's literal arguments contradict the changed function's plain type hints: None or another type
    for a parameter annotated `str`, `int`, `list`, ... (not Optional, a union, Any or a class). Python doesn't enforce
    hints, but a caller that respects them never passes such a value."""
    import ast
    try:
        tree = ast.parse(open(os.path.join(root, f["path"]), errors="replace").read())
        fn = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and n.lineno <= f["line"] <= (n.end_lineno or n.lineno) and n.name == f["name"].split(".")[-1])
        call = ast.parse("f(%s)" % args, mode="eval").body
    except (StopIteration, SyntaxError, OSError, ValueError):
        return False
    params = [a for a in fn.args.posonlyargs + fn.args.args if a.arg not in ("self", "cls")]
    given = list(zip(params, call.args)) + [(p, k.value) for k in call.keywords
                                            for p in params + fn.args.kwonlyargs if p.arg == k.arg]
    pos = fn.args.posonlyargs + fn.args.args
    defaults = dict(zip([a.arg for a in pos[len(pos) - len(fn.args.defaults):]], fn.args.defaults))
    defaults.update({a.arg: d for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if d is not None})
    for p, v in given:
        kind = PLAIN.get(p.annotation.id) if isinstance(p.annotation, ast.Name) else None
        if not kind:
            continue
        try:
            value = ast.literal_eval(v)
        except ValueError:
            continue
        none_ok = isinstance(defaults.get(p.arg), ast.Constant) and defaults[p.arg].value is None  # `tags: list = None`
        if value is None and none_ok:
            continue
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            return True
    return False


BUDGET = float(os.environ.get("WITNESS_EXPLORE_BUDGET") or "0.35")  # dollars per pull request


def check(ctx, skip=(), ask=X.ask, python=None, model=None):
    """([{fn, call, before, after, how, tried}], notes, cost) for changed Python functions not in skip."""
    from . import judge as J
    python = python or os.environ.get("WITNESS_PYTHON") or sys.executable
    root, base, g = ctx["root"], ctx["base"], ctx["g"]
    # a deleted method changes how its class behaves (bool(obj) without __bool__, an inherited method taking over)
    fs = [f for f in ctx["facts"] if (f["status"] == "M" or (f["status"] == "D" and "." in (
          g.nodes[f["id"]].get("qual") or ""))) and f["path"].endswith(".py") and not R.TEST.search(f["path"])
          and f["id"] not in skip]
    # those the review doubts most come first: the budget may end before the last one
    worst = {k: min("hml~".find(str(x.get("severity") or "~")[0]) for x in ctx.get("leads") or [] if x.get("id") == k)
             for k in {x.get("id") for x in ctx.get("leads") or []}}
    fs.sort(key=lambda f: worst.get(f["id"], 4))
    found, notes, cost, dear = [], [], 0, 0  # dear: the most one question cost, so the next one stays within the limit
    if not fs:
        return found, notes, cost
    wt = tempfile.mkdtemp(prefix="witness-explore-base-")
    try:
        C.worktree_add(root, wt, base)
        for n_f, f in enumerate(fs):
            # looking for a difference nobody has seen costs the most on a clean change, where there is none
            if n_f == MAX_FUNCS or cost + dear > BUDGET:
                ctx["unexplored"] = [(x["path"], x["name"]) for x in fs[n_f:]]
                notes.append("explore: stopped after $%.2f and %d functions; %d not explored" % (
                    cost, n_f, len(fs) - n_f))
                break
            qual = g.nodes[f["id"]].get("qual") or f["name"]
            module = C.module_name(root, f["path"])
            ex_path, ex = _example(root, module)
            prompt = ("CHANGED FUNCTION %s in %s (module %s)\n\nOLD CODE:\n%s\n\nNEW CODE:\n%s\n\nEXAMPLE TEST (%s):\n%s"
                      % (qual, f["path"], module, J._code(root, base, f["path"], qual), J._code(root, None, f["path"], qual),
                         ex_path or "none found", ex))
            if f["status"] == "D":
                changed = g.nodes[f["id"]].get("diff") or ""
                changed = "\n".join(map(str, changed)) if isinstance(changed, list) else str(changed)
                prompt += ("\n\nTHIS METHOD WAS DELETED: the class no longer defines it, so Python now uses what the "
                           "class inherits, or the default behaviour. Exercise the class through the operations that "
                           "used this method: for a special method, the built-in operations that call it (bool(obj) and "
                           "`if obj:` for __bool__, len() for __len__, ==, iteration, str() ...), with the kinds of "
                           "objects the class is built from.")
            else:
                node = g.nodes[f["id"]]
                changed = ("\n".join(map(str, node.get("diff") or [])) if node.get("via")
                           else _changed_lines(root, base, f["path"], node))
            prompt += "\n\nTHE LINES THAT CHANGED:\n%s" % changed
            routes = _routes(ctx, f["id"])
            if routes:  # from the call graph: drive the change the way real users reach it
                prompt += "\n\nHOW THE PROJECT'S PUBLIC API REACHES IT (outermost caller first):\n%s" % routes
            changed_src = {ln[1:].strip() for ln in changed.splitlines() if ln[:1] in "+-" and ln[1:].strip()}
            r_old, r_new = _range(root, base, f["path"], qual), _range(root, None, f["path"], qual)
            code, a, b, h, diffs = None, None, None, None, []
            tries, steps, probed, ran = 0, 0, True, 0
            while tries < 3 and steps < 9 and cost + dear <= BUDGET:  # each try told what the last inputs reached; probes in between
                steps += 1
                must = "\n\nReply now with a ```probe block, not CASES." if not probed else ""
                r = ask(root, prompt, system=SYSTEM + (PROBE + must if tries else ""),
                        model=model or (HARD_MODEL if tries else MODEL))
                cost, dear = cost + (r.get("cost") or 0), max(dear, r.get("cost") or 0)
                if r.get("error"):
                    notes.append("explore: %s: %s" % (qual, r["error"][:120]))
                    ctx.setdefault("unanswered", []).append("inputs for `%s`" % qual)
                    break
                t = r.get("text") or ""
                pm = re.search(r"```probe\n(.*?)```", t, re.S)
                if pm and tries:
                    pcode = pm.group(1) + "\nCASES = [('probe', PROBE)]\n"
                    po = _run(wt, pcode, python, r_old, f["path"], probe=True) or {}
                    pn = _run(root, pcode, python, r_new, f["path"], probe=True) or {}
                    show = lambda o: str(o.get("probe") or o.get("__error__") or "didn't run")[:3000]
                    prompt += "\n\nYOUR PROBE:\n%s\nRESULT ON THE OLD VERSION: %s\nRESULT ON THE NEW VERSION: %s" % (
                        pm.group(1)[:2000], show(po), show(pn))
                    notes.append("explore: %s: probe" % qual)
                    probed = True
                    continue
                tries += 1
                probed = False  # after a try that finds nothing, experiment before the next one
                m = re.search(r"```(?:python)?\n(.*?)```", t, re.S)
                code = m.group(1) if m else t
                fname = qual.split(".")[-1]  # record calls of the changed function only
                a = _run(wt, code, python, r_old, f["path"], name=fname)
                b = _run(wt, code, python, r_old, f["path"], name=fname)
                h = _run(root, code, python, r_new, f["path"], name=fname)
                h2 = _run(root, code, python, r_new, f["path"], name=fname)
                if b:
                    b.pop("__trace__", None)
                if not (a and b and h) or ("__error__" in a and "__error__" in h):
                    why = (a or h or {}).get("__error__", ("", "didn't run"))[1][:300]
                    prompt += "\n\nYOUR LAST CODE FAILED: %s\nFix it." % why
                    continue
                if "__error__" in h and "__error__" not in a:  # the inputs load on the old code only: say so, don't
                    why = str(h["__error__"][1])[:300]         # report it to the model as "nothing differed"
                    notes.append("explore: %s: the inputs ran on the old version but failed to load on the new one "
                                 "(%s)" % (qual, why))
                    prompt += ("\n\nYOUR LAST CODE RAN ON THE OLD VERSION BUT FAILED BEFORE ANY CASE ON THE NEW ONE: %s\n"
                               "If that is your code's fault (an import or name that moved), fix it." % why)
                    continue
                ta, th = a.pop("__trace__", None), h.pop("__trace__", None)
                # the evidence is Witness's own record of the changed function's calls (the same rule as prosecute):
                # the same arguments in both versions, the same outcome in both runs of each, different between them.
                # What the AI's case returned is not evidence: its setup can crash or differ on its own.
                names = {}
                om, nm = J.calls_of([a, b], names), J.calls_of([h, h2 or {}], names)
                diffs = [k for k in om if k in nm and om[k] != nm[k]]
                ran += len([k for k in om if k in nm])
                n_in = len([k for k, v in h.items() if _is_case(k, v)])
                notes.append("explore: %s: %d inputs, %d differ" % (qual, n_in, len(diffs)))
                if diffs:
                    break
                prompt += ("\n\nNONE OF YOUR LAST INPUTS BEHAVED DIFFERENTLY ON THE OLD AND NEW CODE. Your code:\n%s\n\n"
                           "%s\n\n%s\n\nWork out which condition makes the old and new lines behave differently (a value "
                           "or type the variables above never took, a loop that ran too few times, a branch that never "
                           "ran) and write new inputs that create it. Keep the inputs that ran without errors only if "
                           "they help." % (code[:3000], _trace_report("OLD", {"__trace__": ta}, r_old, changed_src),
                                           _trace_report("NEW", {"__trace__": th}, r_new, changed_src)))
            if not diffs:
                if ran:  # compared, and the same: the review must not list it as not run
                    ctx.setdefault("ledger", []).append({"path": f["path"], "name": qual, "outcome": "same", "reason": "",
                                                         "by": "inputs an AI wrote"})
                continue
            if diffs:  # an input its own type hints rule out (None for `s: str`) shows nothing a caller can see
                fit = [k for k in diffs if not breaks_hints(root, f, names[k])]
                if not fit:
                    notes.append("explore: %s: only inputs its type hints rule out behave differently" % qual)
                    continue
                diffs = fit
                diffs.sort(key=lambda k: om[k][0] == "raises")  # inputs the old code handled come first
                k = diffs[0]
                found.append({"fn": f, "call": "%s(%s)" % (fname, names[k]), "before": list(om[k]), "after": list(nm[k]),
                              "how": "one an AI wrote to exercise the change (no expected answer; the old "
                                     "version is the reference)", "tried": len(h), "by": "explore",
                              "code": code[:4000], "differing": len(diffs),
                              "recheck": {"code": code, "probe": fname, "old": om, "new": nm, "key": k,
                                          "names": {x: "%s(%s)" % (fname, names[x]) for x in om},
                                          "calls": {"%s(%s)" % (fname, names[x]): x for x in reversed(diffs)}},
                              "examples": [("%s(%s)" % (fname, names[x]), list(om[x]), list(nm[x]), "", "")
                                           for x in diffs[:J.EXAMPLES]]})
        return found, notes, cost
    finally:
        C.worktree_remove(root, wt)
        shutil.rmtree(wt, ignore_errors=True)
