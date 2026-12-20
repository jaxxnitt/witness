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

from . import codemap as C, sandbox as SB

MAX_CASES = 60
TIMEOUT = 60

RUNNER = r'''
import ast, builtins, importlib, json, os, re, signal, socket, subprocess, sys
root = os.getcwd()
sys.path[:0] = [root, os.path.join(root, "src")]
def _no(*a, **k):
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
    raise TimeoutError("witness: call took too long")
signal.signal(signal.SIGALRM, _alarm)
def _repr(v):
    s = re.sub(r" at 0x[0-9a-fA-F]+", "", repr(v))  # exactly what the code returned (Decimal('1.00') stays so)
    # past 300 characters keep a fingerprint of the rest, so values differing further on don't compare equal
    return s if len(s) <= 300 else s[:300] + "…#%08x" % (hash(s) & 0xffffffff)
spec = json.loads(sys.argv[1])
out = []
try:
    fn = importlib.import_module(spec["module"])
    for part in spec["name"].split("."):
        fn = getattr(fn, part)
except BaseException as e:
    print(json.dumps({"import": "%s: %s" % (type(e).__name__, str(e)[:200])}))
    sys.exit(0)
for args_src, kw_src in spec["cases"]:
    try:
        args, kw = ast.literal_eval(args_src), ast.literal_eval(kw_src)
        signal.alarm(2)
        try:
            r = fn(*args, **kw)
            import inspect, asyncio, itertools
            if inspect.iscoroutine(r):  # what a caller gets is the awaited value, not the coroutine object
                r = asyncio.run(r)
            elif inspect.isgenerator(r):
                r = ["yields"] + list(itertools.islice(r, 50))
        finally:
            signal.alarm(0)
        out.append(["ok", _repr(r)])
    except BaseException as e:
        out.append(["raises", type(e).__name__])
print(json.dumps({"results": out}))
'''


def _module(path):
    p = path[:-3] if path.endswith(".py") else path
    if p.startswith("src/"):
        p = p[4:]
    p = p.replace("/", ".")
    return p[:-9] if p.endswith(".__init__") else p


def _literal(node):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return _NO


_NO = object()


def _calls_with_literals(root, files, name):
    """Argument lists (args, kwargs) of calls to `name` anywhere in the repository, where every argument is a
    literal. Returns [((args...), {kw}), where]."""
    out, seen = [], set()
    for p in files:
        try:
            tree = ast.parse("\n".join(C._lines(root, p)))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            callee = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if callee != name or any(isinstance(a, ast.Starred) for a in node.args) or \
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
                    add(args[:i] + (v,) + args[i + 1:], kw, "the call at %s, with %r, a value the code names" % (where, v))
        for k, a in kw.items():
            for v in named:
                if v != a and _same_kind(a, v):
                    add(args, dict(kw, **{k: v}), "the call at %s, with %s=%r, a value the code names" % (where, k, v))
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
    try:
        r = subprocess.run(SB.wrap([python or os.environ.get("WITNESS_PYTHON") or sys.executable, "-I", "-c", RUNNER,
                                    json.dumps(spec)], read=[cwd]), cwd=cwd,
                           capture_output=True, text=True, timeout=TIMEOUT, env=SB.env())
        return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"import": r.stderr[-300:]}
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
    ledger = ctx.setdefault("ledger", [])

    def log(f, outcome, reason=""):
        ledger.append({"path": f["path"], "name": g.nodes[f["id"]].get("qual") or g.nodes[f["id"]]["name"],
                       "outcome": outcome, "reason": reason, "by": "inputs from the code"})
    try:
        for f in ctx["facts"]:
            n = g.nodes[f["id"]]
            if f["status"] != "M" or not f["path"].endswith(".py"):
                continue
            name = n["name"]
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
            spec = {"module": _module(en["path"]), "name": _callable(root, en),
                    "cases": [[repr(tuple(a)), repr(kw)] for a, kw, _ in cs]}
            head = _run(root, spec, python)
            if wt is None:
                wt = tempfile.mkdtemp(prefix="witness-diff-")
                try:
                    C.worktree_add(root, wt, base)
                except C.GitError as e:
                    notes.append(str(e))
                    log(f, "not run", str(e))
                    break
            was = _run(wt, spec, python)
            if "results" not in head or "results" not in was:
                why = (head.get("import") or was.get("import") or "")[:160]
                notes.append("%s: could not run (%s)" % (name, why))
                if "results" in was:  # ran on the base, not on this change: the change itself stopped the check
                    log(f, "regressed", head.get("import", "")[:200])
                else:
                    log(f, "not run", why)
                continue
            differs = False
            for (args, kw, how), b, a in zip(cs, was["results"], head["results"]):
                if b != a:
                    found.append({"fn": f, "call": _show(args, kw, en["name"]), "before": b, "after": a, "how": how,
                                  "tried": len(cs), "via": en["name"] if entry != f["id"] else None})
                    differs = True
                    break  # one input per function is enough to show it
            log(f, "differs" if differs else "same", "%d input%s" % (len(cs), "" if len(cs) == 1 else "s"))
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
    seen, frontier = {fid}, [fid]
    for _ in range(depth + 1):
        for x in frontier:
            n = g.nodes[x]
            if n.get("kind") == "fn" and not n.get("test") and n.get("path", "").endswith(".py") and \
                    _callable(root, n):
                seeds = _calls_with_literals(root, py_files, n["name"])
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
_SECRET_ASSIGN = re.compile(r"(?i)\b(\w*(?:token|secret|passw(?:or)?d|api[_-]?key|access[_-]?key|private[_-]?key|"
                            r"credential)\w*)['\"]?\s*[=:]\s*['\"]?(?!\[redacted)([^\s'\"\\,;|}]{6,})")


