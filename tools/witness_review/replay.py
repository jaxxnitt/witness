"""Record and replay: find behaviour changes by running the project's own tests. No AI.

1. Record. In a checkout of the base branch, run the tests that touch the changed code with a tracer on, and save
   the arguments of every call into a changed function: real inputs, from real code paths.
2. Replay. Call the old version (twice, to drop anything that isn't deterministic) and the new version with each
   recorded input, in a sandbox with the network, file writes, deletes and new processes blocked.
3. Report every input where the new version returns something else, raises something else, or leaves its inputs
   (such as `self`) in a different state. Each report is a concrete, reachable call with the real old and new
   outcome: a fact, not a guess.

Python only, for now. Tests can be taken from another revision (WITNESS_REPLAY_TESTS_FROM), which the evaluation
uses so a fix's own new test never supplies the input.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import codemap as C

MAX_CALLS = 40          # recorded calls kept per function
MAX_TEST_FILES = 20
RECORD_TIMEOUT = 300
REPLAY_TIMEOUT = 120
TEST = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$")

RECORDER = r'''
import copy, hashlib, json, os, pickle, socket, sys, threading
root = os.getcwd()
sys.path[:0] = [root, os.path.join(root, "src")]
def _no(*a, **k):
    raise OSError("witness: network blocked while recording")
socket.socket.connect = _no; socket.socket.connect_ex = _no; socket.create_connection = _no
targets = json.load(open(sys.argv[1]))
out_path = sys.argv[2]
by_file = {}
for i, t in enumerate(targets):
    by_file.setdefault(os.path.realpath(t["file"]), []).append((i, t))
calls = {i: [] for i in range(len(targets))}
seen = set()
busy = [False]
def _prof(frame, event, arg):
    if event != "call" or busy[0]:
        return
    code = frame.f_code
    ts = by_file.get(code.co_filename) or by_file.get(os.path.realpath(code.co_filename))
    if not ts:
        return
    for i, t in ts:
        if code.co_name != t["short"] or not (t["start"] - 5 <= code.co_firstlineno <= t["end"]):
            continue
        if len(calls[i]) >= %(max)d:
            return
        busy[0] = True
        try:
            n = code.co_argcount + code.co_kwonlyargcount
            names = list(code.co_varnames[:n])
            star = kw = None
            if code.co_flags & 4:
                star = code.co_varnames[n]; n += 1
            if code.co_flags & 8:
                kw = code.co_varnames[n]
            loc = frame.f_locals
            params = {k: loc[k] for k in names + [x for x in (star, kw) if x] if k in loc}
            blob = pickle.dumps(params, protocol=4)
            h = hashlib.sha1(blob).hexdigest()
            if (i, h) in seen:
                return
            seen.add((i, h))
            shown = ", ".join("%s=%s" % (k, _short(v)) for k, v in params.items() if k not in ("self", "cls"))
            calls[i].append({"names": names, "star": star, "kw": kw, "blob": blob.hex(),
                             "shown": shown, "test": os.environ.get("PYTEST_CURRENT_TEST", "").split(" ")[0]})
        except Exception:
            pass
        finally:
            busy[0] = False
        return
def _short(v):
    import re
    s = re.sub(r" at 0x[0-9a-fA-F]+", "", repr(v))
    return s if len(s) <= 80 else s[:80] + "…"
sys.setprofile(_prof); threading.setprofile(_prof)
import pytest
try:
    pytest.main(["-q", "-p", "no:cacheprovider", "-x", "--no-header", "-o", "addopts="] + sys.argv[3:])
finally:
    sys.setprofile(None)
    json.dump({str(k): v for k, v in calls.items()}, open(out_path, "w"))
'''.replace("%(max)d", str(MAX_CALLS))

REPLAYER = r'''
import builtins, importlib, io, itertools, json, os, pickle, re, signal, socket, subprocess, sys, types
root = os.getcwd()
sys.path[:0] = [root, os.path.join(root, "src")]
def _no(*a, **k):
    raise RuntimeError("witness: side effect blocked")
socket.socket.connect = _no; socket.socket.connect_ex = _no; socket.socket.bind = _no
socket.create_connection = _no
subprocess.Popen = _no; os.system = _no
for _f in ("remove", "unlink", "rmdir", "rename", "replace", "makedirs", "mkdir"):
    setattr(os, _f, _no)
_open = builtins.open
def _ro(f, mode="r", *a, **k):
    if any(c in mode for c in "wax+"):
        _no()
    return _open(f, mode, *a, **k)
builtins.open = _ro
def _alarm(*a):
    raise TimeoutError("witness: call took too long")
signal.signal(signal.SIGALRM, _alarm)
def canon(x, depth=0):
    """A stable text form of a value: equal values give equal text, across processes and versions."""
    if depth > 4:
        return "…"
    if x is None or isinstance(x, (bool, int, float, complex, str, bytes)):
        return re.sub(r" at 0x[0-9a-fA-F]+", "", repr(x))[:400]
    if isinstance(x, (list, tuple)):
        return "%s[%s]" % (type(x).__name__, ", ".join(canon(v, depth + 1) for v in x[:50]))
    if isinstance(x, (set, frozenset)):
        return "%s{%s}" % (type(x).__name__, ", ".join(sorted(canon(v, depth + 1) for v in list(x)[:50])))
    if isinstance(x, dict):
        return "{%s}" % ", ".join("%s: %s" % (canon(k, depth + 1), canon(v, depth + 1)) for k, v in list(x.items())[:50])
    if isinstance(x, (io.StringIO, io.BytesIO)):
        return "%s(%s @%d)" % (type(x).__name__, canon(x.getvalue(), depth + 1), x.tell())
    if isinstance(x, types.GeneratorType) or (hasattr(x, "__next__") and hasattr(x, "__iter__")):
        try:
            return "iter[%s]" % ", ".join(canon(v, depth + 1) for v in itertools.islice(x, 50))
        except BaseException as e:
            return "iter-raises %s" % type(e).__name__
    if isinstance(x, type) or callable(x):
        return getattr(x, "__qualname__", type(x).__name__)
    d = getattr(x, "__dict__", None)
    if isinstance(d, dict):
        return "%s(%s)" % (type(x).__name__, ", ".join("%s=%s" % (k, canon(v, depth + 1)) for k, v in sorted(d.items())
                                                       if not k.startswith("__")))
    slots = getattr(type(x), "__slots__", None)
    if slots:
        return "%s(%s)" % (type(x).__name__, ", ".join("%s=%s" % (s, canon(getattr(x, s, None), depth + 1)) for s in slots))
    return re.sub(r" at 0x[0-9a-fA-F]+", "", repr(x))[:400]
def _by_code(mod, name, line):
    """The function object defined at that place in the module's file, however it is wrapped or stored."""
    import gc
    path = os.path.realpath(getattr(mod, "__file__", "") or "")
    best = None
    for o in gc.get_objects():
        if isinstance(o, types.FunctionType):
            c = o.__code__
            if c.co_name == name and os.path.realpath(c.co_filename) == path:
                d = abs(c.co_firstlineno - line)
                if d <= 5 and (best is None or d < best[0]):
                    best = (d, o)
    return best[1] if best else None
