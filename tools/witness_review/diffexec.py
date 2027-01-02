"""Differential execution: run a changed function's old and new versions on inputs taken from the code, and
report any input where they behave differently. No AI.

Inputs come from the repository itself: calls to the function with literal arguments (in tests and callers),
and the same calls with one argument swapped for a value the function's own code names (a string it compares
against, a number it checks, None if it tests for None). So every input is one the code already uses or is
written to handle, and the old version tells us what the answer used to be: no AI-written oracle.

Only functions whose code (and what it calls, three steps deep) does no I/O are run, in a separate process that
the operating system stops from using the network or writing outside temporary folders (see sandbox.py), with
file writes, deletes and new processes also blocked inside the process.

Python only: functions of a module, static and class methods. For other methods, see replay.py, which replays the calls the
project's tests make.
"""
import ast
import json
import os
import re
import shutil
import sys
import tempfile
import textwrap

from . import codemap as C, sandbox as SB, values as V

MAX_CASES = 60
TIMEOUT = 60

# the start of every script that calls a function on its own: nothing is written, started or sent, each call has its seconds, and `say`
# writes what is known so far, so that a call that hangs or ends Python costs only itself
GUARD = SB.IMPORTS + r'''
import builtins, copy, dis, faulthandler, importlib, io, json, os, pickle, re, signal, socket, subprocess, sys, threading, time, warnings
blocked = [False]
def _no(*a, **k):
    blocked[0] = True
    raise RuntimeError("witness: side effect blocked")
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
    late[0] = True
    raise TimeoutError("witness: call took too long")
signal.signal(signal.SIGALRM, _alarm)
_rows, _dumps = _open(os.path.join(os.environ["TMPDIR"], "out.json"), "w"), json.dumps
def say(**row):
    _rows.write(_dumps(row) + "\n")
    _rows.flush()
def fresh(kept):
    """A function's defaults as they were: a list among them keeps what earlier calls put into it."""
    return kept and tuple(copy.deepcopy(v) if type(v) in (list, dict, set) else v for v in kept)
def begin(key, seconds):
    signal.setitimer(signal.ITIMER_REAL, seconds)
    if key is not None:
        say(go=key)
        late[0] = blocked[0] = False
        part.clear()
        faulthandler.dump_traceback_later(8, exit=True, file=sys.__stderr__)  # for code that lets no signal through
''' + V.TREE

RUNNER = GUARD + r'''
spec = json.loads(sys.argv[1])
hit, before, more = [0], [0], [False]
short, first, last = spec["watch"][1:]
at = os.path.realpath(spec["watch"][0])
changed.update(spec.get("changed", ()))
def _twice(*a):
    if more[0] and not hit[0]:  # the changed function wasn't reached yet: whether it is decides if this call counts
        more[0] = False
        return signal.setitimer(signal.ITIMER_REAL, 1.5)
    _alarm()
signal.signal(signal.SIGALRM, _twice)
def _seen(frame, event, arg):
    """hit: 1 when the changed function was entered, 2 when it gave a result: a value, or an error it raises itself."""
    c = frame.f_code
    if c.co_name != short or event not in ("call", "return") or not first <= c.co_firstlineno <= last or os.path.realpath(c.co_filename) != at:
        return
    op = dis.opname[c.co_code[frame.f_lasti]] if event == "return" else ""
    done = op in ("RETURN_VALUE", "RETURN_CONST", "RAISE_VARARGS") or op == "YIELD_VALUE" and not c.co_flags & 0x80  # a coroutine waiting
    hit[0] = max(hit[0], 2 if done else 1)
    if done:  # known: the rest runs at full speed, or a slow call would seem to hang
        sys.setprofile(None)
try:
    sys.setprofile(_seen)
    try:
        fn = importlib.import_module(spec["module"])
    finally:
        sys.setprofile(None)
    for name in spec["name"].split("."):
        fn = getattr(fn, name)
    if outside():
        raise ImportError(outside())
except BaseException as e:
    say(**{"import": "%s: %s" % (type(e).__name__, str(e)[:200])})
    spec["cases"] = []
import ast
kept = fresh(getattr(fn, "__defaults__", None)) if spec["cases"] else None
for k, (args_src, kw_src) in list(enumerate(spec["cases"])) * spec.get("times", 1):
    if k == 0 and kept:
        getattr(fn, "__func__", fn).__defaults__ = fresh(kept)
    if k in spec["dead"]:
        continue
    before[0] = max(before[0], hit[0])  # what it gave earlier can be kept (a table, a cache) and be in this result
    hit[0] = 0
    for watch in (_seen, None):  # watched, a call of many small ones takes far longer: one that ran out of time runs again alone
        args, kw = ast.literal_eval(args_src), ast.literal_eval(kw_src)
        more[0] = bool(watch)
        try:
            begin(k, 0.5 if watch else 2)  # sixty seconds for all: a call that hangs must not use them twice
            sys.setprofile(watch); threading.setprofile(watch)
            try:
                r = ["ok", given(fn(*args, **kw))]
            finally:
                sys.setprofile(None); threading.setprofile(None)
                signal.alarm(0)
            hit[0] = hit[0] and (hit[0] if watch else 2)
        except BaseException as e:
            r, tb = ["raises", tree(e) if not late[0] else 0], e.__traceback__
            refused = isinstance(e, TypeError) and not tb.tb_next
            r = ["refused", r[1]] if refused else r
            while tb:  # its own `raise` inside a `with` or `try`: the last instruction is the clean-up, not the raise
                c, tb, at_op = tb.tb_frame.f_code, tb.tb_next, tb.tb_lasti
                if hit[0] and c.co_name == short and first <= c.co_firstlineno <= last and dis.opname[c.co_code[at_op]] == "RAISE_VARARGS":
                    hit[0] = 2
        if not late[0]:  # not by its result: code that catches every error can turn the alarm into an answer
            break
        r = ["hangs", ["v", "2 s"]]
    faulthandler.cancel_dump_traceback_later()
    say(key=k, r=r, awaited=awaited[0], ran=[hit[0], blocked[0], before[0]], part=sorted(part))
say(end=1)
'''


