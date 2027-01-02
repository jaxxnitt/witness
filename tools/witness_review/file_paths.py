"""File paths built from request input in Python: open("uploads/" + request.args["name"])."""
import ast
import warnings

REQUEST = {"args", "form", "values", "files", "json", "data", "cookies", "headers", "GET", "POST", "FILES",
           "query_params", "get_json", "get_data"}
# no folder can be left in what they return
CLEAN = {"secure_filename", "basename", "int", "float", "bool", "len", "UUID", "BytesIO", "StringIO", "safe_join",
         "get_valid_filename", "slugify", "hexdigest", "strptime"}
OPEN = {"open", "io.open", "send_file", "flask.send_file"}
PATH = {"Path", "pathlib.Path"}
ON_PATH = {"open", "read_text", "read_bytes", "write_text", "write_bytes", "unlink"}


class _Reader:
    """Follows request input through one file, in order. taint: {name: lines that put request input in it}."""

    def __init__(self):
        self.hits = []  # (line, last line, lines the input came from)
        self.jumps = []  # for each loop around the statement being read: what held at its break and continue

    def upload(self, n, taint):
        """Whether n is an uploaded file, not text. A name that holds one is in taint a second time, as "name/"."""
        if isinstance(n, ast.Name):
            return n.id + "/" in taint
        if isinstance(n, ast.Attribute):
            return n.attr in ("files", "FILES") or n.attr in ("get", "getlist", "values", "items") and self.upload(n.value, taint)
        if isinstance(n, (ast.ListComp, ast.GeneratorExp)):  # [f for f in files if f.filename]
            return ast.unparse(n.elt) == ast.unparse(n.generators[0].target) and self.upload(n.generators[0].iter, taint)
        if isinstance(n, ast.Call) and ast.unparse(n.func) in ("enumerate", "zip", "list", "sorted", "reversed"):
            return any(self.upload(a, taint) for a in n.args)
        if isinstance(n, (ast.IfExp, ast.BoolOp)):
            return any(self.upload(c, taint) for c in ([n.body, n.orelse] if isinstance(n, ast.IfExp) else n.values))
        return isinstance(n, (ast.Subscript, ast.Call)) and self.upload(n.value if isinstance(n, ast.Subscript) else n.func, taint)

    @staticmethod
    def without(taint, names):
        return {k: v for k, v in taint.items() if k.rstrip("/") not in names} if names else taint

    @staticmethod
    def copy(name, held, taint):
        for k in (name, name + "/"):
            taint.pop(k, None)
            taint.update({k: held[k]} if k in held else {})

    def source(self, n, taint):
        """The lines request input reaches n from; empty when it can't."""
        if isinstance(n, ast.Name):
            return taint.get(n.id, set())
        if isinstance(n, ast.Attribute):
            if n.attr in REQUEST and ast.unparse(n.value).split(".")[-1] == "request":
                return {n.lineno}
            # user.avatar isn't the input, and Path(name).name has no folder left
            return self.source(n.value, taint) if n.attr == "filename" or n.attr == "name" and self.upload(n.value, taint) else set()
        if isinstance(n, ast.Call):
            name = ast.unparse(n.func).split(".")[-1]
            if name in CLEAN or name in ("get", "getlist", "map") and any(  # args.get("id", type=int)
                    ast.unparse(a).split(".")[-1] in CLEAN for a in n.args + [k.value for k in n.keywords]):
                return set()
            asked = isinstance(n.func, ast.Attribute) and ast.unparse(n.func.value).split(".")[-1] != "request"
            on = self.source(n.func.value if asked else n.func, taint)
            if on or name == "get":  # ALLOWED.get(name) looks a value up
                return on
            return set().union(*(self.source(a, taint) for a in n.args + [k.value for k in n.keywords]))
        if isinstance(n, ast.IfExp):
            return set().union(*(self.source(c, self.without(taint, self.safe(n.test, yes, taint)))
                                 for c, yes in ((n.body, True), (n.orelse, False))))
        if isinstance(n, ast.Subscript):
            return set() if self.ending(n.value) and ast.unparse(n.slice) in ("1", "-1") else self.source(n.value, taint)
        if isinstance(n, (ast.Compare, ast.Lambda)):
            return set()
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self.source(n.elt, self.inside(n, taint))
        return set().union(*(self.source(c, taint) for c in ast.iter_child_nodes(n)))

    @staticmethod
    def ending(n):
        """Whether n splits a name at its dot: the second part, as in name, ext = os.path.splitext(name), is the extension."""
        name = ast.unparse(n.func).split(".")[-1] if isinstance(n, ast.Call) else ""
        return name == "splitext" or name in ("split", "rsplit") and n.args and ast.unparse(n.args[0]) == "'.'"

    def inside(self, comp, taint):
        """What holds inside a comprehension, which has names of its own."""
        taint = dict(taint)
        for g in comp.generators:
            self.bind(g.target, g.iter, taint)
            for test in g.ifs:
                taint = self.without(taint, self.safe(test, True, taint))
        return taint

    def bind(self, target, value, taint):
        src, held = (self.source(value, taint), self.upload(value, taint)) if value else (set(), False)
        for n in ast.walk(target):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                taint.pop(n.id, None)
                taint.pop(n.id + "/", None)
                if src:
                    taint[n.id] = src | set(range(value.lineno, value.end_lineno + 1))
                    if held:
                        taint[n.id + "/"] = set()
        if self.ending(value) and isinstance(target, ast.Tuple) and isinstance(target.elts[-1], ast.Name):
            taint.pop(target.elts[-1].id, None)
        if isinstance(target, ast.Tuple) and isinstance(value, ast.Call) and ast.unparse(value.func) == "enumerate":
            taint.pop(getattr(target.elts[0], "id", None), None)  # the number

    def expr(self, n, taint):
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            taint = self.inside(n, taint)
        elif isinstance(n, ast.Lambda):
            taint = self.without(taint, {a.arg for a in ast.walk(n.args) if isinstance(a, ast.arg)})
        now = taint
        for c in ast.iter_child_nodes(n):
            if isinstance(n, ast.Attribute) and n.attr in ("name", "stem", "suffix") and isinstance(c, ast.Call) and ast.unparse(c.func) in PATH:
                for a in c.args:  # Path(name).suffix opens nothing
                    self.expr(a, taint)
            elif isinstance(n, ast.IfExp) and c is not n.test:  # open(name) if name in ALLOWED else None
                self.expr(c, self.without(taint, self.safe(n.test, c is n.body, taint)))
            elif isinstance(n, ast.BoolOp):  # name in ALLOWED and open(name)
                self.expr(c, now)
                now = self.without(now, self.safe(c, isinstance(n.op, ast.And), now)) if isinstance(c, ast.expr) else now
            else:
                self.expr(c, taint)
        if isinstance(n, ast.BoolOp) and now is not taint:  # method == "POST" and (f := ...): f holds after it too
            for w in ast.walk(n):
                if isinstance(w, ast.NamedExpr):
                    self.copy(w.target.id, now, taint)
        if isinstance(n, ast.NamedExpr):
            self.bind(n.target, n.value, taint)
        else:
            src = set()
            if isinstance(n, ast.Call):
                name = ast.unparse(n.func)
                if name in OPEN:
                    src = set().union(*(self.source(a, taint) for a in n.args[:1] + [
                        k.value for k in n.keywords if k.arg in ("file", "path_or_file", "filename_or_fp")]))
                elif isinstance(n.func, ast.Attribute) and n.func.attr == "save" and self.upload(n.func.value, taint):
                    src = set().union(*(self.source(a, taint) for a in n.args[:1] + [k.value for k in n.keywords if k.arg == "dst"]))
                elif name in PATH:
                    src = self.source(n, taint)
                elif isinstance(n.func, ast.Attribute) and n.func.attr in ON_PATH and not self.upload(n.func.value, taint):
                    src = self.source(n.func.value, taint)
            elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div) and any(
                    isinstance(c, ast.Call) and ast.unparse(c.func) in PATH for c in ast.walk(n.left)):
                src = self.source(n.right, taint)
            if src:
                self.hits.append((n.lineno, n.end_lineno, src))

    def body(self, stmts, taint):
        """Reads the statements in order; taint is changed to what holds after them."""
        for s in stmts:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                own = {a.arg for a in ast.walk(s.args) if isinstance(a, ast.arg)} if hasattr(s, "args") else set()
                self.body(s.body, dict(self.without(taint, own)))
                continue
            for c in ast.iter_child_nodes(s):
                if isinstance(c, ast.expr):
                    self.expr(c, taint)
                elif isinstance(c, ast.withitem):
                    self.expr(c.context_expr, taint)
                    if c.optional_vars:
                        self.bind(c.optional_vars, None, taint)
            if isinstance(s, (ast.For, ast.AsyncFor)):
                self.bind(s.target, s.iter, taint)
            elif isinstance(s, ast.AugAssign):
                if isinstance(s.target, ast.Name) and self.source(s.value, taint):
                    taint[s.target.id] = taint.get(s.target.id, set()) | self.source(s.value, taint) | {s.lineno}
            elif isinstance(s, (ast.Assign, ast.AnnAssign)) and s.value:
                for t in getattr(s, "targets", None) or [s.target]:
                    if isinstance(t, ast.Tuple) and isinstance(s.value, ast.Tuple) and len(t.elts) == len(s.value.elts):
                        before = dict(taint)  # a, b = b, a
                        for x, v in zip(t.elts, s.value.elts):
                            now = dict(before)
                            self.bind(x, v, now)
                            for n in ast.walk(x):
                                if isinstance(n, ast.Name):
                                    self.copy(n.id, now, taint)
                    else:
                        self.bind(t, s.value, taint)
            elif isinstance(s, ast.Assert):
                for name in self.safe(s.test, True, taint):
                    taint.pop(name, None)
            if isinstance(s, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                self.attempt(s, taint)
            elif hasattr(s, "body") or hasattr(s, "cases"):
                self.branches(s, taint)
            if isinstance(s, (ast.Break, ast.Continue)) and self.jumps:
                self.jumps[-1].append(dict(taint))
            if isinstance(s, (ast.Return, ast.Raise, ast.Break, ast.Continue)) or isinstance(s, ast.Expr) and isinstance(
                    s.value, ast.Call) and ast.unparse(s.value.func) in ("abort", "flask.abort", "sys.exit"):
                taint.clear()  # what follows never runs after this

    def after(self, stmts, taint):
        end = dict(taint)
        self.body(stmts, end)
        return end

    def attempt(self, s, taint):
        """try: an except runs after some or all of the body."""
        steps = [dict(taint)]
        for b in s.body:
            steps.append(self.after([b], steps[-1]))
        start = self.either(steps)
        ends = [self.after(h.body, start) for h in s.handlers] + [self.after(s.orelse, steps[-1])]
        last = self.after(s.finalbody, self.either([start] + ends))
        taint.clear()
        taint.update(self.either(ends))
        for n in (n for b in s.finalbody for n in ast.walk(b)):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                self.copy(n.id, last, taint)

    def branches(self, s, taint):
        """if, loops, with and match: a block may not run, unless there is an else."""
        test, loop = getattr(s, "test", None), isinstance(s, (ast.For, ast.AsyncFor, ast.While))
        blocks = [(getattr(s, "body", []), True), (getattr(s, "orelse", []), False)]
        blocks += [(c.body, None) for c in getattr(s, "cases", [])]
        if isinstance(s, (ast.With, ast.AsyncWith)) and "suppress" not in ast.unparse(s.items[0]):
            blocks = blocks[:1]
        if loop:
            self.jumps.append([])
        ends = []
        for block, yes in blocks:
            end = dict(taint)
            for name in self.safe(test, yes, taint):
                end.pop(name, None)
            ends.append(self.after(block, end))
        taint.clear()
        taint.update(self.either(ends + (self.jumps.pop() if loop else [])))

    def safe(self, test, yes, taint):
        """What can't be a path of the user's choice once the test came out as yes: empty, or on a list."""
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self.safe(test.operand, not yes, taint)
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) == yes:
            return [n for t in test.values for n in self.safe(t, yes, taint)]
        if isinstance(test, ast.Name):
            return [] if yes else [test.id]
        # whether a check is good enough is for the reviewer to say: a name that is checked at all raises no question here
        names = lambda e: [n.id for n in ast.walk(e) if isinstance(n, ast.Name)]
        if isinstance(test, ast.Call) and yes and isinstance(test.func, ast.Attribute):  # p.is_relative_to(BASE), name.isalnum(), re.fullmatch("[a-z]+", name)
            f = test.func
            if f.attr in ("is_relative_to", "isalnum", "isdigit", "isdecimal", "isidentifier") or f.attr == "startswith" and test.args and not isinstance(test.args[0], (ast.Constant, ast.Tuple)):
                return names(f.value)
            return names(test.args[1]) if ast.unparse(f) == "re.fullmatch" and len(test.args) > 1 else []
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.left, ast.Constant) and test.left.value in ("..", "/"):
            return names(test.comparators[0]) if isinstance(test.ops[0], ast.NotIn if yes else ast.In) else []  # ".." in name
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(
                test.ops[0], (ast.In, ast.Eq) if yes else (ast.NotIn, ast.NotEq)) and not self.source(test.comparators[0], taint):
            return [ast.unparse(test.left)]
        return []

    @staticmethod
    def either(ends):
        out = {}
        for end in ends:
            for k, v in end.items():
                out[k] = v if out.get(k, v) is v else out[k] | v  # copying each time is slow with many names
        return out


def lines(source, added):
    """The added lines that open a path built from request input, or that put the input in one opened further on."""
    try:
        reader = _Reader()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the change's own code, such as "\\d", isn't ours to warn about
            tree = ast.parse(source.lstrip("\ufeff"))
        reader.body(tree.body, {})
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []  # not Python this version can read
    found = set()
    for first, last, src in reader.hits:
        mine = [n for n in range(first, last + 1) if n in added] or sorted(src & set(added))
        if mine:
            found.add(first if first in added else mine[0])
    return sorted(found)
