"""Record and replay: find behaviour changes by running the project's own tests. No AI.

1. Record. In a checkout of the base branch, run the tests that touch the changed code with a tracer on, and save
   the arguments of every call into a changed function: real inputs, from real code paths.
2. Replay. Call the old version and the new with each recorded input, several times (to drop anything that isn't deterministic), in a sandbox with the network, file writes, deletes and new processes blocked.
3. Report every input where the new version returns something else, raises something else, or leaves its inputs
   (such as `self`) in a different state. Each report is a concrete, reachable call with the real old and new
   outcome: a fact, not a guess.

Python only, for now. Tests can be taken from another revision (WITNESS_REPLAY_TESTS_FROM), which the evaluation
uses so a fix's own new test never supplies the input.
"""
import ast
import collections
import functools
import glob
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from . import codemap as C, diffexec as D, explain as X, sandbox as SB, tree as T, values as V

MAX_CALLS = 40          # recorded calls kept per function
EXAMPLES = 12           # differing inputs of one function that are kept
MAX_TEST_FILES = 8
OLD_TESTS_BUDGET = 40  # seconds the base branch's tests may take on the old code: past the first files, as many more as fit
RECORD_LIMIT = 60  # seconds of the tests' run to record from, at most; tests are many times slower while recorded
ENOUGH = 8  # recorded calls of each function, after which only the tests that name it still run
REPLAY_TIMEOUT = 120
TEST = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$")

GET_PYTEST = """try:
    import pytest
except ImportError:  # a project that tests with unittest: Witness's own runs its tests too
    sys.path.append(os.environ.get("WITNESS_PYTEST") or "/nowhere")
    try:
        import pytest
    except Exception:  # it was installed for a newer Python
        sys.exit("No module named 'pytest' for Python %d.%d, and Witness has none that fits: install it there" % sys.version_info[:2])
"""
NO_COVERAGE = """
class NoCoverage:  # one the project's settings ask for would fail a run of a few tests
    @pytest.hookimpl(hookwrapper=True)
    def pytest_load_initial_conftests(self, early_config, parser):
        if hasattr(early_config.known_args_namespace, "no_cov"):
            early_config.known_args_namespace.no_cov = True
        yield
        import importlib.util  # nor may one fail it that isn't installed
        if not importlib.util.find_spec("pytest_cov"):
            for name in ("--cov", "--cov-report", "--cov-config", "--cov-context", "--cov-fail-under", "--cov-append", "--cov-branch", "--cov-reset", "--no-cov", "--no-cov-on-fail"):
                try:
                    parser.addoption(name, nargs="?", action="append", dest="witness_no_cov")
                except ValueError:  # the project has an option of that name itself
                    pass
"""

RECORDER = SB.IMPORTS + V.TREE + r'''
import _thread, copy, dis, hashlib, inspect, json, os, pickle, socket, sys, threading, time
peek[0] = True  # what the tests' own run gives is looked at, never used up
_open, _dump, _exit = open, json.dump, os._exit  # a test may have these patched when the time is up
def _near(real):  # a test's own server on this machine, no other
    def connect(self, at):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not str(at[0]).startswith(("127.", "::1", "localhost")):
            raise OSError("witness: network blocked while recording")
        return real(self, at)
    return connect
socket.socket.connect, socket.socket.connect_ex = _near(socket.socket.connect), _near(socket.socket.connect_ex)
targets = json.load(open(sys.argv[1]))
out_path = sys.argv[2]
by_file = {}
for i, t in enumerate(targets):
    by_file.setdefault(os.path.realpath(t["file"]), []).append((i, t))
known = {}  # a code object's file name -> the targets in that file
calls = {i: [] for i in range(len(targets))}
lost = {}  # target -> {why calls to it were not recorded: how many}
hash_only = bool(os.environ.get("WITNESS_REC_HASHES"))  # only which inputs occur, not the inputs themselves
seen = {}  # (target, which call it is) -> its record
busy = [False]
came, step, live = {}, {}, {}  # calls seen of each target; one in how many is kept; id of a running call's frame -> (its record, its arguments)
mine = os.path.basename(os.path.dirname(os.environ["TMPDIR"])).encode()  # in the path of a test's temporary folder: another in each run
def _clock_set(real=time.time, pc=time.perf_counter, at=time.time() - time.perf_counter()):  # as defaults: freezegun replaces names in every module
    return time.time is not real or abs(real() - pc() - at) > 5  # a test's own fake is not called: it may count its calls
def _targets(code):
    ts = known.get(code.co_filename)
    if ts is None:  # looked up on disk once per file, not at every call the tests make
        ts = known[code.co_filename] = by_file.get(os.path.realpath(code.co_filename)) or ()
    return ts
def _miss(i, why):
    lost[i][why] = lost.setdefault(i, {}).get(why, 0) + 1
def _over(frame, what, value):
    """What a recorded call gave the test: a replay that gives something else says nothing."""
    if busy[0] or id(frame) not in live:
        return
    busy[0] = True
    try:
        rec, params = live[id(frame)]
        if what == "yields":
            if not frame.f_code.co_flags & 0x80 and len(rec["yields"]) < 1000:
                rec["yields"].append(tree(value))
            return
        del live[id(frame)]
        what = "returns" if isinstance(value, GeneratorExit) else what  # the test read no further
        state, was = left(params, bytes.fromhex(rec["blob"]))
        made = ["s", "generator", rec["yields"]] if frame.f_code.co_flags & 0x220 and what == "returns" else tree(value) if value is not frame else ["?"]
        rec["gave"] = {"r": [what, made], "state": state, "was": was}
        if rec.get("first", {}).get("gave", rec["gave"]) != rec["gave"]:
            _miss(rec["of"], "the same call gave the tests another result at another time")
    except Exception:
        pass
    finally:
        busy[0] = False
def _prof(frame, event, arg):
    if event == "return" and id(frame) in live:  # before Python 3.12: which error it was isn't told here
        op = dis.opname[frame.f_code.co_code[frame.f_lasti]]
        _over(frame, "yields" if op == "YIELD_VALUE" else "returns" if op.startswith("RETURN") else "raises", arg if op[:5] in ("YIELD", "RETUR") else frame)
    if event != "call" or busy[0]:
        return
    code = frame.f_code
    ts = _targets(code)
    if not ts:
        return
    for i, t in ts:
        if code.co_name != t["short"] or id(frame) in live or not (t["start"] - 5 <= code.co_firstlineno <= t["end"]):
            continue
        came[i] = came.get(i, 0) + 1
        if came[i] > 5000 or not hash_only and came[i] % step.get(i, 1):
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
            unset = {} if star and loc.get(star) else t["defaults"]
            params = {k: loc[k] for k in names + [x for x in (star, kw) if x] if k in loc and not (k in unset and (repr(loc[k]) == unset[k] or loc[k] is frame.f_globals.get(unset[k], unset)))}
            blob = pickle.dumps(params, protocol=4)
            # which call it is: its values by place, so that one with a parameter's new name is the same call
            h = hashlib.sha1(pickle.dumps(list(params.values()), protocol=4).replace(mine, b"")).hexdigest()
            first = seen.setdefault((i, h), {"of": i, "hash": h, "times": 0})
            first["times"] += 1
            if first["times"] > 1:
                if "yields" in first and first["times"] < 20:
                    live[id(frame)] = dict(first, yields=[], first=first), params
                return
            if hash_only:
                calls[i].append(h)
                return
            shown = ", ".join("%s=%s" % (k, _short(v)) for k, v in params.items() if k not in ("self", "cls"))
            if len(calls[i]) >= %(max)d:  # calls from all over the tests' run, not only its first ones
                calls[i][:], step[i] = calls[i][::2], step.get(i, 1) * 2
            first.update({"yields": [], "plain": "self" not in params and _direct(frame) and all(k == "cls" or _plain(v) for k, v in params.items()), "agen": bool(code.co_flags & 0x200), "names": names, "by_name": names[code.co_argcount:], "star": star, "kw": kw, "blob": blob.hex(),
                             "shown": shown, "clock": _clock_set(), "test": os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" (", 1)[0]})
            calls[i].append(first)
            if _id is not None or not code.co_flags & 0x220:  # nor what ends a generator
                live[id(frame)] = first, params
        except Exception:
            if not hash_only:
                _miss(i, _unsaved(frame.f_locals, names))
        finally:
            busy[0] = False
        return
def _direct(frame):  # the test itself calls it: what other code passes on may have changed with it
    return bool(frame.f_back) and os.path.basename(frame.f_back.f_code.co_filename) == os.path.basename(os.environ.get("PYTEST_CURRENT_TEST", "").split("::")[0])
def _unsaved(loc, names):
    for k in names:
        try:
            pickle.dumps(loc[k], protocol=4)
        except Exception:
            return "its tests pass `%s` (a %s), which can't be saved and replayed" % (k, type(loc.get(k)).__name__)
    return "its tests' arguments can't be saved and replayed"
_once = _thread.allocate_lock()
def _done(ended=True):
    _once.acquire()  # and never released: the first to get here writes the file and ends the process
    try:
        sys.setprofile(None); threading.setprofile(None)
        with _open(out_path, "w") as fh:
            _dump(dict({str(k): list(v) for k, v in calls.items()}, lost=dict(lost), stopped=not ended, ran=(_ran.tests, _ran.broken), done=_ran.done, failed=_ran.failed, came=dict(came)), fh)
        sys.stdout.flush(); sys.stderr.flush()
    finally:
        _exit(0)  # don't wait for threads the tests left running
def _ends(sleep=time.sleep):
    sleep(float(os.environ["WITNESS_REC_LIMIT"]))
    _done(False)  # what was recorded by then is kept
_thread.start_new_thread(_ends, ())  # `threading` knows nothing of it: gevent fails when it patches a program that has threads
_m = getattr(sys, "monitoring", None)  # Python 3.12: code in other files is looked at once, then runs at full speed
# (id 2 is cProfile's, which a test may use)
_id = next((i for i in (3, 4) if _m.get_tool(i) is None), None) if _m else None
if _id is None:
    sys.setprofile(_prof); threading.setprofile(_prof)
else:
    _m.use_tool_id(_id, "witness")
    _m.register_callback(_id, _m.events.PY_START, lambda code, at: _prof(sys._getframe(1), "call", None) if _targets(code)
                         else _m.DISABLE)
    for _e, _what in ((_m.events.PY_RETURN, "returns"), (_m.events.PY_YIELD, "yields"), (_m.events.PY_UNWIND, "raises")):
        _m.register_callback(_id, _e, lambda code, at, value, _what=_what, _off=None if _what == "raises" else _m.DISABLE:
                             _over(sys._getframe(1), _what, value) if _targets(code) else _off)
    _m.set_events(_id, _m.events.PY_START | _m.events.PY_RETURN | _m.events.PY_YIELD | _m.events.PY_UNWIND)
%(start)sclass _Ran:  # what "no test called it" rests on
    tests, broken, failed, named, done, enough = 0, 0, [], 0, 0, int(os.environ.get("WITNESS_REC_TESTS") or 0)
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):  # the tests that name a changed function run first
        def far(item, words={t["word"] for t in targets}):
            try:
                return not any(w in inspect.getsource(item.function) for w in words)
            except Exception:
                return True
        items.sort(key=far)
        self.named = sum(not far(x) for x in items)
    def pytest_runtest_logfinish(self):
        self.done += 1
        if self.done >= self.enough if hash_only else self.done >= self.named and min(map(len, calls.values())) >= %(enough)d:
            _done()
    def pytest_runtest_call(self, item):
        self.tests += 1
    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.failed.append(report.nodeid)
    def pytest_collectreport(self, report):
        self.broken += report.failed
_ran = _Ran()
try:
    # with the project's own options: they can say which plugins load. A few broken test files must not stop the rest, and it all happens in this process
    pytest.main(["-q", "-o", "cache_dir=" + os.path.join(os.environ["TMPDIR"], "cache"), "--continue-on-collection-errors", "--maxfail=0", "--tb=short", "--color=no"] +
                (["-n0"] if __import__("importlib.util").util.find_spec("xdist") else []) + sys.argv[3:], plugins=[NoCoverage(), _ran])
except BaseException:
    import traceback
    traceback.print_exc()  # why pytest could not start
finally:
    _done()
'''.replace("%(start)s", GET_PYTEST + NO_COVERAGE).replace("%(max)d", str(MAX_CALLS)).replace("%(enough)d", str(ENOUGH))

