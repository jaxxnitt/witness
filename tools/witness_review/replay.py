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

from . import codemap as C, sandbox as SB

MAX_CALLS = 40          # recorded calls kept per function
MAX_TEST_FILES = 8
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
    # old projects pin old pytest: --no-header needs pytest 6; a few broken test files must not stop the rest
    _new = int(pytest.__version__.split(".")[0]) >= 6
    pytest.main(["-q", "-p", "no:cacheprovider"] + (["--no-header"] if _new else []) +
                ["-o", "addopts=", "--continue-on-collection-errors"] + sys.argv[3:])
finally:
    sys.setprofile(None); threading.setprofile(None)
    json.dump({str(k): v for k, v in calls.items()}, open(out_path, "w"))
    sys.stdout.flush(); sys.stderr.flush()
    os._exit(0)  # don't wait for threads the tests left running
'''.replace("%(max)d", str(MAX_CALLS))

REPLAYER = r'''
import builtins, importlib, io, itertools, json, os, pickle, re, signal, socket, subprocess, sys, types
root = os.getcwd()
sys.path[:0] = [root, os.path.join(root, "src")]
def _no(*a, **k):
    raise RuntimeError("witness: side effect blocked")
_REAL = dict(popen=subprocess.Popen, mkdir=os.mkdir, open=builtins.open, unlink=os.unlink, rmdir=os.rmdir)
_ALLOWED = set(filter(None, os.environ.get("WITNESS_PROBE_PROGRAMS", "git").split(",")))
_SCRATCH_ROOTS = []


def _scratch_dir():
    base = os.environ.get("TMPDIR") or os.environ.get("TEMP") or "/tmp"  # not tempfile: it test-writes a file
    for i in range(1000):
        d = os.path.join(base, "witness-scratch-%d-%d-%d" % (os.getpid(), len(_SCRATCH_ROOTS), i))
        try:
            _REAL["mkdir"](d, 0o700)
        except FileExistsError:
            continue
        _SCRATCH_ROOTS.append(d)
        return d
    raise RuntimeError("witness: no scratch directory")


def SCRATCH(files=None):
    """A fresh temporary directory holding `files` ({relative path: text}); returns its path. The only place a
    probe may write."""
    d = _scratch_dir()
    for rel, text in (files or {}).items():
        path = os.path.normpath(os.path.join(d, rel))
        if not path.startswith(d + os.sep):
            raise RuntimeError("witness: scratch path escapes its directory")
        parts = os.path.relpath(os.path.dirname(path), d).split(os.sep)
        cur = d
        for part in parts:
            if part in ("", "."):
                continue
            cur = os.path.join(cur, part)
            if not os.path.isdir(cur):
                _REAL["mkdir"](cur, 0o700)
        with _REAL["open"](path, "w") as fh:
            fh.write(text)
    return d


def _cleanup():
    for d in _SCRATCH_ROOTS:
        for dp, dns, fns in os.walk(d, topdown=False):
            for f in fns:
                try:
                    _REAL["unlink"](os.path.join(dp, f))
                except OSError:
                    pass
            try:
                _REAL["rmdir"](dp)
            except OSError:
                pass


import atexit
atexit.register(_cleanup)


def REAL(args, files=None, timeout=20):
    """Run an allowed program (git by default; WITNESS_PROBE_PROGRAMS widens it) inside a fresh scratch directory
    holding `files`, to see what it really prints today. `args` is one command (["git", "status"]) or a list of
    commands run in order in the same directory. Returns (exit code, stdout + stderr) of the last one."""
    cmds = args if args and isinstance(args[0], (list, tuple)) else [args]
    for c in cmds:
        if not c or os.path.basename(c[0]) not in _ALLOWED:
            raise RuntimeError("witness: only %s may be run from a probe" % ", ".join(sorted(_ALLOWED)))
    d = SCRATCH(files)
    rc, out = 0, ""
    for c in cmds:
        rc, out = _run_one(c, d, timeout)
    return rc, out


