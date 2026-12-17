"""Measure how strongly each behaviour is checked, by planting bugs and seeing which ones its tests catch.

    witness-review verify            plant bugs in every Python source file, run the tests that reach each one
    witness-review verify shop/      only plant bugs under these paths

Each planted bug ("mutant") is one small change a real mistake could make: `>` becomes `>=`, `max` becomes `min`,
`+` becomes `-`, a `raise` is removed, a constant moves by one. Witness copies the project to a temporary folder and
plants the bugs there, one at a time, so your files are never touched. For each bug it runs only the tests that
execute the changed code, and records which tests failed.

A planted bug no test catches is a hole: a wrong version of the code that every test accepts. The map shows, for
each behaviour, how many planted bugs its tests caught and how many holes sit in the code they run. A line ending in `# pragma: no mutate` gets no planted bugs
(for code where a change can't matter, so no test could ever catch it). Results go to .witness/strength.json, which the behaviour map
reads. Python projects with pytest for now.
"""
import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation

from . import behaviour as B
from . import langs as L

SCHEMA = "witness-strength/1"
CMP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
       ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}
BIN = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult, ast.FloorDiv: ast.Mult,
       ast.Mod: ast.FloorDiv, ast.Pow: ast.Mult}
SYM = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!=", ast.In: "in",
       ast.NotIn: "not in", ast.Is: "is", ast.IsNot: "is not", ast.Add: "+", ast.Sub: "-", ast.Mult: "*",
       ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%", ast.Pow: "**", ast.And: "and", ast.Or: "or"}
NO_MUTATE = re.compile(r"#.*(pragma:\s*no\s*mutate|witness:\s*no-mutate)", re.I)
SWAP_CALL = {"max": "min", "min": "max", "any": "all", "all": "any"}


# ---------------------------------------------------------------- planting bugs

def _children(node):
    for field, value in ast.iter_fields(node):
        if isinstance(value, list):
            for i, v in enumerate(value):
                if isinstance(v, ast.AST):
                    yield field, i, v
        elif isinstance(value, ast.AST):
            yield field, None, value


def _walk(tree):
    """Pre-order (node, parent, field, index), skipping what a planted bug shouldn't touch:
    docstrings, type annotations, f-string pieces and `if __name__ == "__main__":` blocks."""
    stack = [(tree, None, None, None)]
    while stack:
        node, parent, field, index = stack.pop()
        yield node, parent, field, index
        kids = []
        for f, i, child in _children(node):
            if f in ("annotation", "returns") or isinstance(node, ast.JoinedStr):
                continue
            if f == "body" and i == 0 and isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                                             ast.AsyncFunctionDef)) \
                    and isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant) \
                    and isinstance(child.value.value, str):
                continue
            if isinstance(child, ast.If) and "__name__" in ast.dump(child.test) and "__main__" in ast.dump(child.test):
                continue
            kids.append((child, node, f, i))
        stack.extend(reversed(kids))


def _replace(parent, field, index, new):
    if index is None:
        setattr(parent, field, new)
    else:
        getattr(parent, field)[index] = new


def _numeric(s):
    try:
        d = Decimal(s.strip())
    except (InvalidOperation, ValueError):
        return None
    return str(d + 1) if s.strip() and d.is_finite() else None


def _literal_arg(node, parent):
    """Constants a changed value can't meaningfully break: the parts of a literal like date(2099, 1, 1), and the
    pattern given to .quantize() (Decimal("1") and Decimal("2") quantize alike)."""
    if not isinstance(parent, ast.Call):
        return False
    return len(parent.args) >= 2 and all(isinstance(a, ast.Constant) for a in parent.args) and not parent.keywords