REPLAYER = D.GUARD + r'''
import types
MAXV = 400  # calls per function, variants included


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
    # an object's own attributes are never varied: a state no constructor builds proves nothing about real callers
    return out


def _by_code(mod, name, line):
    """The function object defined at that place in the module's file, however it is wrapped or stored."""
    import gc
    path = os.path.realpath(getattr(mod, "__file__", "") or "")
    best = None
    for o in gc.get_objects():
        if isinstance(o, types.FunctionType):
            c = o.__code__
            if c.co_name in (name, "<lambda>") and os.path.realpath(c.co_filename) == path:
                d = abs(c.co_firstlineno - line)
                if d <= 5 and (best is None or d < best[0]):
                    best = (d, o)
    return best[1] if best else None
def _data(mod):
    """{name: (where it is, its name there, its value saved)} of the module's own variables and those of its classes: a counter, a cache."""
    out, size = {}, 0
    for at, pre in [(mod, "")] + [(c, c.__name__ + ".") for c in vars(mod).values() if isinstance(c, type) and c.__module__ == mod.__name__]:
        for k, v in list(vars(at).items()):
            if not k.startswith("__") and size < 200000 and _plain(v):
                try:
                    out[pre + k] = at, k, pickle.dumps(v, 4)
                    size += len(out[pre + k][2])
                except Exception:
                    pass
    return out
mods = {}
def _things(mod):
    """{name: its tree} of the objects of the project's own classes that the module holds: a change in one is named, it isn't compared."""
    out = {}
    for k, v in list(vars(mod).items())[:300]:
        if not k.startswith("__") and _ours(getattr(sys.modules.get(type(v).__module__), "__file__", None)) and hasattr(v, "__dict__") and not isinstance(v, (type, types.ModuleType, types.FunctionType)):
            out[k] = tree(v)
    return out
def _put(at, k, blob):
    old, v = vars(at).get(k), pickle.loads(blob)
    if pickle.dumps(old, 4) == blob:
        return
    if type(old) is type(v) and hasattr(v, "clear"):  # in place: other modules hold it too
        old.clear()
        (old.update if hasattr(v, "update") else old.extend)(v)
    else:
        setattr(at, k, v)
_time, _time_ns, _ahead = time.time, time.time_ns, [0]  # every call starts at the same moment, in every run of every version
time.time = lambda: _time() + _ahead[0]
time.time_ns = lambda: _time_ns() + int(_ahead[0] * 10 ** 9)
spec = json.load(open(sys.argv[1]))
out, err = sys.stdout, sys.stderr
sys.path += sorted({os.path.join(os.getcwd(), os.path.dirname(c["test"].split("::")[0])) for t in spec["of"] for c in t["calls"]})  # a class a test makes itself
changed.update(t["qual"].split(".")[-1] for t in spec["of"])
def _one(i, id_, t, c, fn, data, change, keep):
    """Makes one call and writes what it gave, what it left changed and what it printed."""
    params = pickle.loads(bytes.fromhex(c["blob"]))  # fresh objects for every run
    shown = c["shown"]
    if change:
        params.update([change])
        # the call as it ran, printed from its arguments
        shown = ", ".join("%s=%s" % (k, _short(v)) for k, v in params.items() if k not in ("self", "cls"))
    # after a `*` in either version a parameter is passed by its name, the others by place: a new name for one is no news
    own = fn.__code__
    by_name = {*c["by_name"], *own.co_varnames[own.co_argcount:own.co_argcount + own.co_kwonlyargcount]}
    if any(n not in params for n in c["names"]):  # one was left out: those after it can't go by place
        by_name.update(c["names"][next(k for k, n in enumerate(c["names"]) if n not in params):])
    args = [params[n] for n in c["names"] if n in params and n not in by_name]
    if c["star"]:
        args += list(params.get(c["star"], ()))
    kw = {**{n: params[n] for n in c["names"] if n in params and n in by_name}, **(params.get(c["kw"], {}) if c["kw"] else {})}
    if not c["again"] and c["names"] != list(own.co_varnames[:own.co_argcount + own.co_kwonlyargcount]):
        return  # its parameters changed: this call may mean something else now
    env, text = dict(os.environ), io.StringIO()
    begin("%d:%s" % (i, id_), 3)
    things = _things(mods[i])
    _ahead[0] = float(os.environ.get("WITNESS_NOW") or _time()) - _time()
    refused, done, state, was, alias, v = False, True, {}, {}, None, None  # done: it gave a result, a value or an error it raises itself
    with warnings.catch_warnings(record=True) as warned:
        warnings.simplefilter("always")
        sys.stdout = sys.stderr = text
        try:
            v = fn(*args, **kw)
            r = ["returns", given(v)]
        except BaseException as e:
            r = ["raises", tree(e) if not late[0] else 0]
            refused = isinstance(e, TypeError) and not e.__traceback__.tb_next  # the call itself: the function never ran
            tb, done = e.__traceback__, False
            while tb and not done:
                done, tb = tb.tb_frame.f_code is own and dis.opname[own.co_code[tb.tb_lasti]] == "RAISE_VARARGS", tb.tb_next
        finally:
            sys.stdout, sys.stderr = out, err
            signal.alarm(0)
    if late[0]:  # not by its result: code that catches every error can turn the alarm into an answer
        r = ["hangs", ["v", "3 s"]]
    else:
        try:  # what it leaves behind: its object, whatever else it was given and changed, and the module's variables
            begin(None, 3)
            state, was = left(params, bytes.fromhex(c["blob"]), [change] if change else ())
            # what the caller can now change behind its back: an argument, a field of one or a variable of the module, handed out itself
            held = [*params.items(), *(("%s.%s" % (k, a), y) for k, x in params.items() for a, y in getattr(x, "__dict__", {}).items()), *((n, vars(at).get(k)) for n, (at, k, _) in data.items())]
            held += [("%s[%r]" % (n, k), y) for n, x in held if type(x) is dict for k, y in x.items()]
            alias = next((n for n, x in held for y in [v, *(v.values() if type(v) is dict else ())] if x is y and type(x) in (dict, list, set)), None)
            part.update("what it changes in `%s`" % k for k, t in things.items() if tree(vars(mods[i]).get(k)) != t)
            for name, (at, k, blob) in data.items():
                now = vars(at).get(k)
                if pickle.dumps(now, 4) != blob:
                    a, b = tree(pickle.loads(blob)), tree(now)
                    if a != b:
                        state[name], was[name] = b, a
                    if keep:
                        data[name] = at, k, pickle.dumps(now, 4)
                    else:
                        _put(at, k, blob)
            for k in {**env, **os.environ}:
                if env.get(k) != os.environ.get(k):
                    state["os.environ[%r]" % k], was["os.environ[%r]" % k] = tree(os.environ.get(k)), tree(env.get(k))
        except BaseException:
            part.add("what it leaves changed")
        finally:
            signal.alarm(0)
    os.environ.clear(); os.environ.update(env)
    faulthandler.cancel_dump_traceback_later()
    said = "".join([here(text.getvalue())] + ["%s: %s\n" % (w.category.__name__, here(str(w.message))) for w in warned])
    say(key="%d:%s" % (i, id_), r=r, state=state, was=was, alias=alias, awaited=awaited[0], said=_text(said) if len(said) > NODES else said, shown=shown, variant=change is not None, refused=refused, done=done,
        blocked=blocked[0], part=sorted(part), guess=change is not None and repr(change[1]) not in t["asked"])
for i, t in enumerate(spec["of"]):
    if spec["only"] is not None and not any(x.startswith("%d:" % i) for x in spec["only"]):
        continue
    try:
        mod = mods[i] = importlib.import_module(t["module"])
        fn = _by_code(mod, t["qual"].split(".")[-1], t["line"])
        if fn is None:
            raise LookupError("%s at line %d is replaced by something else when the file is imported" % (t["qual"], t["line"]))
        if outside([t["module"]]):
            raise ImportError(outside([t["module"]]))
    except BaseException as e:
        say(i=i, **{"import": "%s: %s" % (type(e).__name__, str(e)[:200])})
        continue
    first, defaults = _data(mod), fresh(fn.__defaults__)
    say(i=i, has=sorted(first))
    for _ in range(spec["times"]):
        budget, data = [MAXV], dict(first)
        for at, k, blob in first.values():
            _put(at, k, blob)
        fn.__defaults__ = fresh(defaults)
        for k, c in enumerate(t["calls"]):
            try:
                base = pickle.loads(bytes.fromhex(c["blob"]))
            except BaseException as e:
                say(i=i, lost="%s: %s" % (type(e).__name__, str(e)[:200]))
                continue
            for vid, change in [("r", None)] + _variants(c, base, t.get("named") or [], budget):
                id_ = "%d:%s" % (k, vid)
                if "%d:%s" % (i, id_) not in spec["dead"] and (spec["only"] is None or not change or "%d:%s" % (i, id_) in spec["only"]):
                    try:
                        _one(i, id_, t, c, fn, data, change, not change)
                    except Exception:
                        signal.alarm(0)
                        sys.stdout, sys.stderr = out, err
say(end=1)
'''


def _named(ctx, t, compared=False):
    """Literal values the function's new or old code names (strings, numbers, None); compared: only those in a comparison."""
    srcs = [D.source(ctx["root"], ref, t["fact"]["path"], t["qual"]) for ref in (None, ctx["base"])]
    vals = [v for s in srcs for v in D._named_values(D._dedent(s), compared) if isinstance(v, (str, int, float)) or v is None]
    return list(dict.fromkeys(vals))[:12]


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
        is_def = re.search(r"^\s*(async\s+)?def\b", "\n".join(before.split("\n")[old["start"] - 1:old["end"]]), re.M)
        out.append({"fact": f, "file": os.path.join(wt, f["path"]), "short": n["name"].rsplit(".", 1)[-1] if is_def else "<lambda>",
                    "start": old["start"], "end": old["end"], "module": C.module_name(ctx["root"], f["path"]), "qual": n.get("qual") or n["name"],
                    "decorators": (dec_old, dec_new),
                    # the replay calls the function body; a decorator that isn't known to be transparent may change
                    # what callers get, so the result speaks only for the body
                    "opaque": sorted({d for d in dec_old + dec_new if d not in TRANSPARENT})})
    return out


IMPORT = re.compile(r"(?m)^[ \t]*(?:from[ \t]+(\.{0,9})(\w[\w.]*|)[ \t]+import[ \t]+(\([^)]*\)|[^\n#;]+)|import[ \t]+([^\n#;]+))")


