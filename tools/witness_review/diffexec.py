"""Differential execution: run a changed function's old and new versions on inputs taken from the code, and
report any input where they behave differently. No AI.

Inputs come from the repository itself: calls to the function with literal arguments (in tests and callers),
and the same calls with one argument swapped for a value the function's own code names (a string it compares
against, a number it checks, None if it tests for None). So every input is one the code already uses or is
written to handle, and the old version tells us what the answer used to be: no AI-written oracle.

Only functions whose code (and what it calls, three steps deep) does no I/O are run, in a separate process that
the operating system stops from using the network or writing outside temporary folders (see sandbox.py), with
file writes, deletes and new processes also blocked inside the process.

Python only, module-level functions, for now.
"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap

from . import codemap as C, sandbox as SB

MAX_CASES = 60
TIMEOUT = 60

RUNNER = SB.IMPORTS + r'''
import ast, builtins, dis, hashlib, importlib, json, os, re, signal, socket, subprocess, sys, threading
root, hit, barred, before, late, more = os.getcwd(), [0], [False], [0], [False], [False]
def _no(*a, **k):
    barred[0] = True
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
    if more[0] and not hit[0]:  # the changed function wasn't reached yet: whether it is decides if this call counts
        more[0] = False
        return signal.setitimer(signal.ITIMER_REAL, 1.5)
    late[0] = True
    raise TimeoutError("witness: call took too long")
signal.signal(signal.SIGALRM, _alarm)
def _repr(v):
    s = re.sub(r" at 0x[0-9a-fA-F]+", "", repr(v).replace(os.getcwd(), "<repo>"))  # exactly what the code returned (Decimal('1.00') stays so)
    # past 300 characters keep a fingerprint of the rest, so values differing further on don't compare equal
    # (hashlib, not hash(): hash() differs in every process, so the old and new runs would never match)
    return s if len(s) <= 300 else s[:300] + "…#" + hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:8]
spec = json.loads(sys.argv[1])
out, ran = [], []
short, first, last = spec["watch"][1:]
at = os.path.realpath(spec["watch"][0])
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
    for part in spec["name"].split("."):
        fn = getattr(fn, part)
    if outside():
        raise ImportError(outside())
except BaseException as e:
    print(json.dumps({"import": "%s: %s" % (type(e).__name__, str(e)[:200])}))
    sys.exit(0)
for args_src, kw_src in spec["cases"]:
    before[0] = max(before[0], hit[0])  # what it gave earlier can be kept (a table, a cache) and be in this result
    hit[0] = barred[0] = 0
    for watch in (_seen, None):  # watched, a call of many small ones takes far longer: one that ran out of time runs again alone
      try:
        args, kw = ast.literal_eval(args_src), ast.literal_eval(kw_src)
        late[0], more[0] = False, bool(watch)
        signal.setitimer(signal.ITIMER_REAL, 0.5 if watch else 2)  # sixty seconds for all: a call that hangs must not use them twice
        sys.setprofile(watch); threading.setprofile(watch)
        try:
            r = fn(*args, **kw)
            import inspect, asyncio, itertools
            if inspect.iscoroutine(r):  # what a caller gets is the awaited value, not the coroutine object
                r = asyncio.run(r)
            elif inspect.isgenerator(r):
                r = ["yields"] + list(itertools.islice(r, 50))
        finally:
            sys.setprofile(None); threading.setprofile(None)
            signal.alarm(0)
        res = ["ok", _repr(r)]
        hit[0] = hit[0] and (hit[0] if watch else 2)
      except BaseException as e:
        res, tb = ["raises", type(e).__name__], e.__traceback__
        while tb:  # its own `raise` inside a `with` or `try`: the last instruction is the clean-up, not the raise
            c, tb, at_op = tb.tb_frame.f_code, tb.tb_next, tb.tb_lasti
            if hit[0] and c.co_name == short and first <= c.co_firstlineno <= last and dis.opname[c.co_code[at_op]] == "RAISE_VARARGS":
                hit[0] = 2
      if not late[0]:  # not by its result: code that catches every error can turn the alarm into an answer
        break
    out.append(res)
    ran.append([hit[0], bool(barred[0]), before[0]])
print(json.dumps({"results": out, "ran": ran}))
'''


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


def _named_values(src):
    """Constants a function's code names (strings, numbers, None, booleans), without its docstring."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    fn = tree.body[0] if tree.body else None
    body = fn.body[1:] if fn and getattr(fn, "body", None) and isinstance(fn.body[0], ast.Expr) and \
        isinstance(getattr(fn.body[0], "value", None), ast.Constant) and isinstance(fn.body[0].value.value, str) \
        else (fn.body if fn else [])
    vals = []
    for stmt in body:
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