def _candidates(node, parent):
    """(sub, description, apply) for each bug that can be planted at this node; apply(node, parent, field, index)."""
    out = []
    if isinstance(node, ast.Compare):
        for j, op in enumerate(node.ops):
            if type(op) in CMP:
                new = CMP[type(op)]
                out.append((j, "`%s` → `%s`" % (SYM[type(op)], SYM[new]),
                            lambda n, p, f, i, j=j, new=new: n.ops.__setitem__(j, new())))
    elif isinstance(node, (ast.BinOp, ast.AugAssign)) and type(node.op) in BIN:
        new = BIN[type(node.op)]
        out.append((0, "`%s` → `%s`" % (SYM[type(node.op)], SYM[new]),
                    lambda n, p, f, i, new=new: setattr(n, "op", new())))
    elif isinstance(node, ast.BoolOp):
        new = ast.Or if isinstance(node.op, ast.And) else ast.And
        out.append((0, "`%s` → `%s`" % (SYM[type(node.op)], SYM[new]), lambda n, p, f, i, new=new: setattr(n, "op", new())))
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        out.append((0, "removed `not`", lambda n, p, f, i: _replace(p, f, i, n.operand)))
    elif isinstance(node, ast.Constant) and not isinstance(parent, ast.Expr) and not _literal_arg(node, parent):
        v = node.value
        if isinstance(v, bool):
            out.append((0, "`%s` → `%s`" % (v, not v), lambda n, p, f, i: setattr(n, "value", not n.value)))
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append((0, "`%r` → `%r`" % (v, v + 1), lambda n, p, f, i: setattr(n, "value", n.value + 1)))
        elif isinstance(v, str) and _numeric(v):
            nv = _numeric(v)
            out.append((0, "`%r` → `%r`" % (v, nv), lambda n, p, f, i, nv=nv: setattr(n, "value", nv)))
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in SWAP_CALL:
        new = SWAP_CALL[node.func.id]
        out.append((0, "`%s(` → `%s(`" % (node.func.id, new), lambda n, p, f, i, new=new: setattr(n.func, "id", new)))
    elif isinstance(node, ast.Return) and node.value is not None and not (
            isinstance(node.value, ast.Constant) and node.value.value is None):
        out.append((0, "`return …` → `return None`", lambda n, p, f, i: setattr(n, "value", ast.Constant(None))))
    elif isinstance(node, ast.Raise):
        out.append((0, "removed `raise`", lambda n, p, f, i: _replace(p, f, i, ast.Pass())))
    return out


def functions(tree):
    """[(start, end, name)] for every function: start is its first decorator line (what co_firstlineno reports)."""
    spans = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = min([d.lineno for d in child.decorator_list] + [child.lineno])
                spans.append((start, child.end_lineno, prefix + child.name))
                visit(child, prefix + child.name + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, prefix + child.name + ".")
            else:
                visit(child, prefix)
    visit(tree, "")
    return spans


def enclosing(spans, line):
    best = None
    for s, e, name in spans:
        if s <= line <= e and (best is None or s >= best[0]):
            best = (s, e, name)
    return best


def _src(node, n=60):
    try:
        t = ast.unparse(node)
    except (ValueError, TypeError, AttributeError, RecursionError):
        return "…"
    t = re.sub(r"\s+", " ", t)
    return t if len(t) <= n else t[: n - 1] + "…"


def _value_name(node, parents):
    """A readable name for where a constant lives: CODES["FIVEOFF"]["amount"], the default of a parameter, a
    variable it's assigned to, or the expression around it."""
    up = parents.get(id(node))
    if isinstance(up, ast.Dict) and any(k is node for k in up.keys):
        owner = parents.get(id(up))
        return "the key %s%s" % (_src(node, 20), " in `%s`" % _src(owner.targets[0], 30)
                                 if isinstance(owner, ast.Assign) and len(owner.targets) == 1 else "")
    keys, cur = [], node
    while isinstance(parents.get(id(cur)), ast.Dict):
        d = parents[id(cur)]
        if not any(v is cur for v in d.values):
            break
        k = d.keys[[i for i, v in enumerate(d.values) if v is cur][0]]
        if k is None:
            break
        keys.append("[%s]" % _src(k, 30))
        cur = d
    up = parents.get(id(cur))
    while not keys and (isinstance(up, ast.UnaryOp) or (isinstance(up, ast.Call) and len(up.args) == 1
                                                         and not up.keywords)):  # RATE = Decimal("0.08"), X = -1
        cur, up = up, parents.get(id(up))
    if isinstance(up, ast.Assign) and len(up.targets) == 1 and up.value is cur:
        return "the value of `%s`" % (_src(up.targets[0], 30) + "".join(reversed(keys)))
    if isinstance(up, ast.AnnAssign) and up.value is cur:
        return "the value of `%s`" % (_src(up.target, 30) + "".join(reversed(keys)))
    if keys:
        return "the value at `%s`" % "".join(reversed(keys))
    if isinstance(up, ast.arguments):
        pos = up.posonlyargs + up.args
        for arg, dflt in list(zip(pos[len(pos) - len(up.defaults):], up.defaults)) + list(zip(up.kwonlyargs, up.kw_defaults)):
            if dflt is cur:
                fn = parents.get(id(up))
                return "the default `%s=%s`%s" % (arg.arg, _src(cur), " of %s()" % fn.name if hasattr(fn, "name") else "")
    expr = node
    while isinstance(parents.get(id(expr)), ast.expr):
        expr = parents[id(expr)]
    return "the number %s in `%s`" % (_src(node), _src(expr))