def _importers(wt, files):
    """({module: file}, {file: the files that import it}) of {file: text}. Importing a package's module runs the
    package's __init__ as well."""
    named, users = {C.module_name(wt, p): p for p in files}, {}
    for p, text in files.items():
        me = C.module_name(wt, p)
        here = (me if p.endswith("__init__.py") else me.rpartition(".")[0]).split(".")
        for dots, mod, what, plain in IMPORT.findall(text):
            top = ".".join((here[:len(here) - len(dots) + 1] if dots else []) + ([mod] if mod else []))
            got = [x.split()[0] for x in re.sub(r"[()]|#.*", "", what or plain).split(",") if x.split()]
            for x in got if plain else [top] + [top + "." + x for x in got]:
                for k in range(x.count(".") + 1):
                    if x.rsplit(".", k)[0] in named:
                        users.setdefault(named[x.rsplit(".", k)[0]], set()).add(p)
    return named, users


JS_IMPORT = re.compile(r"""\b(?:from|import|require|mock|requireActual|importActual)\s{0,99}(?:<[^>()]{0,999}>)?\(?\s{0,99}(['"`])([^'"`\n]{1,999})\1""")
JS_TYPES = re.compile(r"""\b(?:import|export)\s{1,99}type\s{0,99}(?:\{[^}]{0,9999}\}|\*|\w{1,99})\s{0,99}(?:as\s{1,99}\w{1,99}\s{0,99})?from\s{0,99}['"][^'"\n]*['"]""")  # gone when it runs
JS_EXT = re.compile(r"\.[cm]?[jt]sx?$")
JS_PAGE = re.compile(r"\.(vue|svelte|astro)$")  # no code of its own to run here, but what lies between a test and a module


def _js_importers(wt, texts):
    """{file: the files that import it} of the JavaScript and TypeScript files {path: text}: by relative path, folder (its
    index file), a tsconfig's `paths` and `baseUrl`, or the name of a package of this repository (its source, not what is built).
    An alias only the runner's config knows leads to the one file that ends the same."""
    at, names, users, own, known, ends = {JS_EXT.sub("", p): p for p in sorted(texts, reverse=True) if not p.endswith(".d.ts")}, [], {}, {}, "", {}
    for p in at:
        ends.setdefault(os.path.basename(p.removesuffix("/index")), []).append(p)
    for p in C.names(wt, "ls-files", "*package.json", "*tsconfig*.json", "*jsconfig.json", env=C.git_env()):
        here, text = os.path.dirname(p), C.read_text(os.path.join(wt, p)) or ""
        m = re.search(r'"baseUrl"\s*:\s*"([^"]*)"', text)  # a tsconfig can hold comments, so it isn't read as JSON
        for block in re.findall(r'"paths"\s*:\s*\{([^}]*)\}', text):
            names += [(here, k, [os.path.join(here, m.group(1) if m else "", x) for x in re.findall(r'"([^"]+)"', to)])
                      for k, to in re.findall(r'"([^"]+)"\s*:\s*\[([^\]]*)\]', block)]
        names += [(here, "*", [os.path.join(here, m.group(1), "*")])] if m else []
        name = _json(text) if p.endswith("package.json") else None
        known += text if name else ""
        if isinstance(name, dict) and isinstance(name.get("name"), str):
            own[name["name"]] = here
    scoped = functools.lru_cache(maxsize=None)(lambda d: [n for n in names if (d + "/").startswith(n[0] and n[0] + "/")])
    names.sort(key=lambda n: (-len(n[0]), "*" in n[1], -len(n[1])))  # the nearest tsconfig, then the longest name

    def file(path):
        path = os.path.normpath(path.lstrip("/"))
        return next((at[x] for x in (path, JS_EXT.sub("", path), path + "/index") if x in at), None)

    @functools.lru_cache(maxsize=None)
    def named(folder, spec):
        """The file an import that isn't a path means in this folder, or None."""
        name = "/".join(spec.split("/")[:2 if spec[0] == "@" else 1])
        rest = spec[len(name) + 1:]
        got = next(filter(None, (file(x.replace("*", spec[len(k) - 1:])) for _top, k, to in scoped(folder) if (
            spec.startswith(k[:-1]) if k.endswith("*") else spec == k) for x in to)), None)
        if got or name in own:
            return got or next(filter(None, (file(os.path.join(own[name], d, rest or "index")) for d in ("src", ""))), None)
        rest = JS_EXT.sub("", spec.partition("/")[2])
        like = [x for x in ends.get(os.path.basename(rest), ()) if ("/" + x.removesuffix("/index")).endswith("/" + rest)] if rest and '"%s"' % name not in known else []
        return at[like[0]] if len(like) == 1 else None
    for p, text in texts.items():
        for spec in {m[1] for m in JS_IMPORT.findall(JS_TYPES.sub("", text))}:
            got = file(os.path.join(os.path.dirname(p), spec)) if spec[0] == "." else named(os.path.dirname(p), spec)
            if got:
                users.setdefault(got, set()).add(p)
    return users


def _js_tests_for(wt, code):
    """_tests_for, for JavaScript and TypeScript: the test beside each file and named like it, then the nearest by imports."""
    texts = {p: C.read_text(os.path.join(wt, p)) or "" for p in C.names(wt, "ls-files", env=C.git_env()) if JS_EXT.search(p) or JS_PAGE.search(p)}
    users, turns, stem = _js_importers(wt, texts), [], lambda p: os.path.basename(p).split(".")[0]
    for p in code:
        away, here = _reach(p, {p: p}, users, JS_TEST), os.path.dirname(p)
        beside = lambda t: stem(t) == stem(p) and re.sub(r"(^|/)__tests__$", "", os.path.dirname(t)) == here
        turns.append(sorted((not beside(t), away.get(t, 0), stem(t) != stem(p), -len(os.path.commonpath([t, p])), t) for t in texts
                            if JS_TEST.search(t) and (t in away or beside(t)) and re.search(r"\b(it|test|describe)\b", texts[t])))
    return list(dict.fromkeys(row[-1] for turn in itertools.zip_longest(*turns) for row in turn if row))


def _reach(module, named, users, test=TEST):
    """{file: how many imports away} for the files that import this module, through others too: `from .more import *` in
    the package's __init__."""
    away = {named[module]: 0} if module in named else {}
    queue = list(away)
    for p in queue:
        for u in sorted(users.get(p, ())) if away[p] == 0 or not test.search(p) else ():
            if u not in away:
                away[u] = away[p] + 1
                queue.append(u)
    return away


def _tests_for(wt, targets):
    """(the test files to run, those left out by the limit). For each changed module: the ones that name it and import it,
    directly or through others, else the nearest that import it, else the ones that name it or a changed function of it
    (long names only: `read` or `len` appear everywhere). The modules take turns, so that one with many tests doesn't push
    out another's only one."""
    by = {}
    is_test = re.compile(r"^\s*(async\s+def|def|class)\s+\w*test", re.M | re.I)
    named = re.compile(r"(^test_.*|_test)\.py$")  # what pytest collects by itself
    for t in targets:
        by.setdefault(t["module"], set()).add(t["short"])
    texts, every = {}, {}
    for dp, dn, fn in os.walk(wt):
        dn[:] = [d for d in dn if not d.startswith(".") and d not in ("node_modules", "build", "dist")]
        for name in fn:
            rel = os.path.relpath(os.path.join(dp, name), wt)
            text = every[rel] = (C.read_text(os.path.join(dp, name)) or "") if name.endswith(".py") else ""
            if name.endswith(".py") and TEST.search(rel) and name != "conftest.py":
                if not named.search(name) and not is_test.search(text):  # a script there would run when it is imported
                    continue
                texts[rel] = text, set(re.findall(r"\w+", " ".join(re.findall(r"^\s*(?:from|import)\s.*", text, re.M))))
    turns, graph = [], _importers(wt, {p: t for p, t in every.items() if t})
    for module, names in by.items():
        mod = module.rsplit(".", 1)[-1]
        names = {n for n in names if len(n) >= 6}
        count = lambda text, words: sum(text.count(n) for n in words)
        rank = lambda rel, words: (not is_test.search(texts[rel][0]),  # helpers last
                                   re.sub(r"^tests?_|_tests?$", "", os.path.basename(rel)[:-3]) != mod,  # test_utils.py first
                                   -count(texts[rel][0], words), rel)
        first = [rank(rel, names | {mod}) for rel, (text, said) in texts.items() if mod in said and mod != "__init__"]
        away = _reach(module, *graph)
        near = [(away[r[-1]],) + r for r in first if r[-1] in away]  # a test of another `utils` says nothing about this one
        behind = [(away[rel],) + rank(rel, names | {mod}) for rel in texts if rel in away and rel not in {r[-1] for r in near}]
        turns.append(sorted(near) + sorted(behind) or sorted(first or [
            rank(rel, names) for rel, (text, _) in texts.items() if any(re.search(r"\b%s\b" % re.escape(n), text) for n in names)]))
    order = list(dict.fromkeys(row[-1] for turn in itertools.zip_longest(*turns) for row in turn if row))
    return order[:MAX_TEST_FILES], order[MAX_TEST_FILES:]


def _sh(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, capture_output=True, text=True, env=C.git_env())


def _tests_from(wt, base, rev):
    """Replace the base checkout's tests with another revision's (the evaluation's guard against leaks)."""
    changed = C.names(wt, "diff", "--name-only", base, rev, env=C.git_env())
    for p in [p for p in changed if TEST.search(p)]:
        if _sh(wt, "cat-file", "-e", "%s:%s" % (rev, p)).returncode == 0:
            _sh(wt, "checkout", rev, "--", p)
        elif os.path.exists(os.path.join(wt, p)):
            os.remove(os.path.join(wt, p))


def _run(cwd, script, files, args, timeout, python, extra=None, part=False):
    """(out.json's text or None, why not) of one of Witness's scripts, given `files` by name and then args. `part`: what is there when the time is up will do."""
    cwd = twin(cwd)
    with SB.Box(dict(files, **{"main.py": script})) as b:
        try:
            code, out, err = b.run([python, os.path.join(b.inp, "main.py")] + [os.path.join(b.inp, f) for f in files] +
                                   [os.path.join(b.out, "out.json")] + args, cwd, timeout,
                                   extra=dict({"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"}, **(extra or {})))
        except SB.OutOfTime:
            if not part:
                raise
            return b.took("out.json"), D.NO_TIME, ""
        return b.took("out.json"), "timed out" if code is None else err or out, out + err


def _replay(cwd, spec, python, now, only=None, times=1, seed=0):
    """({"function:call": [each time's result]}, {function: why it can't be loaded or its input can't}), or None. only: the calls wanted.
    When the time was up, "cut" stands among the second."""
    cut = []
    def go(dead):
        got, why, said = _run(cwd, REPLAYER, {"spec.json": json.dumps({"of": spec, "only": only, "times": times, "dead": dead})}, [], REPLAY_TIMEOUT,
                              python, {"WITNESS_NOW": str(now), "PYTHONHASHSEED": str(seed)}, True)
        cut.append(why == D.NO_TIME)
        _replay.err = why[-300:]
        return got, why if why in ("timed out", D.NO_TIME) else said
    got, other, ended = D.rows(go)
    if not got and not ended and not any(cut):
        return None
    blank = {"state": {}, "was": {}, "shown": "", "variant": False, "guess": False, "refused": False, "done": True, "blocked": False}
    can = {"cut": {}} if any(cut) else {}
    for x in other:
        can[x.get("i")] = dict(x, **can.get(x.get("i"), {}))
    return {k: [dict(blank, **r) for r in rs] for k, rs in got.items() if isinstance(k, str)}, can


def _json(text):
    try:
        return json.loads(text) if text else None
    except ValueError:  # not what the harness writes: the code under review wrote it
        return None