def _run_one(args, d, timeout):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": d, "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "w", "GIT_AUTHOR_EMAIL": "w@w",
           "GIT_COMMITTER_NAME": "w", "GIT_COMMITTER_EMAIL": "w@w"}
    p = _REAL["popen"](list(args), cwd=d, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       stdin=subprocess.DEVNULL)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
    return p.returncode, out.decode("utf-8", "replace")[-4000:]


builtins.REAL, builtins.SCRATCH = REAL, SCRATCH
socket.socket.connect = _no; socket.socket.connect_ex = _no; socket.socket.bind = _no
socket.create_connection = _no
_Popen = subprocess.Popen
def _popen(*a, **k):  # ctypes.util.find_library looks up a shared library with ldconfig or gcc: read-only, allowed
    f = sys._getframe(1)
    while f is not None:
        if f.f_code.co_filename.replace("\\", "/").endswith("ctypes/util.py"):
            return _Popen(*a, **k)
        f = f.f_back
    _no()
subprocess.Popen = _popen; os.system = _no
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
        s = re.sub(r" at 0x[0-9a-fA-F]+", "", repr(x))
        # past 400 characters keep a fingerprint of the rest: two values differing at character 401 must not compare
        # equal (hash() is stable here: PYTHONHASHSEED=0)
        return s if len(s) <= 400 else s[:400] + "…#%08x" % (hash(s) & 0xffffffff)
    if type(x).__name__ == "Decimal":  # exactly what the code returned: Decimal('1.00'), not Decimal('1')
        return repr(x)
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
MAXV = 400  # calls per function, variants included


def _short(v):
    s = re.sub(r" at 0x[0-9a-fA-F]+", "", repr(v))
    return s if len(s) <= 80 else s[:80] + "…"


def _mutants(v, named):
    """Values next to v: the edge cases code most often gets wrong, and the values the function itself names."""
    out = []
    if isinstance(v, bool):
        out = [not v]
    elif isinstance(v, int):
        out = [0, 1, -1, v - 1, v + 1] + [x for x in named if isinstance(x, int) and not isinstance(x, bool)]
    elif isinstance(v, float):
        out = [0.0, -v, v + 1, 1e-9]
    elif isinstance(v, str):
        out = ["", v + v, v[:1], v + "\n", "\u00e9" + v, v + "\\", v + "'", v + '"', " " + v + " ", v.upper()]
        out += [x for x in named if isinstance(x, str)]
    elif isinstance(v, bytes):
        out = [b"", v + v, v[:1], v + b"\n"]
    elif isinstance(v, (list, tuple)):
        t = type(v)
        try:
            out = [t(), t(v[:1]), t(list(v[:1]) * 2), t(list(v)[::-1]), t(list(v) + list(v[-1:])),
                   t(list(v[:1]) * len(v))]
        except Exception:
            out = []
    elif isinstance(v, dict):
        out = [{}] + ([dict(list(v.items())[:1])] if v else [])
    elif v is None:
        out = [x for x in named if x is not None][:3]
    seen, keep = set(), []
    for x in out:
        key = (type(x).__name__, repr(x))
        if key not in seen and repr(x) != repr(v):
            seen.add(key)
            keep.append(x)
    return keep


def _variants(c, params, named, budget):
    """[(id, (param, value))]: one argument changed at a time, `self` and `cls` left alone."""
    out = []
    for name in c["names"]:
        if name in ("self", "cls") or name not in params:
            continue
        for m, value in enumerate(_mutants(params[name], named)):
            if budget[0] <= 0:
                return out
            budget[0] -= 1
            out.append(("%s.%d" % (name, m), (name, value)))
    obj = params.get("self")
    state = getattr(obj, "__dict__", None) if obj is not None else None
    for attr in sorted(state) if isinstance(state, dict) else []:
        if attr.startswith("__") or callable(state[attr]):
            continue
        for m, value in enumerate(_mutants(state[attr], named)):
            if budget[0] <= 0:
                return out
            budget[0] -= 1
            out.append(("self.%s.%d" % (attr, m), ("self." + attr, value)))
    return out