NO_TIME = "the time was up before it was compared"


def rows(run):
    """What the calls of one run gave: {call: [each time's row]}, its rows without a call, and whether it got to its end. run(dead)
    gives (its lines, why it ended): a call that ended or hung Python itself is the last one begun, and the run starts again without it."""
    dead = {}
    for _ in range(5):
        out, other, going, ended = {}, [], None, False
        text, why = run(list(dead))
        for line in (text or "").splitlines():
            try:
                row = json.loads(line)
            except ValueError:  # cut off, or not what the harness writes: the code under review wrote it
                continue
            if not _readable(row):
                continue
            ended = ended or "end" in row
            going = row.get("go", going)
            if "key" in row and "r" in row:
                out.setdefault(row["key"], []).append(row)
                going = None
            elif "i" in row or "import" in row:
                other.append(row)
        if ended or going is None or why == NO_TIME:
            break
        dead[going] = {"key": going, "r": ["hangs", ["v", "8 s"]] if "Timeout (0:" in why or "timed out" in why else ["ends", ["v", ""]], "ran": [2, False, 0]}
        if "timed out" in why:
            break
    out.update({k: [r] for k, r in dead.items()})
    return out, other, ended


_words = lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)
_trees = lambda v: isinstance(v, dict) and all(map(V.is_tree, v.values()))
_ROW = {"key": lambda v: type(v) in (int, str), "i": lambda v: type(v) is int, "state": _trees, "was": _trees, "part": _words, "has": _words,
        "ran": lambda v: isinstance(v, list) and len(v) == 3 and all(type(x) in (int, bool) for x in v), "alias": lambda v: v is None or isinstance(v, str),
        "r": lambda v: isinstance(v, list) and len(v) == 2 and v[0] in ("ok", "returns", "raises", "refused", "hangs", "ends") and V.is_tree(v[1]),
        **dict.fromkeys(("said", "shown", "import", "lost"), lambda v: isinstance(v, str)),
        **dict.fromkeys(("awaited", "variant", "refused", "done", "blocked", "guess"), lambda v: type(v) in (int, bool))}


def _readable(row):
    """Whether a row is as the harness writes it: the code under review can write to the same file, and a bad row costs itself, not the whole comparison."""
    return isinstance(row, dict) and all(_ROW[k](v) for k, v in row.items() if k in _ROW)


def _literal(node):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return _NO


_NO = object()


def _names_of(g, index, p, tree, n):
    """How the code in file p can write the function n: {"tax", "price.tax", "Order.tax"}. `request.headers.get` is no
    call of the `get` of another module."""
    qual, home, out = n.get("qual") or n["name"], n["path"], set()
    top, _, method = qual.partition(".")
    if p == home:
        out |= {qual} | ({"self." + method, "cls." + method} if method else set())
    for i in ast.walk(tree):
        for a in i.names if isinstance(i, (ast.Import, ast.ImportFrom)) else ():
            plain = isinstance(i, ast.Import)
            text = "import " + a.name if plain else "from %s%s import %s" % ("." * i.level, i.module or "", a.name)
            files = [f for f in C.resolve_import(p, "python", text, index) if f == home or home in g.imported.get(f, ())
                     and not any(x["qual"] == top for x in g.files[f]["funcs"] + g.files[f]["classes"])]
            said, full = a.asname or a.name, C.module_name(g.root, home)
            if plain and not a.asname and full.startswith(a.name + "."):  # price.tax.rate(1) after `import price`
                out.add(full + "." + qual)
            if not plain and a.name in (top, "*") and files:
                out.add((top if a.name == "*" else said) + qual[len(top):])
            elif any(("/" + re.sub(r"(/__init__)?\.py$", "", f)).endswith("/" + a.name.replace(".", "/")) for f in files):
                out.add(said + "." + qual)
    out |= {i.targets[0].id for i in ast.walk(tree) if isinstance(i, ast.Assign) and isinstance(i.targets[0], ast.Name)
            and isinstance(i.value, ast.Attribute) and ast.unparse(i.value) in out}  # rate = tax.rate
    if method:  # Order().tax(1), and o.tax(1) after o = Order()
        made = lambda v: isinstance(v, ast.Call) and ast.unparse(v.func) + "." + method in out
        out |= {ast.unparse(i) for i in ast.walk(tree) if isinstance(i, ast.Attribute) and i.attr == method and made(i.value)} | {
            i.targets[0].id + "." + method for i in ast.walk(tree) if isinstance(i, ast.Assign) and isinstance(i.targets[0], ast.Name) and made(i.value)}
    return out


def _calls_with_literals(ctx, files, n, index):
    """Argument lists (args, kwargs) of calls to the function n anywhere in the repository, where every argument is a
    literal. Returns [((args...), {kw}), where]."""
    root, name, out, seen = ctx["root"], n["name"].split(".")[-1], [], set()
    for p in files:
        try:
            text = "\n".join(C._lines(root, p))
            tree = ast.parse(text) if name in text else None
        except SyntaxError:
            continue
        names = _names_of(ctx["g"], index, p, tree, n) if tree else ()
        for node in ast.walk(tree) if names else ():
            if not isinstance(node, ast.Call):
                continue
            if ast.unparse(node.func) not in names or any(isinstance(a, ast.Starred) for a in node.args) or \
                    any(k.arg is None for k in node.keywords):
                continue
            args = [_literal(a) for a in node.args]
            kw = {k.arg: _literal(k.value) for k in node.keywords}
            if any(a is _NO for a in args) or any(v is _NO for v in kw.values()):
                continue
            key = repr((args, sorted(kw.items())))
            if key not in seen:
                seen.add(key)
                out.append(((tuple(args), kw), "%s:%d" % (p, node.lineno)))
    return out