def _overlay(ctx, wt):
    """A copy of the base checkout with this change's code files laid over it (old tests, new code), inside the
    sandbox's scratch folder. Returns its path; the caller removes its parent."""
    root = ctx["root"]
    mixed = tempfile.mkdtemp(prefix="witness-mixed-", dir=SB.scratch())
    dst = os.path.join(mixed, "w")
    T.copy(wt, dst, T.GIT)
    _lay(root, dst, [p for p in _changed(root, ctx["base"]) if p.endswith(".py") and not TEST.search(p)
                     and not INSTRUMENT.search(p)])
    return dst


# what decides which tests run and whether they can fail. These come from the base branch in every run of the base's
# tests: a pull request's conftest.py can turn each failure into a pass
INSTRUMENT = re.compile(
    r"(^|/)(conftest|sitecustomize|usercustomize|pytest|pluggy)\.py$|(^|/)_?pytest/|"
    r"(^|/)(pytest\.ini|tox\.ini|setup\.cfg|pyproject\.toml|package\.json)$|(^|/)\.mocharc|"
    r"(^|/)(vite|vitest|jest|babel)\.(config|workspace|setup)[\w.]*$|(^|/)setupTests\.\w+$|(^|/)(tests?|__mocks__)/")


def _changed(root, base):
    """The paths this change touches, new files git doesn't track yet included, and the old name of one it renames: left in
    place, the old tests would pass on the old code."""
    return list(dict.fromkeys(C.names(root, "diff", "--name-only", "--no-renames", base, env=C.git_env()) +
                              C.names(root, "ls-files", "--others", "--exclude-standard", env=C.git_env())))


def instruments(root, base):
    """The test setup this change touches: config, plugins and helpers, not the test files themselves."""
    named = set()
    for p in C.names(root, "ls-tree", "-r", "--name-only", base):
        if re.search(r"(^|/)(vite|vitest|jest)\.(config|workspace)\.\w+$", p):  # the setup files a config names
            for m in re.finditer(r"(?:setupFiles\w*|globalSetup)\s*:\s*(\[[^\]]*\]|['\"][^'\"]+['\"])",
                                 C._show(root, "%s:%s" % (base, p)) or ""):
                named |= {os.path.normpath(os.path.join(os.path.dirname(p), x.replace("<rootDir>/", "")))
                          for x in re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))}
    a_test = lambda p: JS_TEST.search(p) or re.search(r"(^|/)test_[^/]*\.py$|_test\.py$", p)
    return [p for p in _changed(root, base) if (p in named or INSTRUMENT.search(p)) and not a_test(p)]


def _lay(root, dst, paths):
    """Put this change's version of these files over the copy at dst (a file it deletes goes away there too). What the code may not
    read where it stands isn't copied either: a name of the pull request can stand for another file."""
    top = os.path.realpath(root)
    shut = set(SB.local_secrets(top))
    for p in paths:
        real = os.path.realpath(os.path.join(root, p))
        try:
            if real in shut or not real.startswith(top + os.sep) or ".git" in real[len(top):].split(os.sep):
                raise OSError
            with open(os.path.join(root, p), "rb") as fh:
                data, mode = fh.read(), os.fstat(fh.fileno()).st_mode & 0o777
        except OSError:  # deleted, or a link that leaves the repository: not copied
            data, mode = None, 0
        T.put(dst, p, data, mode)


def head_copy(root, leave=()):
    """A copy of this change's checkout to put a test in: the checkout is the user's own and is never written to."""
    # what cargo, Maven, Gradle and .NET left in the checkout (often gigabytes): both sides compile their own. Another `build` can hold code that is needed
    marks = {"target": ("Cargo.toml", "pom.xml"), "build": ("build.gradle", "build.gradle.kts"), "bin": ("*.csproj",), "obj": ("*.csproj",)}
    made = lambda d: any(glob.glob(os.path.join(glob.escape(os.path.join(root, os.path.dirname(d))), x)) for x in marks[os.path.basename(d)])
    leave = [*leave, *(d for d in (x.rstrip("/") for x in C.names(root, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "--", *(y for m in marks for y in ("**/%s/" % m, m + "/")),
                                                                 may_fail=True) if x.endswith("/")) if os.path.basename(d) in marks and made(d))]
    dst = T.copy(root, os.path.join(tempfile.mkdtemp(prefix="witness-head-", dir=SB.scratch()), C.folder(root)), leave=leave)
    link_modules(root, dst)
    for d, dirs, _ in os.walk(root):  # the installed packages it left: committed ones, or all where nothing keeps a run out of this checkout
        if "node_modules" in dirs and os.path.isdir(os.path.join(dst, os.path.relpath(d, root))) and not os.path.lexists(os.path.join(dst, os.path.relpath(d, root), "node_modules")):
            os.symlink(os.path.join(d, "node_modules"), os.path.join(dst, os.path.relpath(d, root), "node_modules"))
        dirs[:] = [x for x in dirs if x not in T.SKIP and not os.path.islink(os.path.join(d, x))]
    if not os.path.lexists(os.path.join(dst, ".git")):  # as in the old side's checkout: a test that looks for the top of the project finds it
        T.put(dst, ".git", "gitdir: gone\n")
    SB.ALSO[dst] = [root]  # what those packages link to
    return dst


@functools.lru_cache(maxsize=None)
def twin(d):
    """The folder to run d's code in: d, or a copy without the credential files that are yours alone and without what git ignores (a
    generated file, notes). The base branch's checkout never had them, so what they do would look like something the change did."""
    if os.path.realpath(d) in C.OLD:
        return d
    extra = [p for p in C.names(d, "ls-files", "--others", "--ignored", "--exclude-standard", may_fail=True)
             if not set(p.split("/")) & {*T.SKIP, "__pycache__", "site-packages"} and not p.endswith((".so", ".pyd"))] if os.path.lexists(os.path.join(d, ".git")) else []
    if not extra and not SB.local_secrets(os.path.realpath(d)):
        return d
    dst = head_copy(d, extra)
    C._version_files(d, dst)
    return dst


def clean_copy(ctx):
    """head_copy with the base branch's test setup, or None when the change doesn't touch the setup."""
    root, base = ctx["root"], ctx["base"]
    touched = instruments(root, base)
    if not touched:
        return None
    dst = head_copy(root)
    for p in touched:
        kind = C.git(root, "ls-tree", base, "--", ":(literal)" + p)[:6]
        T.put(dst, p, C.blob(root, "%s:%s" % (base, p)) if kind in ("100644", "100755") else None,
              0o755 if kind == "100755" else 0o644)
    return dst


def _stale_why(n):
    return "on this change's code the tests pass other inputs than the %s recorded on the old code" % ("one" if n == 1 else n)


def _defaults(ctx, t):
    """({parameter: its default's text} of the old version, of the new): those that aren't the same in both, or stand for themselves. A call that leaves one out is
    recorded without it, so that each version uses its own."""
    both = []
    for ref in (ctx["base"], None):
        try:
            a = ast.parse(D._dedent(D.source(ctx["root"], ref, t["fact"]["path"], t["qual"]))).body[0].args
            both.append({x.arg: ast.unparse(v) for x, v in [*zip((a.posonlyargs + a.args)[::-1], a.defaults[::-1]), *zip(a.kwonlyargs, a.kw_defaults)] if v})
        except (SyntaxError, AttributeError, IndexError):
            return {}, {}
    named = lambda v: v.isidentifier() and v not in ("None", "True", "False")  # a marker like `MISSING`: saved and loaded, it is another one
    return tuple({k: v for k, v in one.items() if other.get(k) != v or named(v)} for one, other in (both, both[::-1]))


def _new_inputs(ctx, wt, targets, tests, python, limit, done):
    """({target index: set of input hashes}, whether the time ran out before the tests ended, the tests that fail there): the inputs each changed function receives when the same tests run on
    the NEW code, or (None, why, ()) when that run couldn't be recorded. An input recorded on the old code is evidence about
    the new code only if the new code's callers still produce it: an object built by the old constructor, or by a
    helper this change rewrote, can hold a state that no longer exists (a field the change added, a value whose
    unit it changed), and feeding it to the new function shows an error no caller can hit."""
    dst = None
    try:
        dst = _overlay(ctx, wt)
        g = ctx["g"]
        spec = json.dumps([{"file": os.path.join(dst, t["fact"]["path"]), "short": t["short"],
                            "start": g.nodes[t["fact"]["id"]]["line"], "end": g.nodes[t["fact"]["id"]]["end"], "defaults": _defaults(ctx, t)[1], "word": _word(t)}
                           for t in targets])
        got, why, _ = _run(dst, RECORDER, {"targets.json": spec}, tests, limit + 30, python,
                           extra={"WITNESS_REC_HASHES": "1", "WITNESS_REC_LIMIT": str(limit), "WITNESS_REC_TESTS": str(done)})
        if why == "timed out":
            return None, "its tests did not finish on this change's code", ()
        got = _json(got)
        stopped = bool(got.pop("stopped", False))
        got.pop("lost", None), got.pop("ran", None), got.pop("came", None), got.pop("done", None)
        failed = set(got.pop("failed", None) or ())
        return {int(k): set(v) for k, v in got.items()}, stopped, failed
    except (OSError, ValueError, AttributeError, TypeError):
        return None, "its tests could not be recorded on this change's code", ()
    finally:
        if dst:
            shutil.rmtree(os.path.dirname(dst), ignore_errors=True)


def _word(t):
    """What a test that is about this function says: its name, or its class's for `__init__` and the like."""
    return t["qual"].split(".")[-2] if t["short"].startswith("__") and "." in t["qual"] else t["short"]


def _until(res, gave=None):
    """A result whose generator was read only as far as the test read it."""
    r, seen = res["r"], (gave or res)["r"][1]
    if r[0] == "returns" and r[1][:2] == seen[:2] == ["s", "generator"]:
        res = dict(res, r=[r[0], r[1][:2] + [r[1][2][:len(seen[2])]]])
    return res


def _pair(where, x, z):
    """(["returns", its text], the same of the new version): at the place where they differ, cut around it."""
    if not where:
        a, b = V.text(x["r"]), V.text(z["r"])
    elif where == "said":
        a, b = (["prints", r["said"].strip()] for r in (x, z))
    else:
        a, b = (["leaves", "`%s` as %s" % (where, V.show(r["state"].get(where) or o["was"][where]))] for r, o in ((x, z), (z, x)))
    a[1], b[1] = V.window(a[1], b[1])
    return a, b


def _example(call, where, x, z):
    """(call, old, new, what the old one left behind, what the new one did)."""
    a, b = _pair(where, x, z)
    if a[0] in ("leaves", "prints"):
        return call, V.text(x["r"]), V.text(z["r"]), a[1][:200], b[1][:200]
    return call, a, b, "", ""