def _settle(v):
    """The value a caller actually gets: an async function's result is awaited, a generator is drained (up to 50
    items). Comparing the coroutine or generator objects themselves would call every async change 'same'."""
    import inspect, asyncio, itertools
    if inspect.iscoroutine(v):
        return asyncio.run(v)
    if inspect.isgenerator(v):
        return ["yields"] + list(itertools.islice(v, 50))
    if inspect.isasyncgen(v):
        async def drain():
            out = []
            async for x in v:
                out.append(x)
                if len(out) >= 50:
                    break
            return out
        return ["yields"] + asyncio.run(drain())
    return v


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
    budget = [MAXV]
    for k, c in enumerate(t["calls"]):
        try:
            base_params = pickle.loads(bytes.fromhex(c["blob"]))
        except BaseException as e:
            continue
        for vid, change in [("r", None)] + _variants(c, base_params, t.get("named") or [], budget):
            try:
                params = pickle.loads(bytes.fromhex(c["blob"]))  # fresh objects for every run
                shown = c["shown"]
                if change:
                    name, value = change
                    if name.startswith("self."):
                        setattr(params["self"], name[5:], value)
                    else:
                        params[name] = value
                    shown = "%s, with %s=%s" % (c["shown"], name, _short(value))
                args = [params[n] for n in c["names"] if n in params]
                if c["star"]:
                    args += list(params.get(c["star"], ()))
                kw = dict(params.get(c["kw"], {})) if c["kw"] else {}
            except BaseException:
                continue
            signal.alarm(3)
            try:
                r = ("returns", canon(_settle(fn(*args, **kw))))
            except TimeoutError:
                r = ("skip", "timeout")
            except BaseException as e:
                r = ("raises", "%s: %s" % (type(e).__name__, re.sub(r" at 0x[0-9a-fA-F]+", "", str(e))[:200]))
            finally:
                signal.alarm(0)
            try:
                state = canon(args[0]) if c["names"][:1] == ["self"] and args else ""
            except BaseException:
                state = ""
            res.append({"id": "%d:%s" % (k, vid), "r": r, "state": state, "shown": shown, "test": c["test"],
                        "variant": change is not None})
    out.append({"res": res})