def explain(node, parents, func, desc, new=None):
    """(says, fix): what a gap means and what test would close it, in plain words."""
    fn = "%s()" % func if func else "this code"
    if isinstance(node, ast.Compare):
        j = int(desc.startswith("`")) and 0
        for j, op in enumerate(node.ops):
            if "`%s`" % SYM[type(op)] in desc:
                break
        left = node.left if j == 0 else node.comparators[j - 1]
        right = node.comparators[j]
        l, r, op = _src(left, 40), _src(right, 40), node.ops[j]
        if isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            return ("No test tries the edge case where `%s` is exactly `%s`." % (l, r),
                    "Add a test where `%s` equals `%s`, and check the result." % (l, r))
        return ("No test notices if the check `%s` were reversed to `%s`." % (_src(node, 50), new or "…"),
                "Add tests for both outcomes: one where `%s %s %s` holds and one where it doesn't." % (l, SYM[type(op)], r))
    if isinstance(node, ast.Constant) and isinstance(parents.get(id(node)), ast.Return):
        return ("No test checks that %s returns exactly %s here." % (fn, _src(node, 30)),
                "Add a test that reaches this `return` and checks the result.")
    if isinstance(node, ast.Constant):
        v = _src(node, 30)
        where = _value_name(node, parents)
        if where.startswith("the default"):
            return ("No test checks %s." % where, "Add a test that relies on that default and checks the result.")
        return ("No test checks %s (%s)." % (where, v) if not where.startswith("the key") else
                "No test depends on %s." % where,
                "Add a test whose expected result depends on it being %s." % v)
    if isinstance(node, ast.Return):
        return ("No test checks what %s returns here." % fn, "Add a test that checks the result of %s exactly." % fn)
    if isinstance(node, ast.Raise):
        exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
        e = _src(exc, 30) if exc is not None else "the error"
        return ("No test checks that %s raises `%s` here: deleting the `raise` goes unnoticed." % (fn, e),
                "Add a test that expects `%s` (for example with `pytest.raises(%s)`)." % (e, e))
    if isinstance(node, ast.UnaryOp):
        return ("No test notices if the `not` in `%s` is dropped." % _src(node, 50),
                "Add tests for both outcomes of `%s`." % _src(node.operand, 50))
    if isinstance(node, ast.BoolOp):
        return ("No test notices if `%s` were `%s`." % (_src(node, 60), new or "…"),
                "Add a test where one of the conditions is true and the other false.")
    return ("No test notices if `%s` were `%s`." % (_src(node, 60), new or "…"),
            "Add a test with inputs where the two give different results.")


def _after_line(line, node, new_text):
    """The source line with node's text replaced, when node fits on one line; else None."""
    if getattr(node, "end_lineno", None) != node.lineno:
        return None
    raw = line.encode()
    return (raw[:node.col_offset] + new_text.encode() + raw[node.end_col_offset:]).decode(errors="replace")