# why a recorded call says nothing
BARRED = "it writes files, starts programs or uses the network, which Witness blocks"
DIED = "it ended in an error that something it calls raised, on both versions"
VARIES = "its results differ from run to run, so they can't be compared"
CLOCKED = "its tests set the clock, so replaying their calls at today's date shows nothing"
UNSEEN = "what an async generator gave the tests can't be read, so a replay has nothing to be checked against"
SETUP = "its result depends on the test's setup, which a replay doesn't have"
UNTAKEN = "one version can't take the calls its tests make"
ENDLESS = "the old version doesn't finish"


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
    own = tempfile.mkdtemp(prefix="witness-record-")
    wt = os.path.join(own, C.folder(root))  # code can use its folder's name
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
        tests, _ = _tests_for(wt, targets)
        if not targets or not tests:
            notes.append("replay: no tests touch the changed functions")
            return found, notes
        spec = json.dumps([dict({k: t[k] for k in ("file", "short", "start", "end")}, defaults=_defaults(ctx, t)[0], word=_word(t)) for t in targets])
        limit = round(min(RECORD_LIMIT, max(3, 0.35 * SB.left(9999))))  # the rest is for the same on the new code, and for running the calls again
        got, why, said = _run(wt, RECORDER, {"targets.json": spec}, tests, limit + 30, python, {"WITNESS_REC_LIMIT": str(limit)})
        calls, why = _json(got), _reason(why)
        if not isinstance(calls, dict):
            notes.append("replay: recording failed (%s)" % why)
            for t in targets:
                log(t, "not run", "recording the tests failed: %s" % why)
            return found, notes
        lost, stopped, (ran, broken) = calls.pop("lost", None) or {}, calls.pop("stopped", False), calls.pop("ran", None) or (1, 0)
        came, done = calls.pop("came", None) or {}, calls.pop("done", 0)
        uncalled = lambda t: ("not run", next(iter(lost[str(targets.index(t))]))) if str(targets.index(t)) in lost else (
            "not reached", "no test called it" + (" in the first %d s" % limit if stopped else "")) if not broken else (
            "not run", "no test that could run called it, and %d test file%s could not be loaded" % (broken, "" if broken == 1 else "s"))
        calls.pop("failed", None)
        # keep only the inputs the new code's own run of these tests still produces, and plain values of a test that fails there: what it
        # would have passed after its first failing check says no less
        new_in, cut, failed = _new_inputs(ctx, wt, targets, tests, python, limit, done + bool(stopped)) if any(  # the one that was cut short too
            calls.values()) else ({}, False, ())
        why_none = lambda n: cut if new_in is None else ("the new code's tests did not pass it the same inputs in the first %d s, so there is nothing "
                              "to compare" % limit) if cut else _stale_why(n)
        stale, alone = {}, {}
        for i, t in enumerate(targets):
            got = calls.get(str(i), [])
            for c in got:
                c["again"] = new_in is not None and c["hash"] in new_in.get(i, ())
            keep = [c for c in got if new_in is not None and (c["again"] or c["plain"] and c["test"] in failed)]
            if got and not keep:
                stale[i] = len(got)
            if len(got) > len(keep):
                lost.setdefault(str(i), {})["it wasn't seen when the tests ran on this change's code"] = len(got) - len(keep)
            alone[i] = "; %d of the %d calls the tests make" % (len(got), came[str(i)]) if len(got) >= MAX_CALLS // 2 and came.get(str(i), 0) > MAX_CALLS else ""
            calls[str(i)] = keep
        if new_in is None:
            notes.append("replay: the tests could not be recorded on the new code, so inputs recorded on the old code "
                         "were not replayed")
        spec = [{"module": t["module"], "qual": t["qual"], "line": t["start"], "calls": calls.get(str(i), []),
                 "named": _named(ctx, t), "asked": list(map(repr, _named(ctx, t, True)))} for i, t in enumerate(targets)]
        if not any(s["calls"] for s in spec):
            tail = [x for x in said.strip().splitlines() if x.strip()][-1:]
            if not ran and not stopped:
                notes.append("replay: the tests could not run here (%s)" % _reason(said))
                for t in targets:
                    log(t, "not run", "the tests could not run: %s" % _reason(said))
            elif stale:
                for i, t in enumerate(targets):
                    log(t, *(("not run", why_none(stale[i])) if i in stale else uncalled(t)))
                notes.append("replay: none of the inputs recorded on the old code was seen on the new code%s; none replayed" % (
                    " in the first %d s" % limit if cut else ""))
            else:
                for t in targets:
                    log(t, *uncalled(t))
                notes.append("replay: no call to the changed functions was recorded%s" % (
                    " (the test run ended with: %s)" % tail[0][:160] if tail else ""))
            return found, notes
        head_spec = [dict(s, line=ctx["g"].nodes[t["fact"]["id"]]["line"]) for s, t in zip(spec, targets)]
        now, sides = int(time.time()), ((wt, spec), (root, head_spec))
        runs = D.side_by_side([lambda x=x: _replay(*x, python, now) for x in sides * 2])
        if not all(runs):
            notes.append("replay: a replay run failed: %s" % getattr(_replay, "err", ""))
            for t in targets:
                log(t, "not run", "replaying its calls failed")
            return found, notes
        (old, cant_old), (new, cant_new) = runs[:2]

        def each(n, k):
            """What one version gave for a call, every time. A variable the other version doesn't have is this one's own affair."""
            other = runs[1 - n][1].get(int(k.split(":")[0])) or {}
            mine = set((runs[n][1].get(int(k.split(":")[0])) or {}).get("has") or ()) - set(other.get("has") or ())
            return [dict(r, state={v: x for v, x in r["state"].items() if v not in mine}) for run in runs[n::2] for r in run[0].get(k) or []]
        luck = {str(i) for i, t in enumerate(targets) if D.CHANCE.search((C.read_text(t["file"]) or "") + "\n".join(C._lines(root, t["fact"]["path"])))}
        doubt = {k for k in old if k in new and (k.split(":")[0] in luck or V.compare(each(0, k)[0], each(1, k)[0])[0] >= V.FORM)}
        if doubt:  # chance can give the same twice: each version runs again, in another order of its sets, before anything is reported
            slow = any(r[0]["r"][0] in ("hangs", "ends") for side in (old, new) for k, r in side.items() if k in doubt)
            runs += [r or ({}, {}) for r in D.side_by_side([lambda x=x, n=n: _replay(*x, python, now, sorted(doubt), 1 if slow else 3, n) for n in (1, 2) for x in sides])]
        for i, (t, s) in enumerate(zip(targets, spec)):
            a, h = cant_old.get(i) or {}, cant_new.get(i) or {}
            if "import" in a or "import" in h:
                notes.append("replay: %s: %s" % (t["qual"], a.get("import") or h.get("import")))
                # ran on the base, not on this change (and not because this machine kept the run from reading its files)
                if "import" in h and "import" not in a and not re.match("PermissionError|.*" + SB.APART, h["import"]):
                    log(t, "regressed", h["import"][:200])
                else:
                    log(t, "not run", (a.get("import") or h.get("import"))[:160])
                continue
            if not s["calls"] and i in stale:
                log(t, "not run", why_none(stale[i]))
                continue
            if not s["calls"]:
                log(t, *uncalled(t))
                continue
            if t["decorators"][0] != t["decorators"][1]:
                log(t, "not run", "its decorators changed (%s -> %s), so comparing the bodies says nothing about what "
                    "callers get" % (", ".join("@" + d for d in t["decorators"][0]) or "none",
                                     ", ".join("@" + d for d in t["decorators"][1]) or "none"))
                continue
            notes.append("replay: %s: %d recorded calls" % (t["qual"], len(s["calls"])))
            differs, compared, gone, part, unseen, dropped = [], 0, set(), set(), True, collections.Counter(lost.get(str(i)))
            if any("cut" in r[1] for r in runs[:2]):  # what was done by then counts
                dropped[D.NO_TIME] += len(s["calls"]) - len({k for k in old if k in new and k.startswith("%d:" % i) and not old[k][0]["variant"]})
                ctx.setdefault("late", []).append("the recorded inputs")  # (said once)
            head = D.source(root, None, t["fact"]["path"], t["qual"])
            for k in sorted((k for k in old if k in new and k.startswith("%d:" % i)), key=lambda k: old[k][0]["variant"]):
                olds, news = each(0, k), each(1, k)
                call = k.split(":")[1]
                x, z, c, real = olds[0], news[0], s["calls"][int(call)], not olds[0]["variant"]
                got, barred = D.verdict(olds, news, head), x["blocked"] or z["blocked"]
                why = UNTAKEN if x["refused"] or z["refused"] else ENDLESS if x["r"][0] in ("hangs", "ends") else VARIES if got is None else CLOCKED if c["clock"] else UNSEEN if c["agen"] else ""
                if why:
                    dropped[why] += real
                    gone.update([call] if why == VARIES else ())
                    continue
                (level, form, where, was, now_), seen = got, c.get("gave")
                if real and not barred and seen:  # what the test itself saw: without its setup, both versions can agree on something else
                    kept = {n: v for n, v in was["state"].items() if n in {*c["names"], c["star"], c["kw"]}}
                    if V.compare(_until(seen), dict(_until(was, seen), state=kept), loose=True)[0] == V.REAL:
                        dropped[VARIES if str(i) in luck else SETUP] += 1
                        gone.add(call)
                        continue
                if call in gone:  # and a variant of such a call says no more
                    continue
                if real and level < V.FORM and (barred or not (x["done"] and z["done"] or seen and seen["r"][1] != ["?"])):
                    dropped[BARRED if barred else DIED] += 1  # the same end, but not the function's own result, nor what the test saw
                elif real:
                    compared += 1  # only recorded inputs count as agreement; an edge-case variant is our own guess
                    part.update(x["part"], z["part"], [form] if level == V.HIDDEN else (), V.unsteady(was, now_))
                    unseen = unseen and was["r"] == ["returns", ["v", "None"]] and not was.get("said") and all(
                        n.split(".")[-1][:1] == "_" or V.show(v) == V.show(was["was"][n]) for n, v in was["state"].items())
                if level >= V.FORM and min(len(olds), len(news)) >= 3:
                    differs.append((level, form, where, was, now_))
                elif level >= V.FORM and real:  # its other runs failed or had no time: that is neither a difference nor "the same"
                    compared -= 1
                    dropped[D.NO_TIME if any("cut" in r[1] for r in runs) else VARIES] += 1
            if dropped[VARIES]:  # where chance has a part, one more value that differs may be its doing
                differs = [d for d in differs if d[3]["r"][0] != d[4]["r"][0]]
            if D.CLOCK.search(D.source(root, base, t["fact"]["path"], t["qual"]) + head):
                part.add(D.OTHER_TIMES)
            hidden_only = compared and unseen and any(p.startswith(("the private", "the new")) for p in part)
            if unseen and compared and not part:
                part.add("what it does beyond giving nothing back")
            # evidence for the other side: old and new agreed on every input both ran
            if not differs:
                if not compared and (gone or dropped[CLOCKED]) and not dropped[BARRED]:  # what the other check found without the test's setup says nothing either
                    ctx.setdefault("unsure", {})[t["fact"]["id"]] = t["fact"]["path"], t["qual"]
                missed, total = ["%d input%s: %s" % (n, "s" * (n > 1), w) for w, n in dropped.items() if n], compared + sum(dropped.values())
                if compared and part <= {D.OTHER_TIMES} and not t["opaque"]:
                    ctx.setdefault("agreed", []).append({"path": t["fact"]["path"], "name": t["fact"]["name"], "inputs": compared, "of": total, "not_run": missed})
                part.update(missed)
                log(t, "same" if compared and not hidden_only else "not run", ("%s%d input%s its tests use" % ("%d of " % compared if missed else "", total, "s" * (total > 1)) + (", too few to say much" if compared < 5 else "") + alone[i]
                    + ("; body only, decorators not applied (%s)" % ", ".join("@" + d for d in t["opaque"])
                       if t["opaque"] else "") + D.in_part(part))
                    if compared and not hidden_only else "all that differs is what a caller doesn't see: %s" % ", ".join(sorted(part)[:3]) if hidden_only else
                    next((w for w in (BARRED, DIED, VARIES, CLOCKED, UNSEEN, SETUP, UNTAKEN, ENDLESS, D.NO_TIME) if dropped[w]), "") or (
                    "its tests' own objects can't be loaded again (%s)" % (a or h)["lost"][:80] if "lost" in {**a, **h} else
                    "no recorded input ran on both versions"))
                continue
            log(t, "differs", ("%d input%s its tests use" % (compared, "" if compared == 1 else "s") if compared else "a variant of an input its tests use") + alone[i] + D.in_part(
                part | {"%d input%s: %s" % (n, "s" * (n > 1), w) for w, n in dropped.items() if n}))
            # another value before another form of the same; a recorded input beats a variant of one; an input the old code handled beats one it rejected
            differs.sort(key=lambda d: (-d[0], d[3]["variant"], d[3]["blocked"] or d[4]["blocked"], d[3]["r"][0] == "raises"))
            how = lambda x: ("recorded while running `%s`" if not x["variant"] else
                             "a variant of a call recorded while running `%s` (one argument changed to an edge case)") % (
                x["test"] or "the tests") + (
                "" if not t["opaque"] else "; decorators not applied (%s), so this is the body of `%s`, not necessarily what callers get" % (
                    ", ".join("@" + d for d in t["opaque"]), t["short"]))
            text = lambda x: "%s(%s)" % (t["qual"], x["shown"])
            for d in differs:
                d[3]["test"] = s["calls"][int(d[3]["key"].split(":")[1])]["test"]
            first = {}
            for d in differs:  # two tests can make the same call
                first.setdefault(text(d[3]), d)
            differs = list(first.values())
            level, form, where, x, z = differs[0]
            before, after = _pair(where, x, z)
            found.append({"fn": t["fact"], "call": text(x), "before": before, "minor": form if level == V.FORM else "",
                          "after": after, "how": how(x), "tried": sum(k.startswith("%d:" % i) for k in new), "by": "replay",
                          "variant": x["guess"], "blocked": x["blocked"] or z["blocked"], "differing": len(differs),
                          "of": {text(x): {"how": how(x), "via": None, "variant": x["guess"]} for _, _, _, x, _ in differs[:EXAMPLES]},
                          "examples": [_example(text(x), where, x, z) for _, _, where, x, z in differs[:EXAMPLES]]})
        return found, notes
    except SB.OutOfTime:  # said for each function: silence reads as "nothing to see"
        ctx.setdefault("late", []).append("the recorded inputs")
        for t in targets:
            log(t, "not run", "the time was up before its calls were compared")
        return found, notes
    finally:
        C.worktree_remove(root, wt)
        shutil.rmtree(own, ignore_errors=True)