def _named_values(src, compared=False):
    """Constants a function's code names (strings, numbers, None, booleans), without its docstring; compared: only those in a comparison."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    fn = tree.body[0] if tree.body else None
    body = [fn] if isinstance(fn, (ast.Assign, ast.AnnAssign)) else getattr(fn, "body", [])  # `KEY = lambda x: x[1]` has no body
    body = body[1:] if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0].value, "value", None), str) else body
    vals = []
    for stmt in body if not compared else [m for s in body for m in ast.walk(s) if isinstance(m, ast.Compare)]:
        for n in ast.walk(stmt):
            if isinstance(n, ast.Constant) and n.value not in vals and not isinstance(n.value, bytes):
                if isinstance(n.value, str) and len(n.value) > 60:
                    continue
                vals.append(n.value)
    return vals[:20]


def _same_kind(a, b):
    num = (int, float)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    return (isinstance(a, str) and isinstance(b, str)) or (isinstance(a, num) and isinstance(b, num)) or \
        b is None


def cases(seeds, named):
    """The seed calls, then each with one argument swapped for a value of the same kind that the code names."""
    out, seen = [], set()

    def add(args, kw, how):
        k = repr((args, sorted(kw.items())))
        if k not in seen and len(out) < MAX_CASES:
            seen.add(k)
            out.append((args, kw, how))
    for (args, kw), where in seeds:
        add(args, kw, "called like this at %s" % where)
    for (args, kw), where in seeds:
        for i, a in enumerate(args):
            for v in named:
                if v != a and _same_kind(a, v):
                    add(args[:i] + (v,) + args[i + 1:], kw, "the call at %s with argument %d changed to %r, a value "
                                                                "that appears in the changed code" % (where, i + 1, v))
        for k, a in kw.items():
            for v in named:
                if v != a and _same_kind(a, v):
                    add(args, dict(kw, **{k: v}), "the call at %s with %s changed to %r, a value that appears in "
                                                    "the changed code" % (where, k, v))
    return out


def reached(ctx, fid, depth=3):
    """The function and what it calls, up to depth steps: (its node, its code) for each."""
    g, callees = ctx["g"], {}
    for a, b in g.edges:
        callees.setdefault(a, set()).add(b)
    seen, frontier = {fid}, {fid}
    for _ in range(depth + 1):
        for n in (g.nodes[x] for x in frontier):
            if n.get("kind") == "fn" and n.get("path"):
                yield n, "\n".join(C._lines(ctx["root"], n["path"])[n["line"] - 1:n["end"]])
        frontier = {c for x in frontier for c in callees.get(x, ()) if c not in seen}
        seen |= frontier


def _does_io(ctx, fid, depth=3):
    """True if the function, or what it calls, has a line that does I/O."""
    from .facts import io_lines
    return any(io_lines(code) for n, code in reached(ctx, fid, depth))


def _top_level_io(root, path):
    """True if importing the module would do I/O (a line outside any function or class body that does)."""
    return _top_level_io_text("\n".join(C._lines(root, path)))


def _top_level_io_text(text):
    from .facts import io_lines
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return True
    top = "\n".join(ast.get_source_segment(text, s) or "" for s in tree.body
                    if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    return bool(io_lines(top))


def _run(cwd, spec, python=None):
    """{"results": [what each case gave, as text], "ran", "rows": [each time's row]}, or {"import": why it did not load}."""
    from . import replay as R
    spec = dict({"watch": ["", "", 0, -1], "dead": []}, **spec)

    def go(dead):
        with SB.Box() as b:
            code, _, err = b.run([python or os.environ.get("WITNESS_PYTHON") or sys.executable, "-I", "-c", RUNNER,
                                  json.dumps(dict(spec, dead=spec["dead"] + dead))], cwd, TIMEOUT, extra={"PYTHONHASHSEED": "0"})
            return b.took("out.json"), "timed out" if code is None else err
    cwd = R.twin(cwd)
    got, other, ended = rows(go)
    if other or not got and not ended:
        return {"import": str(other[0].get("import")) if other else "did not finish"}
    each = [got.get(k) or [{"r": ["none", ["?"]], "ran": [0, False, 0]}] for k in range(len(spec["cases"]))]
    said = lambda r: ["raises", r[1][1]] if r[1][0] == "e" else V.text(r)
    return {"results": [said(x[0]["r"]) for x in each], "ran": [x[0].get("ran") or [0, False, 0] for x in each],
            "rows": [[dict({"state": {}, "was": {}}, **r) for r in x] for x in each]}


OTHER_TIMES = "other times than now"
CLOCK = re.compile(r"\b(now|today|utcnow|time|localtime|gmtime)\(")
DRAWN = re.compile(r"(?s)(?!.*\b(perf_counter|monotonic|now|today|utcnow|time|localtime|gmtime)\b|.*\bid\().*\b(random|secrets|uuid4?|urandom)\b")  # chance, and no time
CHANCE = re.compile(r"\b(random|secrets|uuid\d?|urandom|perf_counter|monotonic)\b|\b(time|now|today|utcnow)\(")  # two runs can agree by luck
SIDE_BY_SIDE = 4


def verdict(olds, news, now=""):
    """How two versions differ, from several results of each: (how much, in what way, where, the old result, the new). None when
    either gives something else from run to run, unless one always returns and the other never does, or only the new one does so and it is
    no time or address: the same characters in another order, or drawn at random by its code (now)."""
    a, b = V.settled(olds), V.settled(news)
    was, texts = ({str(r["r"]) for r in rs} for rs in (olds, news))
    if len(was) == 1 and len(texts) > 2 and (DRAWN.match(now) or len({"".join(sorted(t)) for t in texts}) == 1):
        a, b, got = olds[0], news[0], (V.REAL, "and something else each time", "")
    elif a and b:
        got = V.compare(a, b)
    if a and b:
        if got[0] == V.REAL and got[1]:  # what its text doesn't show
            b = dict(b, r=[b["r"][0], ["v", "%s, %s" % (V.show(b["r"][1]), got[1])]])
        return got + (a, b)
    kinds = {r["r"][0] for r in olds}, {r["r"][0] for r in news}
    return (V.REAL, "", "", olds[0], news[0]) if len(kinds[0]) == len(kinds[1]) == 1 and kinds[0] != kinds[1] else None


def side_by_side(jobs):
    """The results of these runs, a few at a time."""
    import concurrent.futures
    until = getattr(SB.OWN, "until", 0)  # these threads have the time of the one that asks
    with concurrent.futures.ThreadPoolExecutor(SIDE_BY_SIDE, initializer=lambda: setattr(SB.OWN, "until", until)) as ex:
        return [f.result() for f in [ex.submit(j) for j in jobs]]


def _show(args, kw, name):
    parts = [repr(a) for a in args] + ["%s=%r" % (k, v) for k, v in kw.items()]
    return "%s(%s)" % (name, ", ".join(parts))


def check(ctx, python=None):
    """[{fn, call, before, after, how, tried}] for changed Python functions whose old and new versions behave
    differently on an input taken from the code. Also returns notes on what was skipped and why."""
    g, root, base = ctx["g"], ctx["root"], ctx["base"]
    py_files = [p for p, i in g.files.items() if i.get("lang") == "python"]
    found, notes, wt = [], [], None
    from .detectors import unreadable
    from .proofs import _around
    code = [f for f in ctx["facts"] if not C.L.is_test_path(f["path"])]
    touched = {p for p in C.git(root, "diff", "--name-only", "--no-renames", "-z", base).split("\0") if p and not C.L.is_test_path(p)}

    def alone(f):  # nothing else this change did can be what differs
        old, now = C._show(root, "%s:%s" % (base, f["path"])) or "", "\n".join(C._lines(root, f["path"])) + "\n"
        return len(code) == 1 and touched == {f["path"]} and _around(old) == _around(now)
    ledger, changed = ctx.setdefault("ledger", []), {f["id"] for f in ctx["facts"]}

    def log(f, outcome, reason=""):
        ledger.append({"path": f["path"], "name": g.nodes[f["id"]].get("qual") or g.nodes[f["id"]]["name"],
                       "outcome": outcome, "reason": reason, "by": "inputs from the code"})
    try:
        for f in ctx["facts"]:
            n = g.nodes[f["id"]]
            if f["status"] != "M" or not f["path"].endswith(".py"):
                continue
            name = n["name"]
            broken = unreadable("\n".join(C._lines(root, f["path"])))
            if broken:
                notes.append("%s: not run" % name)
                log(f, "not run", "its file can't be read as Python on this change" if broken[2] else
                    "Witness's own Python (%d.%d) can't read this file's syntax" % sys.version_info[:2])
                continue
            if _does_io(ctx, f["id"]) or _top_level_io(root, f["path"]):
                notes.append("%s: does I/O, not run" % name)
                before_io = _top_level_io_text(C._show(root, "%s:%s" % (base, f["path"])) or "")
                if _top_level_io(root, f["path"]) and not before_io and not _does_io(ctx, f["id"]):
                    log(f, "regressed", "the module now does I/O when imported, so the check can't run it")
                else:
                    log(f, "not run", "does I/O")
                continue
            head_src = "\n".join(C._lines(root, f["path"])[n["line"] - 1:n["end"]])
            before = C._show(root, "%s:%s" % (base, f["path"])) or ""
            old = next((x for x in C.scan_file(f["path"], before)["funcs"] if x["qual"] == n.get("qual")), None)
            base_src = "\n".join(before.splitlines()[old["start"] - 1:old["end"]]) if old else ""
            named = _named_values(_dedent(head_src)) + [v for v in _named_values(_dedent(base_src))]
            named = list(dict.fromkeys(named))
            entry, via = _entry(ctx, f["id"], py_files)
            if entry is None:
                notes.append("%s: no literal calls to start from" % name)
                log(f, "no inputs", "no call with literal arguments in the code")
                continue
            seeds, en = via, g.nodes[entry]
            if entry != f["id"]:  # run the nearest caller that is called with literals; it reaches the change
                es = "\n".join(C._lines(root, en["path"])[en["line"] - 1:en["end"]])
                named = list(dict.fromkeys(named + _named_values(_dedent(es))))
                if _does_io(ctx, entry, depth=0) or _top_level_io(root, en["path"]):
                    notes.append("%s: its caller %s does I/O, not run" % (name, en["name"]))
                    log(f, "not run", "its caller %s does I/O" % en["name"])
                    continue
            cs = cases(seeds, named)
            spec = {"module": C.module_name(root, en["path"]), "name": _callable(root, en),
                    "cases": [[repr(tuple(a)), repr(kw)] for a, kw, _ in cs]}
            at = lambda a, b: dict(spec, watch=[f["path"], name.split(".")[-1], a, b])
            sides = ((None, at(old["start"], old["end"]) if old else at(0, -1)), (root, at(n["line"], n["end"])))
            head = _run(*sides[1], python)
            if wt is None:
                own = tempfile.mkdtemp(prefix="witness-diff-")
                wt = os.path.join(own, C.folder(root))
                try:
                    C.worktree_add(root, wt, base)
                except C.GitError as e:
                    notes.append(str(e))
                    log(f, "not run", str(e))
                    break
            sides = ((wt, sides[0][1]), sides[1])
            was = _run(*sides[0], python)
            if "results" not in head or "results" not in was:
                why = (head.get("import") or was.get("import") or "")[:160]
                notes.append("%s: could not run (%s)" % (name, why))
                if "results" in was:  # ran on the base, not on this change: the change itself stopped the check
                    log(f, "regressed", head.get("import", "")[:200])
                else:
                    log(f, "not run", why)
                continue
            rows_of, n_cases = [was["rows"], head["rows"]], range(len(cs))
            luck = CHANCE.search(before + "\n".join(C._lines(root, f["path"])))
            doubt = [k for k in n_cases if luck or V.compare(was["rows"][k][0], head["rows"][k][0])[0] >= V.FORM]
            if doubt:  # a fact only when each version gives its own result every time: an address, a random value or the time is no change
                slow = any(r[k][0]["r"][0] in ("hangs", "ends") for r in rows_of for k in doubt)
                more = side_by_side([lambda x=x: _run(x[0], dict(x[1], times=1 if slow else 3), python)
                                     for x in sides * 2])
                rows_of = [[r[k] + [y for m in more[n::2] for y in (m.get("rows") or [[]] * len(cs))[k] if y["r"][0] != "none"] for k in n_cases]
                           for n, r in enumerate(rows_of)]
            ran = list(zip(was["ran"], head["ran"]))  # what each input did with the changed function itself, old and new
            seen, shown, hidden, varies, part = [], [], False, False, set()
            for k, (args, kw, how) in enumerate(cs):
                olds, news = rows_of[0][k], rows_of[1][k]
                (o, o_barred, o_before), (w, w_barred, w_before) = ran[k]
                if {"refused", "none"} & {r["r"][0] for r in olds + news} or olds[0]["r"][0] in ("hangs", "ends"):
                    continue  # one version can't take this call, or the old one gave nothing: no result to compare
                got = verdict(olds, news, head_src)
                if entry not in changed and not max(o, w) and max(o_before, w_before) and alone(f):  # its caller is as it was: what differs is what this one gave before
                    o, w = o_before, w_before
                ours = o_barred != w_barred and (olds if o_barred else news)[0]["r"][0] == "raises"  # the error is Witness's, for a blocked write
                if got is None:
                    varies = varies or max(o, w) > 0
                    continue
                hidden = hidden or ours and got[0] >= V.FORM
                if o == w == 2 and not o_barred and not w_barred:
                    seen.append(got)
                    part.update(olds[0].get("part") or (), news[0].get("part") or (), [got[1]] if got[0] == V.HIDDEN else (), V.unsteady(*got[3:]))
                if got[0] >= V.FORM and max(o, w) > 0 and not ours and min(len(olds), len(news)) >= 3:  # not the caller's own change
                    a, b = (V.text(r["r"]) for r in got[3:])
                    (a[1], b[1]), swapped = V.window(a[1], b[1]), how.startswith("the call at")
                    shown.append((got[0], not swapped, {
                        "fn": f, "call": _show(args, kw, en["name"]), "before": a, "after": b, "how": how, "tried": len(cs), "variant": swapped and not any("changed to %r, a value" % v in how for s in (head_src, base_src) for v in _named_values(_dedent(s), True)),
                        "blocked": o_barred != w_barred, "via": en["name"] if entry != f["id"] else None, "minor": got[1] if got[0] == V.FORM else ""}))
            if varies:  # where chance has a part, one more value that differs may be its doing
                shown = [x for x in shown if x[2]["before"][0] != x[2]["after"][0]]
            if shown:  # one input per function is enough to show it
                found.append(max(shown, key=lambda x: x[:2])[2])
            part.update([OTHER_TIMES] if CLOCK.search(head_src + base_src) else ())
            nothing = seen and all(g[3]["r"] == ["ok", ["v", "None"]] for g in seen)
            log(f, *(("differs", "%d input%s" % (len(cs), "" if len(cs) == 1 else "s")) if shown else
                     ("not run", "both ran, but its result differs from run to run, so they can't be compared") if varies else
                     ("not run", "one version writes files, starts programs or uses the network, which Witness blocks") if hidden else
                     ("not run", "it gives nothing back") if nothing else
                     ("same", "%d input%s%s" % (len(seen), "" if len(seen) == 1 else "s", in_part(part | {"what it changes, prints or logs"}))) if seen else
                     ("not run", "none of the %d calls Witness tried got a result from it in both versions" % len(cs))))
    except C.GitError as e:
        notes.append(str(e))
    except SB.OutOfTime:  # what it found so far stays
        ctx.setdefault("late", []).append("the old and new results")
    finally:
        if wt:
            C.worktree_remove(root, wt)
            shutil.rmtree(own, ignore_errors=True)
    return found, notes


IN_PART = "; not compared: "


def in_part(what):
    """What of a comparison could not be made, for the ledger."""
    return IN_PART + ", ".join(sorted(what)[:3]) if what else ""


def _callable(root, n):
    """The name to call a function by without making an object: 'f' for a module-level function,
    'Class.f' for a @staticmethod or @classmethod of a top-level class. None otherwise."""
    qual = n.get("qual") or n["name"]
    if "." not in qual:
        return qual
    if qual.count(".") != 1:
        return None
    lines = C._lines(root, n["path"])
    above = " ".join(lines[max(0, n["line"] - 4):n["line"]])
    return qual if re.search(r"@(staticmethod|classmethod)\b", above) else None


def _entry(ctx, fid, py_files, depth=3):
    """The function itself if it is called with literal arguments somewhere, else the nearest module-level caller
    (up to depth steps up the call graph) that is. Returns (node id, seeds) or (None, None)."""
    g, root = ctx["g"], ctx["root"]
    callers = {}
    for a, b in g.edges:
        callers.setdefault(b, set()).add(a)
    seen, frontier, index = {fid}, [fid], C._PathIndex(g.files)
    for _ in range(depth + 1):
        for x in frontier:
            n = g.nodes[x]
            if n.get("kind") == "fn" and not n.get("test") and n.get("path", "").endswith(".py") and \
                    _callable(root, n):
                seeds = _calls_with_literals(ctx, py_files, n, index)
                if seeds:
                    return x, seeds
        frontier = sorted({c for x in frontier for c in callers.get(x, ()) if c not in seen})
        seen.update(frontier)
    return None, None


def _dedent(src):
    lines = src.splitlines()
    ind = min((len(l) - len(l.lstrip()) for l in lines if l.strip()), default=0)
    return "\n".join(l[ind:] for l in lines)


# set when values must not leave this machine: a pull request comment posted from a run with no OS sandbox, where
# the code under review could have read any file the job can
HIDE_VALUES = False
REDACTED = "[redacted: looks like a secret]"
# `SECRET = os.environ.get("X")` names a setting; it holds no value
_LOOKUP = r"(?:[\w.]{0,40}\.)?(?:getenv|environ\.get|get_?env|env|config|fetch)\("
_SECRET_ASSIGN = re.compile(r"(?i)(\w{0,60}(?:token|secret|passw(?:or)?d|api[_-]?key|access[_-]?key|private[_-]?key|"
                            r"credential)\w{0,60})['\"]?\s*[=:]\s*['\"]?(?!\[redacted|" + _LOOKUP + r")"
                            # a value that looks like a secret: letters and digits mixed, or long; never a plain number
                            # (max_tokens=4000) or a word (token_type=bearer), and never past a backtick or bracket
                            r"((?=[^\s'\"`\\,;|}()\[\]]*\d)(?=[^\s'\"`\\,;|}()\[\]]*[A-Za-z])[^\s'\"`\\,;|}()\[\]]{8,}"
                            r"|[^\s'\"`\\,;|}()\[\]]{20,})")


def redact(text):
    """Values that look like secrets, replaced by a visible marker (never dropped or shortened silently). Applied when
    showing values, after comparing them, so a redacted value never makes two results look the same."""
    from .configs import known
    from .detectors import SECRETS, JWT, CRED_URL, PEM, hide_pem
    text = known(text, lambda v: REDACTED)
    text = PEM.sub(hide_pem, text)
    for rx in [*SECRETS[:-1], JWT]:
        text = rx.sub(REDACTED, text)
    text = CRED_URL.sub(lambda m: m.group(0).replace(":" + m.group(2) + "@", ":" + REDACTED + "@"), text)
    text = _SECRET_ASSIGN.sub(lambda m: m.group(0).replace(m.group(2), REDACTED), text)
    text = re.sub(r"(?i)(\bauthorization\b\W{1,4}(?:basic|bearer|token)\s+)[\w.~+/=-]{8,}", r"\1" + REDACTED, text)
    return _PASSWORD_ASSIGN.sub(lambda m: m.group(0).replace(m.group(2), REDACTED), text)


# a password or secret is redacted whatever it looks like (`password=correcthorse`)
_PASSWORD_ASSIGN = re.compile(r"(?i)(\w{0,60}(?:passw(?:or)?d|secret|_pass\b|(?-i:[a-z]Pass\b|\bpass(?==)))\w{0,60})['\"]?\s*[=:]\s*['\"]?(?!\[redacted|" + _LOOKUP + r")"
                              r"([^\s'\"`\\,;|}()\[\]]{6,})")


_DEC = re.compile(r"Decimal\('(-?)(\d*)(?:\.(\d*?))?0*'\)")


def _dec_norm(text):
    """Decimal('2.000') and Decimal('2.00') as one text: for telling a precision-only change from a real one."""
    def n(m):
        sign, whole, frac = m.group(1), m.group(2) or "0", m.group(3) or ""
        whole = whole.lstrip("0") or "0"
        return "Decimal('%s%s%s')" % (sign, whole, "." + frac if frac else "")
    return _DEC.sub(n, text)


def made_up(d):
    """Whether Witness made this input up: no call in the project, nor one its tests make, has it."""
    return bool(d.get("variant")) or "a variant of" in (d.get("how") or "")


def minor(d):
    """Why a difference is said in the summary and never on a line, or "": the same answer in another form, or only an input that Witness made up."""
    return d.get("minor") or ("same value, different number of decimal places: what gets serialised or shown changes" if precision_only(d) else
                              "only for an edge case Witness made up, not for a call in the project" if d.get("variant") else "")


def precision_only(d):
    """The old and new results differ only in how many decimal places a Decimal carries: same value, different
    text. Worth knowing (it changes what gets serialised) but not a wrong result."""
    a, b = (str(x[-1] if isinstance(x, (list, tuple)) else x) for x in (d.get("before"), d.get("after")))
    whole = lambda t: re.sub(r"(?<![\w.])(-?\d+)\.0+(?![\d.])", r"\1", _dec_norm(t))  # 170.0 == 170 in Python
    texts = lambda t: re.findall(r"""'[^']*'|"[^"]*\"""", _DEC.sub("", t))  # in a text it is another text: a version, a price as printed
    return a != b and texts(a) == texts(b) and whole(a) == whole(b)


def _say(r, other=None, n=0):
    """A result in words. With `other` and n, its value is cut to n characters around the first place the two differ."""
    if n and not HIDE_VALUES:
        a, b = _say(r), _say(other)
        m = re.match(r"(?s)(.*?`)(.*)(`)$", a)
        if not m or len(m.group(2)) <= n:
            return a
        i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b))) - len(m.group(1))
        lo = max(0, i - n // 3) if i > n // 2 else 0
        return m.group(1) + ("…" if lo else "") + m.group(2)[lo:lo + n] + ("…" if len(m.group(2)) > lo + n else "") + "`"
    if HIDE_VALUES:
        return {"raises": "raises an error", "leaves": "leaves a different state"}.get(
            r[0], "does not finish" if r[0] == "hangs" else "returns a different value") + " (values hidden: no OS sandbox on this runner, see SECURITY.md)"
    kind, v = r[0], re.sub(r"\s*\n\s*", " ", str(r[1])).replace("`", "'")  # a value that prints on several lines stays one value, and none ends the code it stands in
    g = re.match(r"^(?:list)?\['yields'(?:, (.*))?\]$", v) if kind == "returns" else None
    if g:  # Witness's own marker for a generator (its first items), not a list the function returned
        return "returns a generator that yields `%s`" % redact(g.group(1) or "nothing") if g.group(1) else \
            "returns a generator that yields nothing"
    it = re.match(r"^iter\[(.*)\]$", v) if kind == "returns" else None
    if it:
        return "returns an iterator over `%s`" % redact(it.group(1)) if it.group(1) else "returns an empty iterator"
    if kind in ("hangs", "ends"):
        return "does not finish in %s" % v if kind == "hangs" else "ends the program"
    return {"raises": "raises `%s`", "leaves": "leaves %s", "prints": "prints `%s`" if v else "prints nothing%s"}.get(kind, "returns `%s`") % redact(v)


def say_pair(before, after, n=80):
    """The two results, cut to n characters around where they first differ: cutting both at the same place can make
    a real difference look like none."""
    a, b = _say(before), _say(after)
    if a != b and len(a) <= n and len(b) <= n:
        return a, b
    i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
    lo = max(0, i - n // 3) if a != b else 0
    def cut(t):  # and still in its backticks
        on, part = t[:lo].count("`") % 2, t[lo:lo + n]
        return ("…" if lo else "") + "`" * on + part + ("…" if len(t) > lo + n else "") + "`" * ((on + part.count("`")) % 2)
    return cut(a), cut(b) if a != b else "something that prints the same but isn't equal"


def say_change(before, after, n=160, now="now"):
    """"returned `1`; now raises `KeyError`": the old and the new result as one fact."""
    past = {"returns": "returned", "raises": "raised", "leaves": "left", "ends": "ended", "prints": "printed", "does": "did"}
    return "%s; %s %s" % (re.sub(r"^\w+", lambda m: past.get(m.group(0), m.group(0)), _say(before, after, n)), now, _say(after, before, n))


def stand_ins(code):
    """What a script or a test replaces with its own version (files, the network, a clock), in words; "". Read from the code: the
    AI's text can leave it out, and a result on a made-up file system reads as one on a real file."""
    code, name = code or "", r"""([\w.]+),\s*["'`](\w+)["'`]"""
    ours = set(re.findall(r"\w+", " ".join(re.findall(r"(?m)^\s*(?:from .*)?\bimport .*", code)))) | {"globalThis", "global", "window"}
    got = re.findall(r"""(?:(?<![\w.])patch\(|\bmock(?:er)?\.patch\(|\.setattr\()\s*["'`](\w+(?:\.\w+)+)["'`]|\.(?:(?:doM|m)ock|stubGlobal)\(\s*["'`]([^"'`]+)|(\bsys\.modules\[[^]]+\]) =""", code)
    got += re.findall(r"(?:patch\.object|\.setattr)\(\s*" + name, code) + re.findall(r"\bspyOn\(" + name + r"\)\s*\.mock[IR]", code)
    got += [x for x in re.findall(r"(?<!\.)\bsetattr\(" + name, code) + re.findall(  # of a module or class it imports, not of its own objects
        r"(?m)^\s*((?:\w+\.)*\w+)\.(\w+) = (?![-\d\"']|True|False|None)", code) if x[0].split(".")[0] in ours]
    got = ["`%s`" % C.clip(".".join(filter(None, x)), 60) for x in dict.fromkeys(got)]
    return "\n\n**Not all of it was real:** the code Witness ran for this puts its own version in place of %s%s." % (
        ", ".join(got[:6]), " and %d more" % (len(got) - 6) if len(got) > 6 else "") if got else ""


def callers_outside(ctx, f, limit=3):
    """"Called from files this pull request doesn't change: `a.py:5`.": who meets the new result. Tests aren't counted."""
    g = (ctx or {}).get("g")
    if not getattr(g, "nodes", None) or ctx.get("changed_files") is None or not isinstance(f.get("id"), int) or f["id"] >= len(g.nodes):
        return ""
    at = [(g.nodes[c]["path"], ln) for c in g.nodes[f["id"]].get("callers") or []
          if g.nodes[c].get("path") not in ctx["changed_files"] and not g.nodes[c].get("test")
          and not re.search(r"(^|/)(tests?/|conftest\.py$)", g.nodes[c]["path"]) for ln in C._call_sites(g, c, f["id"])]
    at = sorted(set(at))
    return " Called from files this pull request doesn't change: %s%s." % (
        ", ".join("`%s:%d`" % x for x in at[:limit]), " and %d more places" % (len(at) - limit) if len(at) > limit else "") if at else ""


def source(root, rev, path, qual):
    """The function's source at rev (None: the working copy), or ""."""
    text = C._show(root, "%s:%s" % (rev, path)) if rev else "\n".join(C._lines(root, path))
    f = next((x for x in C.scan_file(path, text or "")["funcs"] if x["qual"] == qual), None)
    return "\n".join((text or "").splitlines()[f["start"] - 1:f["end"]]) if f else ""


def short_call(ctx, d):
    """The call as a person would write it: without the arguments both versions give a default of the same value."""
    f, objects = d["fn"], []
    hide = lambda m: objects.append(m.group(0)) or "OBJECT%d_" % (len(objects) - 1)
    try:
        text = re.sub(r"<[\w.<>]+ object>", hide, d["call"])
        call = ast.parse(text, mode="eval").body
        same = None
        for ref in (ctx["base"], None):
            qual = ctx["g"].nodes[f["id"]].get("qual") or f["name"]
            a = ast.parse(textwrap.dedent(source(ctx["root"], ref, f["path"], qual))).body[0].args
            has = {(x.arg, ast.dump(v)) for x, v in [*zip((a.posonlyargs + a.args)[::-1], a.defaults[::-1]), *zip(a.kwonlyargs, a.kw_defaults)] if v}
            same = has if same is None else same & has
        kept = [ast.get_source_segment(text, x) for x in call.args] + [
            ("%s=" % k.arg if k.arg else "**") + ast.get_source_segment(text, k.value) for k in call.keywords if (k.arg, ast.dump(k.value)) not in same]
        text = "%s(%s)" % (ast.get_source_segment(text, call.func), ", ".join(kept)) if len(kept) < len(call.args) + len(call.keywords) else text
        return re.sub(r"OBJECT(\d+)_", lambda m: objects[int(m.group(1))], text)
    except (SyntaxError, ValueError, AttributeError, IndexError, KeyError, TypeError):
        return d["call"]  # not a call that can be read


def call_words(call):
    """A call as a developer reads it: a real call in backticks; a named check ("collect: zero_tax") in words."""
    m = re.match(r"^([\w.]+): (\w+)$", str(call))
    if m and m.group(2) == "signature_default":  # the defaults themselves, compared old against new
        return "a call to `%s` that relies on its default arguments" % m.group(1)
    return "Witness's test input `%s` for `%s`" % (m.group(2), m.group(1)) if m else "`%s`" % call


def caveats(ctx, d):
    """Who meets the new result, and what about this run may be Witness's own doing."""
    out = callers_outside(ctx, d["fn"])
    if d.get("via"):
        out += " `%s` calls `%s`, which is what this change touched." % (d["via"], d["fn"]["name"])
    both = "%s %s" % (d["before"], d["after"])
    gone = [p for p in SB.local_secrets(os.path.realpath(ctx["root"])) if re.search(r"(?<![\w.-])%s(?![\w.-])" % re.escape(
        os.path.basename(p)), both)] if re.search(r"FileNotFoundError|PermissionError|No such file", both) else []
    if gone:
        out += "\n\n**Witness hides `%s` from the code it runs**, because it can hold credentials and git doesn't have it, so this result may be Witness's doing." % os.path.basename(gone[0])
    if d.get("blocked"):
        out += "\n\n**Witness blocks writing files, starting programs and the network**, and this call tried one of them, so its result may be Witness's doing."
    return out


def comment_for(ctx, d):
    """A difference the runs showed, in a pull request that says it keeps behaviour, reviewed without AI."""
    f, differing = d["fn"], max(d.get("differing") or 1, len([x for x in d.get("examples") or [] if x[1] != x[2]]))
    tried = max(d["tried"], differing)
    body = ("🟠 **Behaviour changed** in `%s` (Witness ran both versions, no AI): for %s, the old code %s and "
            "this change %s.\n\nThe input is %s. If this change isn't intended, it's a bug. Witness ran %d "
            "input%s on both versions; %d of them behave%s differently.%s") % (
        f["name"], call_words(d["call"]), _say(d["before"]), _say(d["after"]), d["how"], tried,
        "" if tried == 1 else "s", differing, "s" if differing == 1 else "", caveats(ctx, d))
    return {"path": f["path"], "line": f["line"], "side": "RIGHT", "body": body, "kind": "behaviour-change", "risk": 8000,
            "key": "%s::%s::diff" % (f["path"], f["name"]), "fn": sorted({f["name"], f["name"].split(".")[-1]})}


# ---- one finding for each function -----------------------------------------------------------------
# It holds every difference seen in it: "examples" [(call, old, new, what the old left behind, what the new did)] and "of"
# {call: where that input came from}.

def examples(d):
    return d.get("examples") or [(d["call"], d["before"], d["after"], "", "")]


def where_from(d):
    return {"how": d.get("how"), "via": d.get("via"), "variant": bool(d.get("variant"))}


def together(*found):
    """The findings of the runs, one for each function: the first one's input is the one shown. An input both versions refuse with
    a TypeError (only the wording differs), and one the change's new parameters no longer take, are no findings."""
    by, refuses = {}, lambda r: str(r[0]) == "raises" and str(r[1]).startswith("TypeError")
    for d in sorted((d for ds in found for d in ds), key=lambda d: (bool(d.get("minor") or precision_only(d)), bool(minor(d)))):  # another form never leads a real change
        if no_old_result(d["before"]) or refuses(d["after"]) and (refuses(d["before"]) or d["fn"].get("sigChanged") and CANT_CALL.search(str(d["after"][1]))):
            continue
        new = d["fn"]["id"] not in by
        at = by.setdefault(d["fn"]["id"], dict(d))
        if not new:
            have = {x[0] for x in examples(at)}
            at["of"] = dict({x[0]: d.get("of", {}).get(x[0]) or where_from(d) for x in examples(d)},
                            **{x[0]: at.get("of", {}).get(x[0]) or where_from(at) for x in examples(at)})
            at["examples"] = examples(at) + [x for x in examples(d) if x[0] not in have]
            at["tried"] = at.get("tried", 1) + d.get("tried", 1)
            at["differing"] = at.get("differing", 1) + len(at["examples"]) - len(have)
    return list(by.values())


CANT_CALL = re.compile(r"unexpected keyword argument '(\w+)'|takes (?:\w+ )*\d+ positional arguments? but|missing \d+ required|"
                       r"has no attribute '(\w+)'|cannot import name '(\w+)'|No module named|is not a function|"
                       r"does not provide an export named '?(\w+)|Cannot find module|Failed to resolve import")


BROKEN = re.compile(r"(Type|Attribute|Name|UnboundLocal|Import|ModuleNotFound|NotImplemented|Recursion)Error\b")  # it didn't refuse, it broke


def lets_in(d):
    """The run in which a check on who may go on, or on a signature, refused (False or an error) and now says True, or None. Not
    where its parameters changed: the same call may mean something else now."""
    from .detectors import decides_access
    return next((x for x in examples(d) if str(x[2][0]) in ("returns", "ok") and str(x[2][1]) == "True" and (
        str(x[1][0]) == "raises" and not BROKEN.match(str(x[1][1])) or str(x[1][1]) == "False")), None) \
        if decides_access(d["fn"]["name"].split(".")[-1]) and not d.get("blocked") and not d["fn"].get("otherCall") else None


def no_old_result(before):
    """Whether the old version could not even take the call: it has no such parameter."""
    return before[0] == "raises" and str(before[1]).startswith("TypeError") and bool(CANT_CALL.search(str(before[1])))