def redact(text):
    """Values that look like secrets, replaced by a visible marker (never dropped or shortened silently). Applied when
    showing values, after comparing them, so a redacted value never makes two results look the same."""
    from .detectors import SECRETS, CRED_URL
    for rx in SECRETS[:-1]:
        text = rx.sub(REDACTED, text)
    text = CRED_URL.sub(lambda m: m.group(0).replace(":" + m.group(2) + "@", ":" + REDACTED + "@"), text)
    return _SECRET_ASSIGN.sub(lambda m: m.group(0).replace(m.group(2), REDACTED), text)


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
    return a != b and _dec_norm(a) == _dec_norm(b)


def _say(r):
    if HIDE_VALUES:
        return {"raises": "raises an error", "leaves": "leaves a different state"}.get(
            r[0], "returns a different value") + " (values hidden: no OS sandbox on this runner, see SECURITY.md)"
    return {"raises": "raises `%s`", "leaves": "leaves %s"}.get(r[0], "returns `%s`") % redact(str(r[1]))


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


def comment_for(ctx, d):
    import hashlib
    f = d["fn"]
    body = ("🟠 **Behaviour changed** in `%s` (Witness ran both versions, no AI): for `%s`, the old code %s and "
            "this change %s.\n\nThe input is %s. If this change isn't intended, it's a bug. Witness tried %d "
            "input%s taken from the code; this is the first that differs.") % (
        f["name"], d["call"], _say(d["before"]), _say(d["after"]), d["how"], d["tried"],
        "" if d["tried"] == 1 else "s")
    if d.get("by") == "replay":
        body = body.replace("taken from the code", "recorded from this project's own tests")
    j = d.get("judge") or {}
    if j.get("verdict") == "bug":  # the AI review's finding, confirmed by this run: lead with the AI's reason
        body = body.replace("🟠 **Behaviour changed** in `%s` (Witness ran both versions, no AI):" % f["name"],
                            "🔴 **Bug (AI review, shown by running code)** in `%s`: %s\n\nWitness ran both versions:" % (
                                f["name"], str(j.get("why") or j.get("prosecuted") or "")[:400]), 1)
        body = body.replace(" If this change isn't intended, it's a bug.", "", 1)
    if j.get("verdict") == "unsure":
        # the AI check ran its probes and could not call it a bug: a fact to know, not an alarm
        body = "\U0001f7e1" + body[1:] + "\n\nWitness's AI check couldn't tell whether this is intended: %s" % j.get("why", "")
    if d.get("via"):
        body += " `%s` calls `%s`, which is what this change touched." % (d["via"], f["name"])
    key = "%s::%s::diff::%s" % (f["path"], f["name"], hashlib.sha1((d["call"] + repr(d["after"])).encode()).hexdigest()[:8])
    return {"path": f["path"], "line": f["line"], "side": "RIGHT", "body": body, "key": key, "kind": "behaviour-bug" if (d.get("judge") or {}).get("verdict") == "bug" else "behaviour-change", "risk": 8000,
            "fn": sorted({f["name"], f["name"].split(".")[-1]})}