spec = json.load(open(sys.argv[1]))
out = []
for t in spec:
    try:
        mod = importlib.import_module(t["module"])
        fn = _by_code(mod, t["qual"].split(".")[-1], t["line"])
        if fn is None:
            raise LookupError("no function %s near line %d" % (t["qual"], t["line"]))
    except BaseException as e:
        out.append({"import": "%s: %s" % (type(e).__name__, str(e)[:200])})
        continue
    res = []
    for c in t["calls"]:
        try:
            params = pickle.loads(bytes.fromhex(c["blob"]))
            args = [params[n] for n in c["names"] if n in params]
            if c["star"]:
                args += list(params.get(c["star"], ()))
            kw = dict(params.get(c["kw"], {})) if c["kw"] else {}
        except BaseException as e:
            res.append({"skip": "load: %s" % type(e).__name__})
            continue
        signal.alarm(3)
        try:
            r = ("returns", canon(fn(*args, **kw)))
        except TimeoutError:
            r = ("skip", "timeout")
        except BaseException as e:
            r = ("raises", "%s: %s" % (type(e).__name__, re.sub(r" at 0x[0-9a-fA-F]+", "", str(e))[:200]))
        finally:
            signal.alarm(0)
        try:
            state = canon(args[0]) if c["names"][:1] in (["self"],) and args else ""
        except BaseException:
            state = ""
        res.append({"r": r, "state": state})
    out.append({"res": res})