def _does_io(ctx, fid, depth=3):
    """True if the function, or what it calls (up to depth steps), has a line that does I/O."""
    from . import design as DZ
    g, root = ctx["g"], ctx["root"]
    callees = {}
    for a, b in g.edges:
        callees.setdefault(a, set()).add(b)
    seen, frontier = {fid}, {fid}
    for _ in range(depth + 1):
        for x in frontier:
            n = g.nodes[x]
            if n.get("kind") != "fn" or not n.get("path"):
                continue
            lines = C._lines(root, n["path"])
            body = "\n".join(lines[n["line"] - 1:n["end"]])
            if DZ.io_lines(body, g.files.get(n["path"], {}).get("lang")):
                return True
        frontier = {c for x in frontier for c in callees.get(x, ()) if c not in seen}
        seen |= frontier
    return False


def _top_level_io(root, path):
    """True if importing the module would do I/O (a line outside any function or class body that does)."""
    return _top_level_io_text("\n".join(C._lines(root, path)))


def _parses(text):
    try:
        ast.parse(text)
        return True
    except (SyntaxError, ValueError):
        return False


def _top_level_io_text(text):
    from . import design as DZ
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return True
    top = "\n".join(ast.get_source_segment(text, s) or "" for s in tree.body
                    if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    return bool(DZ.io_lines(top, "python"))


def _run(cwd, spec, python=None):
    from . import replay as R
    try:
        cwd = R.twin(cwd)
        with SB.Box() as b:
            code, out, err = b.run([python or os.environ.get("WITNESS_PYTHON") or sys.executable, "-I", "-c", RUNNER,
                                    json.dumps(spec)], cwd, TIMEOUT, extra={"PYTHONHASHSEED": "0"})
        if code is None:
            raise subprocess.TimeoutExpired("the run", TIMEOUT)
        out = out.strip()
        return json.loads(out.splitlines()[-1]) if out else {"import": err[-300:]}
    except (subprocess.TimeoutExpired, ValueError, IndexError) as e:
        return {"import": "did not finish: %s" % type(e).__name__}


def _show(args, kw, name):
    parts = [repr(a) for a in args] + ["%s=%r" % (k, v) for k, v in kw.items()]
    return "%s(%s)" % (name, ", ".join(parts))


def check(ctx, python=None):
    """[{fn, call, before, after, how, tried}] for changed Python functions whose old and new versions behave
    differently on an input taken from the code. Also returns notes on what was skipped and why."""
    g, root, base = ctx["g"], ctx["root"], ctx["base"]
    py_files = [p for p, i in g.files.items() if i.get("lang") == "python"]
    found, notes, wt = [], [], None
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
            if not _parses("\n".join(C._lines(root, f["path"]))):
                notes.append("%s: not run" % name)
                log(f, "not run", "Witness's own Python (%d.%d) can't read this file's syntax" % sys.version_info[:2])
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
                wt = tempfile.mkdtemp(prefix="witness-diff-")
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
            differs, varies, more = False, False, []
            if was["results"] != head["results"]:  # a fact only when each version gives its own result every time: an
                # address, a random value or the time (hence old, then new, in turns) is no change
                more = [_run(*x, python).get("results") or [] for _ in "12" for x in sides]
            ran = list(zip(was["ran"], head["ran"]))  # what each input did with the changed function itself, old and new
            count, hidden = sum(o[:2] == w[:2] == [2, False] for o, w in ran), False
            parts = lambda rs: [re.findall(r"\w+|\W", str(r[1])) for r in rs]
            for k, ((args, kw, how), b, a) in enumerate(zip(cs, was["results"], head["results"])):
                olds, news = [b] + [r for x in more[::2] for r in x[k:k + 1]], [a] + [r for x in more[1::2] for r in x[k:k + 1]]
                sure = len(olds) == len(news) == 3 and (olds == [b] * 3 and news == [a] * 3 or  # or one always returns, whatever the value
                                                        b[0] != a[0] and {x[0] for x in olds} == {b[0]} and {x[0] for x in news} == {a[0]})
                if len(olds) == len(news) == 3 and not sure and b != a and a[0] == b[0]:  # a time or an id beside a value that did change
                    apart = lambda o, n: len({len(x) for x in parts(o + n)}) == 1 and any(
                        len(set(p[:len(o)])) == len(set(p[len(o):])) == 1 and p[0] != p[-1] for p in zip(*parts(o + n)))
                    if apart(olds, news):  # once more: of many random parts, one can come out so by chance
                        late = [_run(*x, python).get("results") or [] for _ in "123" for x in sides]
                        olds, news = olds + [r for x in late[::2] for r in x[k:k + 1]], news + [r for x in late[1::2] for r in x[k:k + 1]]
                        sure = len(olds) == len(news) == 6 and apart(olds, news)
                (o, o_barred, o_before), (w, w_barred, w_before) = ran[k]
                if entry not in changed and not max(o, w) and max(o_before, w_before) and alone(f):  # its caller is as it was: what differs is what this one gave before
                    o, w = o_before, w_before
                ours = o_barred != w_barred and (b if o_barred else a)[0] == "raises"  # the error is Witness's, for a blocked write
                hidden, mine = hidden or ours and b != a, max(o, w) > 0 and not ours
                varies = varies or b != a and mine and not sure
                if b != a and sure and mine:  # not the caller's own change
                    found.append({"fn": f, "call": _show(args, kw, en["name"]), "before": b, "after": a, "how": how,
                                  "tried": len(cs), "blocked": o_barred != w_barred, "via": en["name"] if entry != f["id"] else None})
                    differs = True
                    break  # one input per function is enough to show it
            log(f, *(("not run", "both ran, but its result differs from run to run, so they can't be compared") if varies and not differs else
                     ("differs", "%d input%s" % (len(cs), "" if len(cs) == 1 else "s")) if differs else
                     ("not run", "one version writes files, starts programs or uses the network, which Witness blocks") if hidden else
                     ("same", "%d input%s" % (count, "" if count == 1 else "s")) if count else
                     ("not run", "none of the %d calls Witness tried got a result from it in both versions" % len(cs))))
    finally:
        if wt:
            C.worktree_remove(root, wt)
    return found, notes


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


def precision_only(d):
    """The old and new results differ only in how many decimal places a Decimal carries: same value, different
    text. Worth knowing (it changes what gets serialised) but not a wrong result."""
    a, b = str(d.get("before")), str(d.get("after"))
    whole = lambda t: re.sub(r"(?<![\w.])(-?\d+)\.0+(?![\d.])", r"\1", _dec_norm(t))  # 170.0 == 170 in Python
    return a != b and whole(a) == whole(b)


def plain(text):
    """The judge's words for a developer: its experiments are runs, not "probes"."""
    t = re.sub(r"\b[Tt]he probes? (showed|show)\b", "Running it \\1", str(text or ""))
    return re.sub(r"\b([Pp])robes?\b", lambda m: "run" if m.group(1) == "p" else "Run", t)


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
            r[0], "returns a different value") + " (values hidden: no OS sandbox on this runner, see SECURITY.md)"
    kind, v = r[0], re.sub(r"\s*\n\s*", " ", str(r[1]))  # a value that prints on several lines stays one value
    m = re.match(r"^tuple\['(err|raised|error|ok|returned)', (.*)\]$", v) if kind == "returns" else None
    if m:  # an AI-written probe reports ('ok', value) or ('err', 'TypeError'): say it as the function did
        kind, v = ("raises", m.group(2).strip("'")) if m.group(1) in ("err", "raised", "error") else ("returns", m.group(2))
    v = re.sub(r"tuple\['(?:ok|returned)', ([^\[\]]*?)\]", r"\1", v)  # the same inside a list of probe results
    v = re.sub(r"tuple\['(?:err|raised|error)', '([^']*)'\]", r"raises \1", v)
    g = re.match(r"^(?:list)?\['yields'(?:, (.*))?\]$", v) if kind == "returns" else None
    if g:  # Witness's own marker for a generator (its first items), not a list the function returned
        return "returns a generator that yields `%s`" % redact(g.group(1) or "nothing") if g.group(1) else \
            "returns a generator that yields nothing"
    it = re.match(r"^iter\[(.*)\]$", v) if kind == "returns" else None
    if it:
        return "returns an iterator over `%s`" % redact(it.group(1)) if it.group(1) else "returns an empty iterator"
    return {"raises": "raises `%s`", "leaves": "leaves %s"}.get(kind, "returns `%s`") % redact(v)