def both(ctx, more, seen):
    """The findings of this check (more) and of diffexec's (seen), one for each function. Where the tests' setup decides what a function
    gives, a call made without it says nothing, whichever check made it."""
    unsure, led, key = ctx.get("unsure") or {}, ctx.get("ledger") or [], lambda e: (e["path"], e["name"])
    told = {key(e) for e in led if "recorded" in e["by"] and e["outcome"] in ("same", "differs")}  # these runs saw more than what a call returns
    ctx["ledger"] = [e for e in led if "recorded" in e["by"] or key(e) not in unsure.values() and (key(e) not in told or e["outcome"] == "differs")]
    return D.together(more, [d for d in seen if d["fn"]["id"] not in unsure])


OLD_TESTS_TIMEOUT = 300
JS_TIMEOUT = 90


# `python -m pytest`, but pytest is imported before the checkout is on the path: a pytest.py in it would replace pytest
PYTEST = "import os, sys; sys.path.pop(0)\n" + GET_PYTEST + SB.IMPORTS + NO_COVERAGE + """
code = pytest.main(sys.argv[1:], plugins=[NoCoverage()])
print(outside() or "")
sys.exit(code)
"""


def barred(text):
    """An error's text with paths as the project has them, and why it happened when it was the sandbox that refused."""
    text = re.sub(r"(/[^\s'\"]*)?/witness-(head|base|mixed|oldtests)-\w+(-\w+)?/((w|theirs|head)/)?", "", text)
    return text + (" (Witness runs tests without network, and lets them write only to their temporary folder)"
                   if re.search(r"\b(EPERM|EROFS|EACCES)\b|\bENOENT\b.*\bmkdir\b", text) else "")


def _reason(text):
    """The line of a failed run's output that says why: the last error it names, else its last line."""
    lines = [x.strip() for x in str(text or "").splitlines() if x.strip() and "Exception ignored" not in x]
    said = [re.sub(r"^E\s+", "", x) for x in lines if re.match(r"(E\s+)?[\w.]*(Error|Exception)\b", x)]
    return barred((said or lines or ["no output"])[-1][:400])[:300]


# what each test did, from pytest itself: its printed lines can't be read back safely (a test's name can hold spaces)
RESULTS = PYTEST.replace("plugins=[", "plugins=[Results(), ").replace("\ncode =", '''
class Results:
    def __init__(self):
        self.cwd = _os.path.realpath(_os.getcwd())
        self.fh, self.dumps = open(_os.path.join(_os.environ["TMPDIR"], "results"), "w"), _json.dumps
    def pytest_configure(self, config):
        top = str(getattr(config, "rootpath", None) or config.rootdir)  # a pytest.ini in a subfolder moves it
        self.say(self.cwd, top, _os.path.realpath(top))  # paths are worked out outside: a test can replace os.path
    def say(self, *row):
        self.fh.write(self.dumps(row) + "\\n")
        self.fh.flush()
    def pytest_runtest_logreport(self, report):
        self.told(report, report.when)
    def pytest_collectreport(self, report):
        if report.outcome == "failed":
            self.told(report, "collect")
    def told(self, report, when):
        rep, at = report.longrepr, []
        for e in getattr(getattr(rep, "reprtraceback", None), "reprentries", None) or []:
            loc = getattr(e, "reprfileloc", None)
            at += [(str(loc.path), loc.lineno, str(loc.message))] if loc else []
        said = str(getattr(getattr(rep, "reprcrash", None), "message", None) or rep or "")
        self.say(report.nodeid, when, "xfail" if hasattr(report, "wasxfail") and report.outcome != "failed" else report.outcome,
                 said[-4000:] if when == "collect" else said[:2000], at)
    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self):
        self.say("the end")
code =''', 1)


def _outcomes(text):
    """{test id: (PASSED, FAILED or ERROR, message, frames [(path, line, function)])} from Results, or None when the run
    ended before pytest did (a killed run is no result, not a pass)."""
    out, ended, tops = {}, False, None

    def path(name, top):
        if not tops:
            return name
        full = os.path.normpath(os.path.join(top, name))
        if (full + os.sep).startswith(tops[1] + os.sep):  # named through a link
            full = tops[2] + full[len(tops[1]):]
        return os.path.relpath(full, tops[0])
    for ln in (text or "").splitlines():
        try:
            row = json.loads(ln)
            if len(row) == 1:
                ended = True
                continue
            if len(row) == 3:
                tops = tops or [str(x) for x in row]
                continue
            test, when, what, said, at = row
            at = [(path(str(p), tops[0] if tops else ""), int(n), str(fn)) for p, n, fn in at]
            file, sep, test = str(test).partition("::")
            test, said = path(file, tops[1] if tops else "") + sep + test, str(said)
        except Exception:  # noqa: BLE001 - cut off mid-write, or anything at all from the code under test
            continue
        if what == "failed" and out.get(test, ("PASSED",))[0] == "PASSED":  # any phase, any subtest
            said = _reason(said) if when == "collect" else re.sub(r"(?s)\Afile .*?^E +(fixture '[^']*' not found).*", r"\1", said.strip(), flags=re.M).partition("\n")[0]
            out[test] = ("FAILED" if when == "call" else "ERROR", said, [(p, n, fn[3:]) for p, n, fn in at if fn.startswith("in ")])
        elif what == "passed" and when == "call":
            out.setdefault(test, ("PASSED", "", []))
    return out if ended else None


def _pytest(cwd, tests, python, limit=OLD_TESTS_TIMEOUT):
    """(_outcomes of one pytest run in the sandbox, why there are none)."""
    cmd = [python, "-c", RESULTS, "-q", "--color=no", "--tb=short", "--continue-on-collection-errors",
           "--maxfail=0"] + tests  # a project's own -x would leave the tests after a failure without a result
    with SB.Box() as b:
        code, text, err = b.run(cmd + ["-o", "cache_dir=" + os.path.join(b.out, "cache")], cwd, limit,
                                extra={"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1", "COLUMNS": "400"})
        out = _outcomes(b.took("results"))
    if code is None or SB.APART in text or out is None:
        why = _reason(text + "\n" + err)
        return None, "timed out" if code is None else why if "Error" in why else "the run ended before its tests did"
    return out, ""


def _js(cwd, root, tests, *limit):
    """The same for the project's own vitest or jest, from its JSON report. A test's id is `file > suite > test`."""
    from . import proofs as P
    tests = list(dict.fromkeys(map(_file, tests)))
    none = [t for t in tests if not P.js_test_command(root, t)]
    if none:
        out, why = _js(cwd, root, [t for t in tests if t not in none], *limit) if len(none) < len(tests) else ({}, "")
        return {**(out or {}), **{t: ("ERROR", "its package has no vitest or jest installed", []) for t in none}} if out is not None else None, why
    home = P.js_home(root, tests[0])
    others = [t for t in tests if P.js_home(root, t) != home]  # each package's in its own folder
    if others:
        (a, why), (b, more) = _js(cwd, root, [t for t in tests if t not in others], *limit), _js(cwd, root, others, *limit)
        return (None if a is None and b is None else {**(a or {}), **(b or {})}), why or more
    cmd = " ".join([P.js_test_command(root, tests[0])] + [shlex.quote(os.path.relpath(t, home or ".")) for t in tests[1:]])
    code, text, took = P._run(cwd, cmd + (" --reporter=json" if "node_modules/vitest/" in cmd else " --json") +
                           ' --bail=0 --outputFile="$TMPDIR/results"', *limit, take="results")
    if code is None:
        return None, "timed out"
    try:
        files = json.loads(took or "")["testResults"]
    except (ValueError, KeyError):
        return ({}, LEFT_OUT) if P.NO_TESTS.search(text) else (None, _reason(text))
    out, top = {}, os.path.realpath(cwd) + os.sep
    for f in files:
        path = os.path.realpath(f["name"]).replace(top, "", 1)
        if f.get("status") == "failed" and not f.get("assertionResults"):
            out[path] = ("ERROR", barred(_js_said(f.get("message"))), [])
        for a in f.get("assertionResults") or []:
            test = " > ".join([path] + [x for x in a.get("ancestorTitles") or [] if x] + [a["title"]])
            if a["status"] == "failed":
                out[test] = ("FAILED", _js_said("\n".join(a.get("failureMessages") or [])), [])
            elif a["status"] == "passed":
                out.setdefault(test, ("PASSED", "", []))
    return out, "" if out else LEFT_OUT if files or P.NO_TESTS.search(text) else _reason(text)  # each file is there, its tests skipped


LEFT_OUT = "no result from the project's test runner: its settings leave them out, or their tests are skipped"


NO_TIME = "no time was left to run it: other test files took too long"