json.dump(out, _open(sys.argv[2], "w"))
'''


def _module(path):
    p = path[4:] if path.startswith("src/") else path
    p = p[:-3] if p.endswith(".py") else p
    return p[:-9] if p.endswith("/__init__") else p.replace("/", ".")


def _targets(ctx, wt):
    """Changed Python functions, located in the base checkout."""
    g, base = ctx["g"], ctx["base"]
    out = []
    for f in ctx["facts"]:
        if f["status"] != "M" or not f["path"].endswith(".py") or TEST.search(f["path"]):
            continue
        n = g.nodes[f["id"]]
        before = C._show(ctx["root"], "%s:%s" % (base, f["path"])) or ""
        old = next((x for x in C.scan_file(f["path"], before)["funcs"] if x["qual"] == n.get("qual")), None)
        if not old:
            continue
        out.append({"fact": f, "file": os.path.join(wt, f["path"]), "short": n["name"].rsplit(".", 1)[-1],
                    "start": old["start"], "end": old["end"], "module": _module(f["path"]), "qual": n.get("qual") or n["name"]})
    return out


def _tests_for(wt, targets):
    """Test files that name a changed function or its module."""
    words = {t["short"] for t in targets} | {t["module"].rsplit(".", 1)[-1] for t in targets}
    words = {w for w in words if len(w) > 2 and w != "__init__"}
    hits = []
    for dp, dn, fn in os.walk(wt):
        dn[:] = [d for d in dn if not d.startswith(".") and d not in ("node_modules", "build", "dist")]
        for name in fn:
            rel = os.path.relpath(os.path.join(dp, name), wt)
            if not (name.endswith(".py") and TEST.search(rel)):
                continue
            try:
                text = open(os.path.join(dp, name), errors="replace").read()
            except OSError:
                continue
            score = sum(text.count(w) for w in words)
            if score:
                hits.append((-score, rel))
    return [r for _, r in sorted(hits)[:MAX_TEST_FILES]]


def _sh(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, capture_output=True, text=True)


def _tests_from(wt, base, rev):
    """Replace the base checkout's tests with another revision's (the evaluation's guard against leaks)."""
    changed = _sh(wt, "diff", "--name-only", base, rev).stdout.split()
    for p in [p for p in changed if TEST.search(p)]:
        if _sh(wt, "cat-file", "-e", "%s:%s" % (rev, p)).returncode == 0:
            _sh(wt, "checkout", rev, "--", p)
        elif os.path.exists(os.path.join(wt, p)):
            os.remove(os.path.join(wt, p))


def _run(cwd, script, args, timeout, python):
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(script)
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1")
    try:
        return subprocess.run([python, fh.name] + args, cwd=cwd, capture_output=True, text=True,
                              timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return None
    finally:
        os.remove(fh.name)


def _replay(cwd, spec, python):
    d = tempfile.mkdtemp(prefix="witness-replay-")
    try:
        sp, op = os.path.join(d, "spec.json"), os.path.join(d, "out.json")
        json.dump(spec, open(sp, "w"))
        r = _run(cwd, REPLAYER, [sp, op], REPLAY_TIMEOUT, python)
        if r is not None and os.path.exists(op):
            return json.load(open(op))
        _replay.err = "timed out" if r is None else (r.stderr or r.stdout)[-300:]
        return None
    finally:
        shutil.rmtree(d, ignore_errors=True)


def check(ctx, python=None):
    """([{fn, call, before, after, how, tried}], notes): changed Python functions whose new version behaves
    differently from the old on an input recorded from the project's own tests."""
    python = python or os.environ.get("WITNESS_PYTHON") or sys.executable
    root, base = ctx["root"], ctx["base"]
    found, notes = [], []
    if not any(f["status"] == "M" and f["path"].endswith(".py") for f in ctx["facts"]):
        return found, notes
    wt = tempfile.mkdtemp(prefix="witness-record-")
    try:
        C.git(root, "worktree", "add", "--detach", "-f", wt, base)
        rev = os.environ.get("WITNESS_REPLAY_TESTS_FROM")
        if rev:
            _tests_from(wt, base, rev)
        targets = _targets(ctx, wt)
        tests = _tests_for(wt, targets)
        if not targets or not tests:
            notes.append("replay: no tests touch the changed functions")
            return found, notes
        d = tempfile.mkdtemp(prefix="witness-rec-")
        tp, cp = os.path.join(d, "targets.json"), os.path.join(d, "calls.json")
        json.dump([{k: t[k] for k in ("file", "short", "start", "end")} for t in targets], open(tp, "w"))
        r = _run(wt, RECORDER, [tp, cp] + tests, RECORD_TIMEOUT, python)
        if not os.path.exists(cp):
            notes.append("replay: recording failed (%s)" % ("timed out" if r is None else (r.stderr or r.stdout)[-200:]))
            return found, notes
        calls = json.load(open(cp))
        shutil.rmtree(d, ignore_errors=True)
        spec = [{"module": t["module"], "qual": t["qual"], "line": t["start"], "calls": calls.get(str(i), [])}
                for i, t in enumerate(targets)]
        if not any(s["calls"] for s in spec):
            notes.append("replay: the tests never called the changed functions")
            return found, notes
        head_spec = [dict(s, line=ctx["g"].nodes[t["fact"]["id"]]["line"]) for s, t in zip(spec, targets)]
        old1, old2, new = _replay(wt, spec, python), _replay(wt, spec, python), _replay(root, head_spec, python)
        if not (old1 and old2 and new):
            notes.append("replay: a replay run failed: %s" % getattr(_replay, "err", ""))
            return found, notes
        for t, s, a, b, h in zip(targets, spec, old1, old2, new):
            if "import" in a or "import" in h:
                notes.append("replay: %s: %s" % (t["qual"], a.get("import") or h.get("import")))
                continue
            notes.append("replay: %s: %d recorded calls" % (t["qual"], len(s["calls"])))
            for k, c in enumerate(s["calls"]):
                x, y, z = a["res"][k], b["res"][k], h["res"][k]
                if "skip" in x or "skip" in z or x != y or x["r"][0] == "skip" or z["r"][0] == "skip":
                    continue  # couldn't load, timed out, or the old version isn't deterministic
                if (x["r"], x["state"]) != (z["r"], z["state"]):
                    before, after = list(x["r"]), list(z["r"])
                    if x["r"] == z["r"]:
                        before, after = ["leaves", "`self` as " + x["state"][:300]], ["leaves", z["state"][:300]]
                    found.append({"fn": t["fact"], "call": "%s(%s)" % (t["qual"], c["shown"]), "before": before,
                                  "after": after, "how": "recorded while running `%s`" % (c["test"] or "the tests"),
                                  "tried": len(s["calls"]), "by": "replay"})
                    break  # one input per function is enough to show the change
        return found, notes
    finally:
        C.git(root, "worktree", "remove", "--force", wt)
        shutil.rmtree(wt, ignore_errors=True)
