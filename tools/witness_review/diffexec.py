"""Differential execution: run a changed function's old and new versions on inputs taken from the code, and
report any input where they behave differently. No AI.

Inputs come from the repository itself: calls to the function with literal arguments (in tests and callers),
and the same calls with one argument swapped for a value the function's own code names (a string it compares
against, a number it checks, None if it tests for None). So every input is one the code already uses or is
written to handle, and the old version tells us what the answer used to be: no AI-written oracle.

Only functions whose code (and what it calls, three steps deep) does no I/O are run, and the run happens in a
separate process with network, file writes, deletes and new processes blocked.

Python only, module-level functions, for now.
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import codemap as C

MAX_CASES = 60
TIMEOUT = 60

RUNNER = r'''
import ast, builtins, importlib, json, os, re, signal, socket, subprocess, sys
root = os.getcwd()
sys.path[:0] = [root, os.path.join(root, "src")]
def _no(*a, **k):
    raise RuntimeError("witness: side effect blocked")
socket.socket = _no; socket.create_connection = _no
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
def _repr(v):
    s = re.sub(r" at 0x[0-9a-fA-F]+", "", repr(v))
    return s if len(s) <= 300 else s[:300] + "…"
spec = json.loads(sys.argv[1])
out = []
try:
    fn = getattr(importlib.import_module(spec["module"]), spec["name"])
except BaseException as e:
    print(json.dumps({"import": "%s: %s" % (type(e).__name__, str(e)[:200])}))
    sys.exit(0)
for args_src, kw_src in spec["cases"]:
    try:
        args, kw = ast.literal_eval(args_src), ast.literal_eval(kw_src)
        signal.alarm(2)
        try:
            r = fn(*args, **kw)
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
    except Exception:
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
    from . import design as DZ
    text = "\n".join(C._lines(root, path))
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return True
    top = "\n".join(ast.get_source_segment(text, s) or "" for s in tree.body
                    if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    return bool(DZ.io_lines(top, "python"))


def _run(cwd, spec, python=None):
    try:
        r = subprocess.run([python or sys.executable, "-I", "-c", RUNNER, json.dumps(spec)], cwd=cwd,
                           capture_output=True, text=True, timeout=TIMEOUT,
                           env={k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "GITHUB_TOKEN",
                                                                                         "ANTHROPIC_"))})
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
    try:
        for f in ctx["facts"]:
            n = g.nodes[f["id"]]
            if f["status"] != "M" or not f["path"].endswith(".py") or "." in (n.get("qual") or n["name"]):
                continue
            name = n["name"]
            if _does_io(ctx, f["id"]) or _top_level_io(root, f["path"]):
                notes.append("%s: does I/O, not run" % name)
                continue
            head_src = "\n".join(C._lines(root, f["path"])[n["line"] - 1:n["end"]])
            before = C._show(root, "%s:%s" % (base, f["path"])) or ""
            old = next((x for x in C.scan_file(f["path"], before)["funcs"] if x["qual"] == n.get("qual")), None)
            base_src = "\n".join(before.splitlines()[old["start"] - 1:old["end"]]) if old else ""
            named = _named_values(_dedent(head_src)) + [v for v in _named_values(_dedent(base_src))]
            named = list(dict.fromkeys(named))
            seeds = _calls_with_literals(root, py_files, name)
            cs = cases(seeds, named)
            if not cs:
                notes.append("%s: no literal calls to start from" % name)
                continue
            spec = {"module": _module(f["path"]), "name": name,
                    "cases": [[repr(tuple(a)), repr(kw)] for a, kw, _ in cs]}
            head = _run(root, spec, python)
            if wt is None:
                wt = tempfile.mkdtemp(prefix="witness-diff-")
                C.git(root, "worktree", "add", "--detach", "-f", wt, base)
            was = _run(wt, spec, python)
            if "results" not in head or "results" not in was:
                notes.append("%s: could not run (%s)" % (name, (head.get("import") or was.get("import") or "")[:120]))
                continue
            for (args, kw, how), b, a in zip(cs, was["results"], head["results"]):
                if b != a:
                    found.append({"fn": f, "call": _show(args, kw, name), "before": b, "after": a, "how": how,
                                  "tried": len(cs)})
                    break  # one input per function is enough to show it
    finally:
        if wt:
            C.git(root, "worktree", "remove", "--force", wt)
            shutil.rmtree(wt, ignore_errors=True)
    return found, notes


def _dedent(src):
    lines = src.splitlines()
    ind = min((len(l) - len(l.lstrip()) for l in lines if l.strip()), default=0)
    return "\n".join(l[ind:] for l in lines)


def _say(r):
    return "raises `%s`" % r[1] if r[0] == "raises" else "returns `%s`" % r[1]


def comment_for(ctx, d):
    import hashlib
    f = d["fn"]
    body = ("🟠 **Behaviour changed** in `%s` (Witness ran both versions, no AI): for `%s`, the old code %s and "
            "this change %s.\n\nThe input is %s. If this change isn't intended, it's a bug. Witness tried %d "
            "input%s taken from the code; this is the first that differs.") % (
        f["name"], d["call"], _say(d["before"]), _say(d["after"]), d["how"], d["tried"],
        "" if d["tried"] == 1 else "s")
    key = "%s::%s::diff::%s" % (f["path"], f["name"], hashlib.sha1((d["call"] + repr(d["after"])).encode()).hexdigest()[:8])
    return {"path": f["path"], "line": f["line"], "side": "RIGHT", "body": body, "key": key, "risk": 8000}