def plant(path, source):
    """Every bug that can be planted in one file: dicts with where it is, what it changes, what it means, and the
    mutated source."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    spans = functions(tree)
    lines = source.splitlines()
    parents = {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    quantized = {id(c) for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "quantize" for a in n.args + [k.value for k in n.keywords]
                 for c in ast.walk(a) if isinstance(c, ast.Constant)}
    out = []
    for k, (node, parent, field, index) in enumerate(_walk(tree)):
        if id(node) in quantized:
            continue
        for sub, desc, _ in _candidates(node, parent):
            line = getattr(node, "lineno", None)
            if line is None or (line <= len(lines) and NO_MUTATE.search(lines[line - 1])):
                continue
            fresh = ast.parse(source)
            after = new_src = None
            for k2, (n2, p2, f2, i2) in enumerate(_walk(fresh)):
                if k2 == k:
                    for sub2, _, apply in _candidates(n2, p2):
                        if sub2 == sub:
                            apply(n2, p2, f2, i2)
                    new = getattr(p2, f2) if i2 is None else getattr(p2, f2)[i2]
                    new_src = _src(new, 60)
                    text = lines[line - 1] if line <= len(lines) else ""
                    if isinstance(new, ast.Pass):
                        after = text[:len(text) - len(text.lstrip())] + "pass  # the raise is gone"
                    else:
                        after = _after_line(text, node, _src(new, 400))
                    break
            try:
                mutated = ast.unparse(ast.fix_missing_locations(fresh))
            except (ValueError, TypeError, AttributeError, RecursionError):
                continue
            fn = enclosing(spans, line)
            says, fix = explain(node, parents, fn[2] if fn else None, desc, new_src)
            out.append({"path": path, "line": line, "desc": desc, "code": lines[line - 1].strip() if line <= len(lines) else "",
                        "before": lines[line - 1] if line <= len(lines) else "", "after": after,
                        "says": says, "fix": fix,
                        "function": fn[2] if fn else None, "functionLine": fn[0] if fn else None, "source": mutated})
    return out


# ---------------------------------------------------------------- running tests

def source_files(root, only=()):
    files = []
    for p in sorted(B.list_files(root)):
        if L.language_of(p) != "python" or L.is_test_path(p) or os.path.basename(p) in ("conftest.py", "setup.py"):
            continue
        if only and not any(p == o.rstrip("/") or p.startswith(o.rstrip("/") + "/") for o in only):
            continue
        files.append(p)
    return files


def find_python(root):
    for cand in (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe", "venv/Scripts/python.exe"):
        if os.path.exists(os.path.join(root, cand)):
            return os.path.join(root, cand)
    return shutil.which("python3") or sys.executable


def copy_project(root, dest):
    for p in B.list_files(root):
        src = os.path.join(root, p)
        if not os.path.isfile(src):
            continue
        d = os.path.join(dest, p)
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copy2(src, d)


def run_pytest(python, ws, probe_dir, nodeids=None, trace=False, timeout=None):
    out = os.path.join(ws, ".witness-probe.json")
    if os.path.exists(out):
        os.remove(out)
    env = dict(os.environ)
    paths = [ws, os.path.join(ws, "src"), probe_dir]
    env["PYTHONPATH"] = os.pathsep.join(paths + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env.update(WITNESS_ROOT=ws, WITNESS_OUT=out, WITNESS_TRACE="1" if trace else "0", PYTHONDONTWRITEBYTECODE="1")
    cmd = [python, "-m", "pytest", "-q", "-p", "witness_probe", "-p", "no:cacheprovider", "--tb=no", "-rN"] + list(nodeids or [])
    try:
        proc = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"timeout": True}
    try:
        with open(out) as fh:
            res = json.load(fh)
    except (OSError, ValueError):
        res = {"calls": {}, "failed": [], "passed": [], "exit": proc.returncode}
    res["stdout"] = proc.stdout[-4000:] + proc.stderr[-4000:]
    return res


def fingerprint(root, files):
    h = hashlib.sha1()
    for p in sorted(files):
        try:
            with open(os.path.join(root, p), "rb") as fh:
                h.update(p.encode() + b"\0" + fh.read() + b"\0")
        except OSError:
            pass
    return h.hexdigest()


def tracked_inputs(root):
    """The files a strength result depends on: Python sources and test files."""
    return [p for p in B.list_files(root) if L.language_of(p) == "python" or L.is_test_path(p)]


def verify(root, only=(), python=None, jobs=None, log=print, max_mutants=None):
    root = os.path.abspath(root)
    python = python or find_python(root)
    files = source_files(root, only)
    if not files:
        raise SystemExit("No Python source files to plant bugs in%s." % (" under " + ", ".join(only) if only else ""))
    mutants = []
    for p in files:
        mutants += plant(p, B.read(os.path.join(root, p)) or "")
    if max_mutants:
        mutants = mutants[:max_mutants]
    jobs = max(1, min(jobs or min(4, os.cpu_count() or 1), len(mutants) or 1))
    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="witness-verify-")
    probe_dir = os.path.join(tmp, "probe")
    os.makedirs(probe_dir)
    shutil.copy(os.path.join(os.path.dirname(__file__), "witness_probe.py"), probe_dir)
    try:
        wss = []
        from . import lock as K
        st = K.status(root)
        for j in range(jobs):
            ws = os.path.join(tmp, "ws%d" % j)
            copy_project(root, ws)
            K.write_sealed(ws, st)  # sealed tests catch planted bugs too
            wss.append(ws)
        log("Running the tests once to see which code each test reaches…")
        b0 = time.time()
        base = run_pytest(python, wss[0], probe_dir, trace=True)
        took = time.time() - b0
        if base.get("timeout") or (not base["calls"] and base.get("exit") not in (0, 1)):
            raise SystemExit("Couldn't run the tests with %s (is pytest installed there? pass --python).\n%s" % (
                python, base.get("stdout", "")))
        broken = sorted(n for n in base["failed"])
        good = {n: calls for n, calls in base["calls"].items() if n not in base["failed"]}
        reach = {}  # (path, function start line) -> tests that call it
        for n, calls in good.items():
            for path, first in calls:
                reach.setdefault((path, first), set()).add(n)
        by_file = {}
        for (path, first), ts in reach.items():
            by_file.setdefault(path, set()).update(ts)
        timeout = max(10.0, took * 5)
        log("Planting %d bugs in %d files, one at a time, in a copy of the project (%d at once)…" % (
            len(mutants), len(files), jobs))
        free = list(wss)
        lock = threading.Lock()
        done = [0]

        def one(m):
            ran = reach.get((m["path"], m["functionLine"])) if m["function"] else by_file.get(m["path"])
            ran = sorted(ran or ())
            m["ran"] = ran
            if not ran:
                m["status"], m["caughtBy"] = "unreached", []
            else:
                with lock:
                    ws = free.pop()
                target = os.path.join(ws, m["path"])
                with open(target) as fh:
                    original = fh.read()
                try:
                    with open(target, "w") as fh:
                        fh.write(m["source"])
                    r = run_pytest(python, ws, probe_dir, nodeids=ran, timeout=timeout)
                finally:
                    with open(target, "w") as fh:
                        fh.write(original)
                    with lock:
                        free.append(ws)
                if r.get("timeout"):
                    m["status"], m["caughtBy"] = "caught", ran
                    m["note"] = "the tests hung"
                else:
                    failed = [n for n in r["failed"] if not n.startswith("collect::")]
                    if r["failed"] and not failed:  # the module didn't even import
                        failed = ran
                    m["status"] = "caught" if failed else "missed"
                    m["caughtBy"] = sorted(set(failed))
            del m["source"]
            with lock:
                done[0] += 1
                if done[0] % 10 == 0 or done[0] == len(mutants):
                    log("  %d/%d" % (done[0], len(mutants)))
            return m

        with ThreadPoolExecutor(jobs) as ex:
            results = list(ex.map(one, mutants))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {
        "schema": SCHEMA,
        "root": root,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "seconds": round(time.time() - t0, 1),
        "python": python,
        "paths": list(only),
        "fingerprint": fingerprint(root, tracked_inputs(root)),
        "failingBefore": broken,
        "tests": sorted(good),
        "mutants": results,
    }


def result_path(root):
    return os.path.join(root, ".witness", "strength.json")


def load(root):
    try:
        with open(result_path(root)) as fh:
            r = json.load(fh)
        return r if r.get("schema") == SCHEMA else None
    except (OSError, ValueError):
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="witness-review verify",
                                 description="Plant bugs in the code and measure which ones each behaviour's tests catch.")
    ap.add_argument("paths", nargs="*", help="only plant bugs in source files under these paths")
    ap.add_argument("--repo", help="default: the git repository containing the current directory")
    ap.add_argument("--python", help="interpreter that has pytest and the project's dependencies "
                                     "(default: the project's .venv, else python3)")
    ap.add_argument("--jobs", type=int, help="bugs to test at once (default: up to 4)")
    ap.add_argument("--max", type=int, dest="max_mutants", help="plant at most this many bugs (a quick sample)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.repo or B.repo_root(os.getcwd()))
    log = (lambda s: print(s, file=sys.stderr, flush=True))
    r = verify(root, a.paths, a.python, a.jobs, log, a.max_mutants)
    os.makedirs(os.path.dirname(result_path(root)), exist_ok=True)
    with open(result_path(root), "w") as fh:
        json.dump(r, fh, indent=1)
    log("Done in %.0fs. Wrote %s" % (r["seconds"], os.path.relpath(result_path(root))))
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        sys.stdout.write(B.render_text(B.build_map(root)))
    return r