def say_pair(before, after, n=80):
    """The two results, cut to n characters around where they first differ: cutting both at the same place can make
    a real difference look like none."""
    a, b = _say(before), _say(after)
    if len(a) <= n and len(b) <= n:
        return a, b
    i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
    lo = max(0, i - n // 3)
    cut = lambda t: ("…" if lo else "") + t[lo:lo + n] + ("…" if len(t) > lo + n else "")
    return cut(a), cut(b)


def say_change(before, after, n=160, now="now"):
    """"returned `1`; now raises `KeyError`": the old and the new result as one fact."""
    past = {"returns": "returned", "raises": "raised", "leaves": "left"}
    return "%s; %s %s" % (re.sub(r"^\w+", lambda m: past.get(m.group(0), m.group(0)), _say(before, after, n)), now, _say(after, before, n))


def _entries(r):
    """The dict a script returned, from its printed form; {} for anything else."""
    text = re.sub(r"\b(?:list|tuple)\[", "[", str(r[1])) if r[0] == "returns" and str(r[1]).startswith("{") else ""
    for quote in "'\"":  # a long text ends in its fingerprint, its own quote cut off
        try:
            v = ast.literal_eval(re.sub(r"(…#[0-9a-f]{8})", r"\1" + quote, text))
            return v if isinstance(v, dict) else {}
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            continue
    return {}


def table(was, now, rows=8):
    """What differs between two scripts' results, entry by entry, as a table; "" when they aren't dicts or only long values differ (a
    file's text, a list of lines). What is the same in both, and what a script read to find its way, is no evidence."""
    out, gone = [], object()
    def walk(name, a, b):
        if isinstance(a, dict) and isinstance(b, dict):
            for k in dict.fromkeys([*a, *b]):
                walk(name + [str(k)], a.get(k, gone), b.get(k, gone))
        elif a != b and max(len(str(a)), len(str(b))) <= 200:
            out.append([", ".join(name)] + ["(not there)" if x is gone else x if isinstance(x, str) and x[:1] in ("'", '"') else repr(x) for x in (a, b)])
    old, new = _entries(was), _entries(now)
    walk([], old, new if old and new else old)
    cell = lambda t: redact(re.sub(r"\s+", " ", t)).replace("|", "\\|").replace("`", "'")
    return "" if not out else "| | old code | this change |\n|---|---|---|\n" + "\n".join(
        "| %s | `%s` | `%s` |" % tuple(map(cell, x)) for x in out[:rows]) + ("\n\nAnd %d more." % (len(out) - rows) if len(out) > rows else "")


READS = re.compile(r"\bopen\(|\.read_text\(|\.walk\(|\bglob\b|\.listdir\(|\.scandir\(")


def experiments(j):
    """(its code, what it showed) for each of the AI's experiments worth a developer's time: one that read the project's files and
    showed no other difference is the AI's own homework."""
    shown = [(src, table(was, now) or ("" if READS.search(src) else "It %s." % say_change(was, now, 600))) for src, was, now in j.get("probes") or []]
    return [] if HIDE_VALUES else [x for x in shown if x[1]]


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


def short_call(ctx, d):
    """The call as a person would write it: without the arguments both versions give a default of the same value."""
    from .judge import _code
    f, objects = d["fn"], []
    hide = lambda m: objects.append(m.group(0)) or "OBJECT%d_" % (len(objects) - 1)
    try:
        text = re.sub(r"<[\w.<>]+ object>", hide, d["call"])
        call = ast.parse(text, mode="eval").body
        same = None
        for ref in (ctx["base"], None):
            qual = ctx["g"].nodes[f["id"]].get("qual") or f["name"]
            a = ast.parse(textwrap.dedent(_code(ctx["root"], ref, f["path"], qual))).body[0].args
            has = {(x.arg, ast.dump(v)) for x, v in [*zip((a.posonlyargs + a.args)[::-1], a.defaults[::-1]), *zip(a.kwonlyargs, a.kw_defaults)] if v}
            same = has if same is None else same & has
        kept = [ast.get_source_segment(text, x) for x in call.args] + [
            ("%s=" % k.arg if k.arg else "**") + ast.get_source_segment(text, k.value) for k in call.keywords if (k.arg, ast.dump(k.value)) not in same]
        text = "%s(%s)" % (ast.get_source_segment(text, call.func), ", ".join(kept)) if len(kept) < len(call.args) + len(call.keywords) else text
        return re.sub(r"OBJECT(\d+)_", lambda m: objects[int(m.group(1))], text)
    except (SyntaxError, ValueError, AttributeError, IndexError, KeyError, TypeError):
        return d["call"]  # not a call that can be read


def is_script(call):
    return bool(re.match(r"^script \d+$", str(call)))


def call_words(call):
    """A call as a developer reads it: a real call in backticks; a named check ("collect: zero_tax") in words."""
    if is_script(call):
        return "the short script below"
    m = re.match(r"^([\w.]+): (\w+)$", str(call))
    if m and m.group(2) == "signature_default":  # the defaults themselves, compared old against new
        return "a call to `%s` that relies on its default arguments" % m.group(1)
    return "Witness's test input `%s` for `%s`" % (m.group(2), m.group(1)) if m else "`%s`" % call


def _others_named(ctx, f, why):
    """The project's functions, other than f, that a finding's sentence names."""
    g = (ctx or {}).get("g")
    names = {n["name"].split(".")[-1] for n in getattr(g, "nodes", []) if n.get("kind") == "fn" and not n.get("test")} if g else set()
    said = re.findall(r"`?\b([A-Za-z_]\w*)\b(`|\()?", why)
    return sorted({x for x, code in said if x in names and x != f["name"].split(".")[-1] and ("_" in x or code)})[:3]


def comment_for(ctx, d):
    import hashlib
    f = d["fn"]
    # one count for the whole comment, counting the differing examples it lists, and no claim of where the other
    # inputs came from: the input above says its own source, and inputs from several stages can be mixed
    differing = max(d.get("differing") or 1, len([x for x in d.get("examples") or [] if x[1] != x[2]]))
    tried = max(d["tried"], differing)
    body = ("🟠 **Behaviour changed** in `%s` (Witness ran both versions, no AI): for %s, the old code %s and "
            "this change %s.\n\nThe input is %s. If this change isn't intended, it's a bug. Witness ran %d "
            "input%s on both versions; %d of them behave differently.") % (
        f["name"], call_words(d["call"]), _say(d["before"]), _say(d["after"]), d["how"], tried,
        "" if tried == 1 else "s", differing)
    if is_script(d["call"]) and not HIDE_VALUES and table(d["before"], d["after"]):
        body = body.replace("the old code %s and this change %s." % (_say(d["before"]), _say(d["after"])), "this differs:\n\n" + table(d["before"], d["after"]), 1)
    if is_script(d["call"]):
        body = re.sub(r"\n\nThe input is .*", "\n\nThe script is an experiment the AI wrote to check a reviewer's concern.", body, flags=re.S)
    j = d.get("judge") or {}
    tests = experiments(j)
    if j.get("verdict") == "bug":  # the AI review's finding, confirmed by this run: lead with the AI's reason
        # a side effect of a change the author described: theirs to weigh, shown with its evidence, never a 🔴
        mark = "⚠️ **Side effect of the change you described**" if j.get("stated") else "🔴 **Bug (AI review)**"
        why, old = C.clip(plain(j.get("why") or j.get("prosecuted")), 700), "🟠 **Behaviour changed** in `%s` (Witness ran both versions, no AI):" % f["name"]
        led = not HIDE_VALUES and call_words(d["call"]) == "`%s`" % d["call"]
        if led:  # the first line is what the run showed, for anyone to check; what it means is the AI's, and said to be
            body = "%s in `%s`: `%s` %s\n\n**Why it matters (AI%s):** %s\n\n%s" % (
                mark, f["name"], C.clip(d["call"], 200), say_change(d["before"], d["after"]), "; it also ran the experiment%s below" % (
                    "s" if len(tests) > 1 else "") if tests else "", why, body.split("\n\n", 1)[1])
        else:
            body = body.replace(old, mark + " in `%s`: %s\n\nWitness ran both versions:" % (f["name"], why), 1)
        body = body.replace(" If this change isn't intended, it's a bug.", "", 1)
    from .judge import no_old_result
    if no_old_result(d["before"]):
        body += " The old code can't take this call, so there is no old result to compare: what it should do is the AI's reading."
    others = _others_named(ctx, f, str(j.get("why") or "")) if j.get("verdict") == "bug" and not led else []
    if others:  # the headline is about a caller, the run is of this function: say which is which
        body += " Witness ran `%s`; what follows for %s is the AI's reading." % (f["name"], ", ".join("`%s`" % x for x in others))
    body += callers_outside(ctx, f)
    if j.get("verdict") == "unsure":
        # the AI check ran its probes and could not call it a bug: a fact to know, not an alarm
        body = "\U0001f7e1" + body[1:] + "\n\nWitness's AI check couldn't tell whether this is intended: %s" % j.get("why", "")
    script = (d.get("recheck") or {}).get("script")
    if script and j.get("verdict") == "bug":  # one call can depend on those before it: what was run, to run again
        body += "\n\n<details><summary>The script Witness ran (<code>PROBE()</code> on both versions)</summary>\n\n" \
            "```python\n%s\n```\n\n</details>" % redact(script.strip()[:3000])
    for src, saw in tests if j.get("verdict") == "bug" else []:
        body += "\n\n<details><summary>An experiment the AI wrote to test its reason (<code>PROBE()</code>, twice on each version)</summary>\n\n" \
            "%s\n\n```python\n%s\n```\n\n</details>" % (saw, redact(src.strip()[:3000]))
    if d.get("via"):
        body += " `%s` calls `%s`, which is what this change touched." % (d["via"], f["name"])
    gone = [p for p in SB.local_secrets(os.path.realpath(ctx["root"])) if re.search(r"(?<![\w.-])%s(?![\w.-])" % re.escape(os.path.basename(p)), "%s %s" % (d["before"], d["after"]))] if re.search(
        r"FileNotFoundError|PermissionError|No such file", "%s %s" % (d["before"], d["after"])) else []
    if gone:
        body += "\n\n**Witness hides `%s` from the code it runs**, because it can hold credentials and git doesn't have it, so this result may be Witness's doing." % os.path.basename(gone[0])
    if d.get("blocked"):
        body += "\n\n**Witness blocks writing files, starting programs and the network**, and this call tried one of them, so its result may be Witness's doing."
    key = "%s::%s::diff::%s" % (f["path"], f["name"], hashlib.sha1((d["call"] + repr(d["after"])).encode()).hexdigest()[:8])
    fact = {"fact": "`%s` %s" % (C.clip(d["call"], 90).replace("`", "'"), say_change(d["before"], d["after"], 60)),
            "why": plain(j.get("why") or j.get("prosecuted"))} if j.get("verdict") == "bug" and led else {}
    return {**fact, "path": f["path"], "line": f["line"], "side": "RIGHT", "body": body, "key": key, "kind": "behaviour-bug" if (d.get("judge") or {}).get("verdict") == "bug" else "behaviour-change", "risk": 8000,
            "fn": sorted({f["name"], f["name"].split(".")[-1]})}