json.dump(out, _open(sys.argv[2], "w"))
'''


def _named(ctx, t):
    """Literal values the function's old or new code names (strings it compares with, numbers it checks)."""
    from . import diffexec as D
    n = ctx["g"].nodes[t["fact"]["id"]]
    head = "\n".join(C._lines(ctx["root"], t["fact"]["path"])[n["line"] - 1:n["end"]])
    base = "\n".join(open(t["file"], errors="replace").read().splitlines()[t["start"] - 1:t["end"]])
    vals = []
    for src in (head, base):
        try:
            vals += [v for v in D._named_values(D._dedent(src)) if isinstance(v, (str, int, float)) or v is None]
        except Exception:  # noqa: BLE001 - extra seed values are optional; replay works without them
            pass
    return list(dict.fromkeys(vals))[:12]


def _module(path):
    p = path[4:] if path.startswith("src/") else path
    p = p[:-3] if p.endswith(".py") else p
    return p[:-9] if p.endswith("/__init__") else p.replace("/", ".")


TRANSPARENT = {"staticmethod", "classmethod", "property", "lru_cache", "functools.lru_cache", "cache",
               "functools.cache", "abstractmethod", "abc.abstractmethod", "overload", "typing.overload", "override",
               "typing.override", "typing_extensions.override"}


def decorators(text, start):
    """Decorator names on the definition that starts (decorators included) at line `start` of `text`."""
    lines = text.split("\n")[start - 1:start + 30]
    out = []
    for ln in lines:
        if re.match(r"\s*(async\s+)?def\b", ln):
            break
        m = re.match(r"\s*@([\w.]+)", ln)
        if m:
            out.append(m.group(1))
    return out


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
        head_text = "\n".join(C._lines(ctx["root"], f["path"]))
        dec_old, dec_new = decorators(before, old["start"]), decorators(head_text, n["line"])
        out.append({"fact": f, "file": os.path.join(wt, f["path"]), "short": n["name"].rsplit(".", 1)[-1],
                    "start": old["start"], "end": old["end"], "module": _module(f["path"]), "qual": n.get("qual") or n["name"],
                    "decorators": (dec_old, dec_new),
                    # the replay calls the function body; a decorator that isn't known to be transparent may change
                    # what callers get, so the result speaks only for the body
                    "opaque": sorted({d for d in dec_old + dec_new if d not in TRANSPARENT})})
    return out


def _tests_for(wt, targets):
    """Test files that import a changed module; failing that, ones that name a changed function (long names only:
    `read` or `len` appear everywhere)."""
    mods = {t["module"].rsplit(".", 1)[-1] for t in targets} - {"__init__"}
    imp = re.compile(r"^\s*(from|import)\s+[\w.]*\b(%s)\b|^\s*from\s+[\w.]+\s+import\s+.*\b(%s)\b" % (
        "|".join(map(re.escape, mods)) or "$^", "|".join(map(re.escape, mods)) or "$^"), re.M)
    names = {t["short"] for t in targets if len(t["short"]) >= 6}
    first, second = [], []
    for dp, dn, fn in os.walk(wt):
        dn[:] = [d for d in dn if not d.startswith(".") and d not in ("node_modules", "build", "dist")]
        for name in fn:
            rel = os.path.relpath(os.path.join(dp, name), wt)
            if not (name.endswith(".py") and TEST.search(rel)) or name == "conftest.py":
                continue
            try:
                text = open(os.path.join(dp, name), errors="replace").read()
            except OSError:
                continue
            if imp.search(text):
                first.append((-sum(text.count(n) for n in names | mods), rel))
            elif names and any(re.search(r"\b%s\b" % re.escape(n), text) for n in names):
                second.append((-sum(text.count(n) for n in names), rel))
    return [r for _, r in sorted(first)[:MAX_TEST_FILES]] or [r for _, r in sorted(second)[:MAX_TEST_FILES]]


def _sh(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, capture_output=True, text=True, env=C.git_env())


def _tests_from(wt, base, rev):
    """Replace the base checkout's tests with another revision's (the evaluation's guard against leaks)."""
    changed = _sh(wt, "diff", "--name-only", base, rev).stdout.split()
    for p in [p for p in changed if TEST.search(p)]:
        if _sh(wt, "cat-file", "-e", "%s:%s" % (rev, p)).returncode == 0:
            _sh(wt, "checkout", rev, "--", p)
        elif os.path.exists(os.path.join(wt, p)):
            os.remove(os.path.join(wt, p))


def _run(cwd, script, args, timeout, python):
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, dir=SB.scratch()) as fh:  # readable inside the sandbox
        fh.write(script)
    env = SB.env({"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        return subprocess.run(SB.wrap([python, fh.name] + args, read=[cwd]), cwd=cwd, capture_output=True, text=True,
                              timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return None
    finally:
        os.remove(fh.name)


def _replay(cwd, spec, python):
    d = tempfile.mkdtemp(prefix="witness-replay-", dir=SB.scratch())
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
    ledger = ctx.setdefault("ledger", [])

    def log(t, outcome, reason=""):
        ledger.append({"path": t["fact"]["path"], "name": t["qual"], "outcome": outcome, "reason": reason,
                       "by": "inputs recorded from the tests"})
    wt, d = tempfile.mkdtemp(prefix="witness-record-"), None
    try:
        try:
            C.worktree_add(root, wt, base)
        except C.GitError as e:
            notes.append("replay: %s" % e)
            return found, notes
        rev = os.environ.get("WITNESS_REPLAY_TESTS_FROM")
        if rev:
            _tests_from(wt, base, rev)
        targets = _targets(ctx, wt)
        tests = _tests_for(wt, targets)
        if not targets or not tests:
            notes.append("replay: no tests touch the changed functions")
            return found, notes
        d = tempfile.mkdtemp(prefix="witness-rec-", dir=SB.scratch())
        tp, cp = os.path.join(d, "targets.json"), os.path.join(d, "calls.json")
        json.dump([{k: t[k] for k in ("file", "short", "start", "end")} for t in targets], open(tp, "w"))
        r = _run(wt, RECORDER, [tp, cp] + tests, RECORD_TIMEOUT, python)
        if not os.path.exists(cp):
            why = "timed out" if r is None else (r.stderr or r.stdout)[-200:]
            notes.append("replay: recording failed (%s)" % why)
            for t in targets:
                log(t, "not run", "recording the tests failed: %s" % why[-120:])
            return found, notes
        calls = json.load(open(cp))
        shutil.rmtree(d, ignore_errors=True)
        spec = [{"module": t["module"], "qual": t["qual"], "line": t["start"], "calls": calls.get(str(i), []),
                 "named": _named(ctx, t)} for i, t in enumerate(targets)]
        if not any(s["calls"] for s in spec):
            tail = [x for x in ((r.stdout or "") + (r.stderr or "")).strip().splitlines() if x.strip()][-1:] if r else []
            if tail and re.search(r"\berrors?\b", tail[0]) and "passed" not in tail[0]:
                notes.append("replay: the tests could not run here (%s); set WITNESS_PYTHON to the project's "
                             "environment, or run with --no-run" % tail[0][:160])
                for t in targets:
                    log(t, "not run", "the tests could not run: %s" % tail[0][:120])
            else:
                for t in targets:
                    log(t, "not reached", "no test called it")
                notes.append("replay: the tests never called the changed functions%s" % (
                    " (the test run ended with: %s)" % tail[0][:160] if tail else ""))
            return found, notes
        head_spec = [dict(s, line=ctx["g"].nodes[t["fact"]["id"]]["line"]) for s, t in zip(spec, targets)]
        old1, old2 = _replay(wt, spec, python), _replay(wt, spec, python)
        new, new2 = _replay(root, head_spec, python), _replay(root, head_spec, python)
        if not (old1 and old2 and new and new2):
            notes.append("replay: a replay run failed: %s" % getattr(_replay, "err", ""))
            return found, notes
        for t, s, a, b, h, h2 in zip(targets, spec, old1, old2, new, new2):
            if "import" in a or "import" in h:
                notes.append("replay: %s: %s" % (t["qual"], a.get("import") or h.get("import")))
                if "import" in h and "import" not in a:  # ran on the base, not on this change
                    log(t, "regressed", h["import"][:200])
                else:
                    log(t, "not run", (a.get("import") or h.get("import"))[:160])
                continue
            if not s["calls"]:
                log(t, "not reached", "no test called it")
                continue
            if t["decorators"][0] != t["decorators"][1]:
                log(t, "not run", "its decorators changed (%s -> %s), so comparing the bodies says nothing about what "
                    "callers get" % (", ".join("@" + d for d in t["decorators"][0]) or "none",
                                     ", ".join("@" + d for d in t["decorators"][1]) or "none"))
                continue
            notes.append("replay: %s: %d recorded calls" % (t["qual"], len(s["calls"])))
            A = {x["id"]: x for x in a["res"]}
            B = {x["id"]: x for x in b["res"]}
            H2 = {x["id"]: x for x in h2.get("res", [])}
            differs, compared, raised_same, raised = [], 0, 0, set()
            for z in h["res"]:
                x, y = A.get(z["id"]), B.get(z["id"])
                if not x or not y or x != y or x["r"][0] == "skip" or z["r"][0] == "skip" or H2.get(z["id"]) != z:
                    continue  # not run on both, timed out, or either version isn't deterministic
                if not x["variant"]:
                    compared += 1  # only recorded inputs count as agreement; an edge-case variant is our own guess
                if (x["r"], x["state"]) != (z["r"], z["state"]):
                    differs.append((x, z))
                elif x["r"][0] == "raises" and not x["variant"]:
                    raised_same += 1
                    raised.add(str(x["r"][1])[:120])
            if not differs:
                # evidence for the other side: old and new agreed on every input both ran, including any that made
                # the old code raise (a check that still fires the same way)
                if compared and not t["opaque"]:
                    ctx.setdefault("agreed", []).append({"path": t["fact"]["path"], "name": t["fact"]["name"],
                                                         "inputs": compared, "raised_same": raised_same,
                                                         "raised": sorted(raised)})
                log(t, "same" if compared else "not run", ("%d recorded input%s" % (compared, "" if compared == 1 else "s")
                    + ("; body only, decorators not applied (%s)" % ", ".join("@" + d for d in t["opaque"])
                       if t["opaque"] else ""))
                    if compared else "no recorded input ran on both versions")
                continue
            log(t, "differs", "%d recorded input%s" % (compared, "" if compared == 1 else "s"))
            # a recorded input beats a variant of one; an input the old code handled beats one it rejected
            differs.sort(key=lambda p: (p[0]["variant"], p[0]["r"][0] == "raises"))
            x, z = differs[0]
            before, after = list(x["r"]), list(z["r"])
            if x["r"] == z["r"]:
                before, after = ["leaves", "`self` as " + x["state"][:300]], ["leaves", z["state"][:300]]
            how = ("recorded while running `%s`" if not x["variant"] else
                   "a variant of a call recorded while running `%s` (one argument changed to an edge case)") % (
                x["test"] or "the tests")
            if t["opaque"]:
                how += "; decorators not applied (%s), so this is the body of `%s`, not necessarily what callers get" % (
                    ", ".join("@" + d for d in t["opaque"]), t["short"])
            found.append({"fn": t["fact"], "call": "%s(%s)" % (t["qual"], x["shown"]), "before": before,
                          "after": after, "how": how, "tried": len(h["res"]), "by": "replay",
                          "variant": x["variant"], "differing": len(differs),
                          "examples": [("%s(%s)" % (t["qual"], p[0]["shown"]), list(p[0]["r"]), list(p[1]["r"]),
                                        p[0]["state"][:200], p[1]["state"][:200]) for p in differs[:3]]})
        return found, notes
    finally:
        C.worktree_remove(root, wt)
        if d:  # also on the early returns (a failed recording left witness-rec-* folders behind)
            shutil.rmtree(d, ignore_errors=True)


OLD_TESTS_TIMEOUT = 300
_RESULT = re.compile(r"^(PASSED|FAILED|ERROR)\s+(\S+::\S+)(?:\s+-\s+(.*))?$", re.M)


_SECTION = re.compile(r"^_{3,} (\S+) _{3,}$", re.M)
_FRAME = re.compile(r"^(\S+\.py):(\d+): in (\w+)$", re.M)
_ASSERT = re.compile(r"^E\s{2,}(.*)$", re.M)


def failure_detail(out):
    """{test name: (frames [(path, line, function)], first E line)} from pytest's --tb=short output: where each
    failure went, so it is pinned on the changed function it passed through, and its assertion in full."""
    got, heads = {}, list(_SECTION.finditer(out or ""))
    for k, m in enumerate(heads):
        part = out[m.end():heads[k + 1].start() if k + 1 < len(heads) else len(out)]
        e = _ASSERT.search(part)
        got[m.group(1)] = ([(p, int(n), f) for p, n, f in _FRAME.findall(part)], e.group(1).strip() if e else "")
    return got


def _pytest(cwd, tests, python, detail=None):
    """{test id: (outcome, message)} for one pytest run in the sandbox, or None if it didn't run. With a dict as
    `detail`, failures are also traced (--tb=short) into it (see failure_detail)."""
    env = SB.env({"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1", "COLUMNS": "400"})
    cmd = [python, "-m", "pytest", "-rA", "-q", "-p", "no:cacheprovider"] + (
        ["-vv", "--tb=short"] if detail is not None else []) + tests
    try:
        r = subprocess.run(SB.wrap(cmd, read=[cwd]), cwd=cwd, capture_output=True, text=True,
                           timeout=OLD_TESTS_TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return None
    out = {m.group(2): (m.group(1), (m.group(3) or "").strip()) for m in _RESULT.finditer(r.stdout or "")}
    if detail is not None:
        detail.update(failure_detail(r.stdout))
    return out or None


def old_tests(ctx, python=None):
    """Tests that pass on the base and fail when the base's own test files run against this change's code: a
    behaviour the old tests pinned is gone. The strongest no-AI signal for code from a coding agent, which may also
    have edited that test until it passed. ([{test, message, edited}], notes)"""
    python = python or os.environ.get("WITNESS_PYTHON") or sys.executable
    root, base = ctx["root"], ctx["base"]
    notes, found = [], []
    changed = [f for f in _sh(root, "diff", "--name-only", base).stdout.split() if f.endswith(".py")]
    code = [p for p in changed if not TEST.search(p)]
    if not code:
        return found, notes
    wt = tempfile.mkdtemp(prefix="witness-oldtests-")
    mixed = tempfile.mkdtemp(prefix="witness-mixed-", dir=SB.scratch())
    try:
        try:
            C.worktree_add(root, wt, base)
        except C.GitError as e:
            return found, ["old tests: %s" % e]
        targets = _targets(ctx, wt)
        tests = _tests_for(wt, targets) if targets else []
        if not tests:
            return found, notes
        # the base checkout with this change's code files laid over it: old tests, new code
        dst = os.path.join(mixed, "w")
        shutil.copytree(wt, dst, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        for p in code:
            src = os.path.join(root, p)
            if os.path.exists(src):
                os.makedirs(os.path.dirname(os.path.join(dst, p)) or dst, exist_ok=True)
                shutil.copy2(src, os.path.join(dst, p))
            elif os.path.exists(os.path.join(dst, p)):
                os.remove(os.path.join(dst, p))
        before = _pytest(wt, tests, python)
        if not before:
            return found, ["old tests: the tests could not run on the base"]
        after, again = _pytest(dst, tests, python), None
        if not after:
            return found, ["old tests: the tests could not run on the new code"]
        broke = [t for t, (o, _) in after.items() if o in ("FAILED", "ERROR") and before.get(t, ("",))[0] == "PASSED"]
        trace = {}
        if broke:  # a test that fails only sometimes proves nothing; this run also records where each failure went
            again = _pytest(dst, tests, python, detail=trace) or {}
            broke = [t for t in broke if again.get(t, ("",))[0] in ("FAILED", "ERROR")]
        edited = set(_sh(root, "diff", "--name-only", base).stdout.split())
        gone = set(_sh(root, "diff", "--name-only", "--diff-filter=D", base).stdout.split())
        for t in broke:
            path = t.split("::", 1)[0]
            frames, said = trace.get(t.split("::")[-1], trace.get(".".join(t.split("::")[1:]), ([], "")))
            found.append({"test": t, "path": path, "message": (said or after[t][1])[:300], "frames": frames,
                          "edited": "deleted" if path in gone else "edited" if path in edited else ""})
        notes.append("old tests: %d run, %d passed on the base, %d fail on the new code" % (
            len(before), sum(1 for o, _ in before.values() if o == "PASSED"), len(found)))
        return found, notes
    finally:
        try:
            C.worktree_remove(root, wt)
        except Exception:  # noqa: BLE001
            shutil.rmtree(wt, ignore_errors=True)
        shutil.rmtree(mixed, ignore_errors=True)