def _js_apart(cwd, root, tests, hung, limit=None):
    """_js without the files in `hung`. When it takes too long, file by file: one that waits for a server the sandbox doesn't
    let it start must not cost the others their results. That one goes into `hung`."""
    tests = [t for t in dict.fromkeys(map(_file, tests)) if t not in hung]
    out, why = (None, "timed out") if "" in hung else _js(cwd, root, tests, limit or JS_TIMEOUT) if tests else ({}, "")
    if why != "timed out" or limit:
        return out, why
    before = len(hung)
    out, t0 = {}, time.time()
    for t in tests:
        r, w = _js(cwd, root, [t], JS_TIMEOUT // 3) if time.time() - t0 < 2 * JS_TIMEOUT else (None, NO_TIME)
        out.update(r or {t: ("ERROR", w, [])})
        hung.update([t] if w in ("timed out", NO_TIME) else ())
    if len(hung) == before:  # none hangs, they are slow together: never again in one run
        hung.add("")
    return out, ""


def _file(test):
    """The file of a test id: `tests/t.py::A::test_b[c]` or `src/a.test.ts > suite > test`."""
    return re.split(r"::| > ", test, maxsplit=1)[0]


def _js_said(text):
    """The first line of a JavaScript failure; for jest's "expect(received).toBe(expected)", the values themselves."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", text or "").strip()
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    first = (lines[1:] if len(lines) > 1 and "Test suite failed to run" in lines[0] else lines or [""])[0]
    seen = re.findall(r"^\s*(Expected|Received)[^:\n]*: (.+)$", text, re.M)[:2] if "expect(" in first else []
    return ", ".join("%s %s" % (k.lower(), v.strip()) for k, v in seen) or first


JS_TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)__tests__/")


def test_text(path, text, name):
    """Roughly the source of one test, to see what it names; "" if it isn't found."""
    lines = text.split("\n")
    if path.endswith(".py"):
        try:
            return "\n".join("\n".join(lines[x - 1:y]) for x, y in _spans(path, text).get(name, []))
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return ""
    at = re.compile(r"""\b(it|test)\s*\(\s*['"`]%s['"`]""" % re.escape(name.split(" > ")[-1]))
    k = next((k for k, t in enumerate(lines) if at.search(t)), len(lines))
    end = next((j for j in range(k + 1, len(lines)) if re.search(r"""\b(it|test|describe)\s*\(\s*['"`]""", lines[j])), len(lines))
    return "\n".join(lines[k:end])


def link_modules(root, *copies):
    """Give copies of the code the project's installed packages, those of each workspace folder too, read-only through links.
    A workspace's own packages lead to the copy's own version, not to this checkout. Returns why not, if so: with no OS
    sandbox to keep a run out of the checkout, an installed package could still lead there."""
    real, tops, own = os.path.realpath(root) + os.sep, [], {}
    theirs = {p.split("node_modules")[0] for p in C.names(root, "ls-files", "*node_modules/*", "*node_modules", env=C.git_env())}  # committed, a link too
    for d, dirs, _ in os.walk(root):
        rel = os.path.relpath(d, root)
        if "node_modules" in dirs and ("" if rel == "." else rel + "/") not in theirs:
            tops.append(os.path.normpath(os.path.join(rel, "node_modules")))
        dirs[:] = [x for x in dirs if x not in T.SKIP and not os.path.islink(os.path.join(d, x))]
    for top in tops:
        at = os.path.join(root, top)
        for x in [x for x in os.listdir(at)] + [os.path.join(s, x) for s in os.listdir(at) if s.startswith("@") for x in os.listdir(os.path.join(at, s))]:
            to = os.path.realpath(os.path.join(at, x))
            if to.startswith(real) and "node_modules" not in to[len(real):].split(os.sep):
                own.setdefault(top, {})[x] = to[len(real):]
    if own and SB.kind() == "guard":
        return "its packages link to this checkout, so without an OS sandbox the old version can't be run apart from the new one"
    for d in copies:
        SB.ALSO[d] = SB.ALSO.get(d, []) + [os.path.join(root, top) for top in tops]
        for top in [t for t in tops if os.path.isdir(os.path.join(d, os.path.dirname(t)))]:
            mine, scopes = own.get(top, {}), {os.path.dirname(x) for x in own.get(top, {})} - {""}
            for x in [y for y in os.listdir(os.path.join(root, top)) if y not in scopes] + [
                    os.path.join(s, y) for s in scopes for y in os.listdir(os.path.join(root, top, s))] if mine else [""]:
                at = os.path.normpath(os.path.join(d, top, x))
                if not os.path.lexists(at):
                    os.makedirs(os.path.dirname(at), exist_ok=True)
                    os.symlink(os.path.relpath(os.path.join(d, mine[x]), os.path.dirname(at)) if x in mine else
                               os.path.normpath(os.path.join(root, top, x)), at)


def js_old_tests(ctx):
    """old_tests for JavaScript and TypeScript: the base branch's vitest or jest test files nearest to the changed
    modules, run on the base and then on the base with this change's code laid over it (twice, to rule out a flaky
    test), with the project's own installed runner. A file that passed before and fails now is one finding."""
    from . import proofs as P
    root, base = ctx["root"], ctx["base"]
    changed, setup = _changed(root, base), instruments(root, base)
    code = [p for p in changed if os.path.splitext(p)[1] in P.JS_EXTS and not JS_TEST.search(p) and p not in setup]
    if not code:
        return [], []
    not_run = lambda why, what=None: ctx.setdefault("js_not_run", []).append((what or code, why))  # said in the review
    none = [p for p in code if not P.js_test_command(root, p)]
    if none:
        not_run("Witness runs the project's own vitest or jest, installed in the package's folder or above it, and found neither there", none)
    if len(none) == len(code):
        return [], []
    wt = tempfile.mkdtemp(prefix="witness-oldtests-js-", dir=SB.scratch())
    mixed = tempfile.mkdtemp(prefix="witness-mixed-", dir=SB.scratch())
    try:
        try:
            C.worktree_add(root, wt, base)
        except C.GitError as e:
            return [], ["old tests (JS): %s" % e]
        was = C.changed(root, base)
        old = [a for st, a, b in was if st != "A" and b in code]  # by its name on the base
        near = _js_tests_for(wt, old)
        # those this change edited, moved or deleted come first: their old versions are the ones it may have bent to pass
        mine = [a for st, a, _ in was if st != "A" and JS_TEST.search(a) and JS_EXT.search(a) and (
            re.search(r"\.(test|spec)\.", a) or re.search(r"\b(it|test|describe)\b", C.read_text(os.path.join(wt, a)) or ""))]  # not a helper
        why = link_modules(root, wt)
        if why:
            not_run(why)
            return [], []
        met = {P.js_home(root, t) for t in near}
        related = P.js_related(root, wt, [p for p in old if P.js_home(root, p) not in met])  # an alias only the runner's own config knows
        near += [t for t in related or [] if t not in near]
        mine, near = ([t for t in ts if P.js_test_command(root, t)] for ts in (mine, near))
        tests = list(dict.fromkeys(mine[:30] + near[:MAX_TEST_FILES]))
        if not tests:
            code = [p for p in code if p not in none]
            it = "it" if len(code) == 1 else "them"
            not_run("no test on the base branch reaches %s, by the project's own test runner" % it if related is not None else
                    "Witness found no vitest or jest test on the base branch that imports %s" % it)
            return [], []
        hung = set()
        found, said = _broken(ctx, tests, lambda d, ts, *limit: _js_apart(d, root, ts, hung, *limit), wt, mixed, code, setup,
                              [t for t in dict.fromkeys(mine[30:] + near) if t not in tests], near[:MAX_TEST_FILES])
        return found, ["old tests (JS): " + said]
    finally:
        try:
            C.worktree_remove(root, wt)
        except Exception:  # noqa: BLE001
            shutil.rmtree(wt, ignore_errors=True)
        shutil.rmtree(mixed, ignore_errors=True)


def _name(test):
    """The test's own name, as the parsers give it: `A.test_b`, `suite > test`."""
    name = test[len(_file(test)):].lstrip(": >")
    return name.split("[")[0].replace("::", ".") if ".py::" in test else name


def fails(result, test):
    return (result or {}).get(test, ("",))[0] in ("FAILED", "ERROR")


@functools.lru_cache(maxsize=32)
def _spans(path, text):
    """{name: [(first line, last line)]} of the functions and methods not inside another function."""
    out = {}
    if not path.endswith(".py"):
        fs = [(f["start"], f["end"], f["qual"]) for f in C.scan_file(path, text)["funcs"]]
        for a, b, q in fs:
            if not any((x, y) != (a, b) and x <= a and b <= y for x, y, _ in fs):
                # a getter and its setter share a name, and the map keeps one of them
                twice = len(re.findall(r"\b(?:get|set)\s+%s\s*\(" % re.escape(q.split(".")[-1]), text)) > 1
                out[q] = [(a, b)] * (2 if twice else 1)
        return out

    def walk(body, pre):
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any((getattr(d, "attr", None) or getattr(d, "id", None)) == "overload" for d in n.decorator_list):
                    continue  # says a type, and never runs
                out.setdefault(pre + n.name, []).append((min([n.lineno] + [d.lineno for d in n.decorator_list]), n.end_lineno))
            else:  # a class, or an `if` or `try` around definitions
                for part in ("body", "orelse", "finalbody", "handlers"):
                    walk(getattr(n, part, None) or [], pre + n.name + "." if isinstance(n, ast.ClassDef) else pre)
    try:
        walk(ast.parse(text).body, "")
    except (RecursionError, MemoryError) as e:  # nested too deep to read
        raise SyntaxError(str(e)) from e
    return out


BLAME_LIMIT = 60  # seconds


def _blame(run, old, new, code, broke, after):
    """{failing test: (path, function)}: found by running, not by reading. With only that function's old version put back,
    the test passes again; no other changed function does that; and its new version alone makes the old code fail with the
    same error (without that, a harmless function whose old version merely crashes could take the blame). A test is left out
    when anything stops the search: one untried function could be the one."""
    raw = lambda top, p: open(os.path.join(top, p), encoding="utf-8", errors="surrogateescape", newline="")
    swaps, t0 = [], time.time()
    for p in code:
        try:
            with raw(old, p) as a, raw(new, p) as b:
                a, b = a.read(), b.read()
            was, now = _spans(p, a), _spans(p, b)
        except FileNotFoundError:  # a file only one side has
            continue
        except (OSError, SyntaxError, ValueError):
            return {}
        if re.search(r"[\v\f\x1c-\x1e\x85\u2028\u2029]|\r(?!\n)", a + b):  # who counts these as a new line differs
            return {}
        al, bl = a.splitlines(True), b.splitlines(True)
        text = lambda lines, at: ["".join(lines[x - 1:y]) for x, y in at]
        for name in [n for n in now if n in was and text(al, was[n]) != text(bl, now[n])]:
            (i, j), (x, y) = was[name][0], now[name][0]
            shared = [1 for at, me in ((was, (i, j)), (now, (x, y))) for n, all_ in at.items() for q in all_
                      if (n != name or q != me) and q[0] <= me[1] and me[0] <= q[1]]
            if len(was[name]) > 1 or len(now[name]) > 1 or shared:
                return {}
            swaps.append(((p, name), "".join(bl[:x - 1] + al[i - 1:j] + bl[y:]), b, "".join(al[:i - 1] + bl[x - 1:y] + al[j:]), a))
    if not swaps or not broke:
        return {}

    def with_(top, p, text, back, tests):
        T.put(top, p, text.encode("utf-8", "surrogateescape"))
        try:
            return run(top, tests)[0]
        finally:
            T.put(top, p, back.encode("utf-8", "surrogateescape"))
    bad = broke[:100]
    t1, alone = time.time(), run(new, bad)[0]
    bad = [t for t in bad if fails(alone, t)]  # one that needs the rest of its file to fail would "pass again" for any swap
    if not bad or (time.time() - t1) * (len(swaps) + 2) > BLAME_LIMIT:
        return {}
    flips, by = {t: [] for t in bad}, {}
    for s in swaps:
        if time.time() - t0 > BLAME_LIMIT:
            return {}
        res = with_(new, s[0][0], s[1], s[2], bad) or {}
        for t in bad:
            if res.get(t, ("",))[0] == "PASSED":
                flips[t].append(s)
    said = lambda r, t, top: re.sub(r"[^\s'\"]*/", "", X._stable(r[t][1], top))  # the two sit in different folders
    for s in swaps:
        mine = [t for t in bad if flips[t] == [s]]
        res = with_(old, s[0][0], s[3], s[4], mine) if mine else {}
        by.update((t, s[0]) for t in mine if fails(res, t) and said(res, t, old) == said(after, t, new))
    return by


def _broken(ctx, tests, run, wt, mixed, code, setup, more=(), near=()):
    """The tests of these base-branch files that pass on the base (at wt) and fail, twice, with this change's code laid
    over it, and those of the `more` files that fit in the time. run(folder, tests) gives ({test: (outcome, message, frames)}
    or None, why not). `near`: those to fall back on when these take too long."""
    root, base = ctx["root"], ctx["base"]
    snap = re.compile(r"(^|/)__snapshots__/(.+)\.snap$")  # what a JavaScript test expects, kept beside it
    a_test = lambda p: C.L.is_test_path(p) or TEST.search(p) or JS_TEST.search(p) or snap.search(p)
    changed = _changed(root, base)
    data = [p for p in changed if p not in code + setup and not a_test(p)]  # what its code reads, or its tests expect
    new, theirs = os.path.join(mixed, "w"), os.path.join(mixed, "theirs") if setup or data else None
    T.copy(wt, new, T.GIT)
    _lay(root, new, code)
    if theirs:  # the same with this change's own test setup and data files
        T.copy(new, theirs, T.GIT)
        _lay(root, theirs, setup + data)
    if SB.ALSO.get(wt):  # link_modules
        link_modules(root, new, *([theirs] if theirs else []))
    ran = lambda r: any(x[0] in ("PASSED", "FAILED") for x in (r or {}).values())

    def unrun(what, r, why):
        ctx.setdefault("unrun", []).extend(what)
        ctx.setdefault("unrun_why", why or next((x[1] for x in (r or {}).values() if x[0] == "ERROR"), ""))
    t0 = time.time()
    before, why = run(wt, tests)
    if why == "timed out" and near and set(near) != set(tests):  # one of the edited ones hangs: it must not hide the rest
        more, tests = [t for t in tests if t not in near] + more, near
        before, why = run(wt, tests)
    took = max(time.time() - t0, 0.5)
    fits = more[:int(len(tests) * (OLD_TESTS_BUDGET / took - 1))] if ran(before) and took < OLD_TESTS_BUDGET else []
    extra = run(wt, fits, OLD_TESTS_BUDGET - took)[0] if fits else None  # guessed from the first files: a slow one ends it
    if ran(extra):
        before, tests, more = dict(before, **extra), tests + fits, more[len(fits):]
    ctx.setdefault("tests_left", []).extend(more)
    one, first, split, dead = run, set(tests) - set(fits), ran(extra), set()

    def run(where, ts):  # in the batches the base ran them in: one process for all can fail a test the base passed
        if not split:
            return one(where, ts)
        out, why = {}, ""
        for part in ([t for t in ts if _file(t) in first], [t for t in ts if _file(t) not in first]):
            r, w = one(where, part) if part else ({}, "")
            r = r or ({_file(t): ("ERROR", w, []) for t in part} if w == "timed out" else r)
            out, why = dict(out, **(r or {})), why or w
            dead.update(map(_file, part if not r else ()))
        return out or None, why
    alive = {_file(t) for t, r in (before or {}).items() if r[0] != "ERROR"}
    dead_files = {}  # each with its first error: a missing package loses the whole file's tests, and nothing else says so
    for t, r in (before or {}).items():
        dead_files.setdefault(_file(t), r[1]) if _file(t) not in alive else None
    dead_files.update({t: LEFT_OUT for t in tests if before and not t.endswith(".py") and t not in set(map(_file, before))})  # chosen, but nothing is known of it
    ctx.setdefault("unloaded", {}).update(dead_files)
    if not ran(before):
        unrun([t for t in tests if t not in dead_files], before, why)
        return [], "the tests could not run on the base"
    after, why = run(new, tests)
    if not ran(after) and theirs:  # the new code needs the new setup (a moved source folder): run it as the change does
        new, theirs = theirs, None
        after, why = run(new, tests)
    if not ran(after) and why == "timed out" and near and set(near) != set(tests):
        tests = near
        after, why = run(new, tests)
    if not ran(after) and "timed out" in (why, *{r[1] for r in (after or {}).values()}):
        ctx.setdefault("hangs", []).extend(dict.fromkeys(map(_file, tests)))
        return [], "the tests that finish on the base did not finish on the new code"
    if not ran(after):
        unrun(tests, after, why)
        return [], "the tests could not run on the new code"
    passed = [t for t, r in before.items() if r[0] == "PASSED"]
    broke = [t for t in passed if fails(after, t)]
    if broke:  # a test that fails only sometimes proves nothing
        again = run(new, tests)[0]
        broke = [t for t in broke if fails(again, t)]
    if broke and theirs:  # does it take this change's own test setup to make them pass?
        dead.clear()
        own = run(theirs, tests)[0]
        kept = {_file(t) for t in own or {}}
        hidden = [t for t in broke if (own or {}).get(t, ("",))[0] == "PASSED"]
        out = [t for t in broke if own is not None and _file(t) not in kept | dead]
        said = "\n".join(C.read_text(os.path.join(new, p)) or "" for p in code + sorted(set(map(_file, hidden + out))))
        data = [p for p in data if os.path.basename(p) in said] or data  # not every README it touches
        for some, extra in ((hidden, {}), (out, {"left_out": True})):
            if some:
                ctx.setdefault("setup_hides", []).append(dict({"tests": some, "files": setup + data}, **extra))
        broke = [t for t in broke if t not in hidden + out]
    alive = {_file(t) for t, r in after.items() if r[0] in ("PASSED", "FAILED")}
    slow = {t for t, r in after.items() if r[0] == "ERROR" and r[1] == "timed out"}  # these files finish on the base
    ctx.setdefault("hangs", []).extend(sorted(slow & set(map(_file, passed))))
    lost = [t for t in passed if t not in after and _file(t) not in slow]  # no result is not a pass
    if lost:
        unrun(dict.fromkeys(t if _file(t) in alive else _file(t) for t in lost), {t: r for t, r in after.items() if t in set(map(_file, lost))}, "")
    ctx.setdefault("held", set()).update((_file(t), _name(t)) for t in passed if after.get(t, ("",))[0] == "PASSED")
    try:
        by = _blame(run, wt, new, code, broke, after)
    except SB.OutOfTime:  # what failed is known; only where to put it isn't
        by = {}
    edited = set(C.names(root, "diff", "--name-only", "--no-renames", base, env=C.git_env()))
    moved = C.moved(root, base) if edited else {}
    snaps = {snap.sub(r"\1\2", p): p for p in edited if snap.search(p)}
    now = {t: moved.get(_file(t), _file(t)) + t[len(_file(t)):] for t in broke if _file(t) in edited or _file(t) in snaps}
    head, there = {}, [f for f in dict.fromkeys(map(_file, now.values())) if os.path.exists(os.path.join(root, f))]
    if there:  # did the author update the test? Run, not read: the pull request as it is, with its own version of the test
        top = T.copy(new, os.path.join(mixed, "head"), T.GIT)
        _lay(root, top, changed)
        if SB.ALSO.get(wt):
            link_modules(root, top)
        head = run(top, there)[0]
    bare = lambda t: re.sub(r"\[.*\]$", "", t, flags=re.S) if _file(t).endswith(".py") else t  # its parameters may change
    names = set(map(bare, head or {}))

    def how(t):
        """"edited" if the change's own version of a test passes on the same code, "gone" if it no longer runs, else ""."""
        t = now.get(t)
        if t is None or head is None or _file(t) in head:  # its file is unchanged, or couldn't be run: nothing is known
            return ""
        if t in head:
            return "edited" if head[t][0] == "PASSED" else ""
        return "edited" if bare(t) in names else "gone" if _file(t) in edited else ""
    found = [{"test": t, "path": _file(t), "now": moved.get(_file(t)) or (_file(t) if _file(t) in edited else snaps.get(_file(t), _file(t))), "name": _name(t), "message": after[t][1][:300],
              "frames": after[t][2], "edited": how(t), "by": by.get(t)} for t in broke]
    return found, "%d run, %d passed on the base, %d fail on the new code%s" % (len(before), len(passed), len(found), "".join(
        "; no result from %d of the %d test files chosen: %s" % (len(x), len(set(map(_file, tests)) | set(x)), ", ".join(x)) for x in [dead_files] if x))


def old_tests(ctx, python=None):
    """Tests that pass on the base and fail when the base's own test files run against this change's code: a
    behaviour the old tests pinned is gone. The strongest no-AI signal for code from a coding agent, which may also
    have edited that test until it passed. ([{test, message, edited}], notes)"""
    python = python or os.environ.get("WITNESS_PYTHON") or sys.executable
    root, base = ctx["root"], ctx["base"]
    notes, found = [], []
    try:
        found, notes = js_old_tests(ctx)
    except Exception:  # noqa: BLE001 - a bug here must not cost the Python tests below
        import traceback
        print("witness: the old JavaScript tests failed to run\n%s" % traceback.format_exc(), file=sys.stderr)
        ctx.setdefault("stage_errors", []).append("old tests (JavaScript)")
    changed, setup = [f for f in _changed(root, base) if f.endswith(".py")], instruments(root, base)
    code = [p for p in changed if not TEST.search(p) and p not in setup]
    if not code:
        return found, notes
    wt = tempfile.mkdtemp(prefix="witness-oldtests-", dir=SB.scratch())
    mixed = tempfile.mkdtemp(prefix="witness-mixed-", dir=SB.scratch())
    try:
        try:
            C.worktree_add(root, wt, base)
        except C.GitError as e:
            return found, ["old tests: %s" % e]
        targets = _targets(ctx, wt)
        tests, left = _tests_for(wt, targets)
        # those this change edited, moved or deleted come first: their old versions are the ones it may have bent to pass
        mine = [old for st, old, _ in C.changed(root, base) if st != "A" and re.search(r"(^|/)test_[^/]*\.py$|_test\.py$", old)
                and os.path.isfile(os.path.join(wt, old))]
        near, tests, left = tests, list(dict.fromkeys(mine[:30] + tests)), [t for t in mine[30:] + left if t not in mine[:30]]
        if not tests:
            if targets:
                ctx["no_test"] = sorted({t["module"] for t in targets})  # said in the review: silence reads as "the tests pass"
            return found, notes
        try:
            more, said = _broken(ctx, tests, lambda d, ts, *limit: _pytest(d, ts, python, *limit), wt, mixed, code, setup, left, near)
        except SB.OutOfTime:
            if not found:
                raise
            ctx.setdefault("late", []).append("the old Python tests")
            return found, notes
        return found + more, notes + ["old tests: " + said]
    finally:
        try:
            C.worktree_remove(root, wt)
        except Exception:  # noqa: BLE001
            shutil.rmtree(wt, ignore_errors=True)
        shutil.rmtree(mixed, ignore_errors=True)
