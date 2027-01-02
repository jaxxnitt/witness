"""Block view for any tree-sitter language.

parse(path, source) returns a Module: its functions (with qualified names), and for each function the
labelled steps of its body. A step's label describes only the statements *directly* in that body; a
nested if/loop/try gets its own step one level deeper. Nothing here uses a language model: labels are
built from the syntax tree and fixed templates.
"""
import re

from . import langs as L

TYPES_FIRST = {"java", "c", "cpp", "csharp", "dart"}  # parameter written as "Type name"
CONTAINER_TYPES = {"block", "statement_block", "compound_statement", "body_statement", "do_block", "then", "else",
                   "constructor_body", "function_body", "statements", "else_clause", "switch_body", "switch_block",
                   "enum_body", "class_body", "declaration_list", "block_body", "expression_statement_list"}
IDENT = {"identifier", "simple_identifier", "type_identifier", "property_identifier", "field_identifier",
         "constant", "name", "word", "shorthand_property_identifier"}


class Func:
    pass


class Module:
    def __init__(self, path, lang, source):
        self.path, self.lang, self.source = path, lang, source
        self.functions = []      # Func, in source order
        self.imports = []        # (line, text)
        self.parsed = False


def short(s, n=60):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


class _P:
    def __init__(self, src_bytes, lang, path):
        self.b, self.lang, self.path = src_bytes, lang, path
        self.is_test_file = L.is_test_path(path)

    def text(self, n):
        return self.b[n.start_byte:n.end_byte].decode("utf-8", "replace")

    def before(self, n, body):
        """n's text up to its body. Cut in bytes, which is what the parser counts: letters outside ASCII take several."""
        return self.b[n.start_byte:body.start_byte].decode("utf-8", "replace")

    # ---- names --------------------------------------------------------------------------
    def name_of(self, n):
        for f in ("name", "declarator", "type"):
            c = n.child_by_field_name(f)
            if c is not None:
                if c.type in IDENT or c.type.endswith("identifier"):
                    return self.text(c)
                inner = self.first_ident(c)
                if inner:
                    return inner
        for c in n.named_children:
            if c.type in IDENT:
                return self.text(c)
        return None

    def first_ident(self, n, depth=0):
        if n.type in IDENT or n.type.endswith("identifier"):
            return self.text(n)
        if depth > 3:
            return None
        for c in n.named_children:
            r = self.first_ident(c, depth + 1)
            if r:
                return r
        return None

    def bound_name(self, n):
        """Name an anonymous function gets from `const x = () => …`, `x = lambda: …`, `x: function() {}`."""
        p = n.parent
        if p is None:
            return None
        if p.type in ("variable_declarator", "assignment", "assignment_expression", "pair", "lexical_declaration",
                      "short_var_declaration", "property_declaration", "public_field_definition", "field_definition"):
            for f in ("name", "left", "key", "property"):
                c = p.child_by_field_name(f)
                if c is not None:
                    return self.text(c).split(".")[-1]
        return None

    def params(self, n):
        pn = n.child_by_field_name("parameters") or next(
            (c for c in n.named_children if c.type in ("parameters", "formal_parameters", "parameter_list",
                                                       "function_value_parameters", "method_parameters",
                                                       "lambda_parameters", "formal_parameter_list")), None)
        if pn is None:
            self.last_optional = []
            return [], ""
        names, optional = [], []
        for c in pn.named_children:
            if c.type in L.COMMENTS:
                continue
            ids = []
            self._idents(c, ids)
            ids = [i for i in ids if i not in ("self", "this", "cls", "mut", "final", "const")]
            if not ids:
                continue
            nm = ids[-1] if self.lang in TYPES_FIRST else ids[0]
            if self.lang == "go" and c.type == "parameter_declaration" and len(ids) > 2:
                nm = ", ".join(ids[:-1])
            names.append(nm)
            pt = self.text(c)
            optional.append(bool(re.search(r"=|\?\s*:|^\s*\*|\.\.\.|\bOptional\b|default_parameter|\?$", pt))
                            or c.type in ("default_parameter", "typed_default_parameter", "optional_parameter",
                                          "list_splat_pattern", "dictionary_splat_pattern", "rest_pattern"))
        self.last_optional = optional
        return names, short(self.text(pn), 120)

    def _idents(self, n, out):
        if n.type in ("identifier", "simple_identifier", "variable_name", "shorthand_property_identifier_pattern"):
            out.append(self.text(n).lstrip("$"))
            return
        if n.type in ("type", "type_annotation", "type_identifier", "generic_type", "default_value",
                      "user_type", "scoped_type_identifier"):
            if self.lang in TYPES_FIRST:
                out.append(self.text(n))
            return
        for c in n.named_children:
            self._idents(c, out)

    # ---- definitions ---------------------------------------------------------------------
    def collect(self, node, scope, out, imports):
        for c in node.named_children:
            t = c.type
            if t in L.IMPORTS:
                imports.append((c.start_point[0] + 1, short(self.text(c), 120)))
                continue
            if t in ("decorated_definition",):
                inner = c.child_by_field_name("definition") or c.named_children[-1]
                self.add_def(inner, scope, out, imports, outer=c)
                continue
            if t in ("export_statement", "export_declaration", "ambient_declaration", "template_declaration"):
                self.collect(c, scope, out, imports)
                continue
            if t in L.FUNCTIONS or t in L.CLASSES:
                self.add_def(c, scope, out, imports)
                continue
            if t in ("lexical_declaration", "variable_declaration", "expression_statement", "assignment",
                     "short_var_declaration", "public_field_definition", "field_definition", "property_declaration"):
                if self.is_test_file and t == "expression_statement" and self.js_test_calls(c, scope, out):
                    continue
                fn = self.find_anon(c)
                if fn is not None:
                    self.add_def(fn, scope, out, imports, outer=c)
                    continue
                continue
            if t in ("class_body", "declaration_list", "body", "block", "enum_body", "interface_body",
                     "object_declaration_body", "class_declaration_body", "field_declaration_list",
                     "program", "module", "source_file", "namespace_body", "compilation_unit", "statement_block",
                     "namespace_declaration", "internal_module"):
                self.collect(c, scope, out, imports)

    def find_anon(self, n, depth=0):
        if n.type in L.ANON_FUNCTIONS:
            return n
        if depth > 3:
            return None
        for c in n.named_children:
            if c.type in L.FUNCTIONS or c.type in L.CLASSES:
                return None
            r = self.find_anon(c, depth + 1)
            if r is not None:
                return r
        return None

    def js_test_calls(self, stmt, scope, out):
        """describe('x', () => { it('does y', () => {...}) }) -> Test functions named 'x > does y'."""
        call = stmt.named_children[0] if stmt.named_children else None
        if call is None or call.type != "call_expression":
            return False
        fn = call.child_by_field_name("function")
        args = call.child_by_field_name("arguments")
        if fn is None or args is None:
            return False
        callee = self.text(fn)
        base = callee.split(".")[0]
        strs = [a for a in args.named_children if a.type in ("string", "template_string")]
        body = next((a for a in args.named_children if a.type in L.ANON_FUNCTIONS), None)
        label = self.text(strs[0]).strip("'\"`") if strs else callee
        if base in ("describe", "context", "suite", "xdescribe") and body is not None:
            b = body.child_by_field_name("body")
            if b is not None:
                for s in b.named_children:
                    if s.type == "expression_statement":
                        self.js_test_calls(s, scope + [label], out)
            return True
        if base in L.JS_TEST_FN or base in ("xit", "xtest"):
            f = self.make_func(body if body is not None else call, scope, " > ".join(scope + [label]), outer=stmt)
            f.kind, f.is_test, f.skipped = "Test", True, ("skip" in callee or base.startswith("x"))
            f.display = "'%s'" % short(label, 60)
            f.steps, f.facts = [], None
            out.append(f)
            return True
        return False

    def add_def(self, n, scope, out, imports, outer=None):
        t = n.type
        if t in L.CLASSES:
            nm = self.name_of(n) or t
            body = n.child_by_field_name("body") or next(
                (c for c in n.named_children if c.type.endswith("body") or c.type in ("declaration_list", "block")), None)
            if body is not None:
                self.collect(body, scope + [nm], out, imports)
            return
        nm = self.name_of(n) if t not in L.ANON_FUNCTIONS else self.bound_name(n)
        if not nm:
            if t in L.ANON_FUNCTIONS:  # (function () { ... }()) and callbacks: their named functions still count
                body = n.child_by_field_name("body")
                if body is not None and body.type in ("statement_block", "block"):
                    self.collect(body, scope, out, imports)
            return
        f = self.make_func(n, scope, ".".join(scope + [nm]), outer=outer)
        f.name = nm
        out.append(f)
        body = f.body
        if body is not None:  # nested named functions become their own blocks too
            nested = []
            for c in body.named_children:
                if c.type in L.FUNCTIONS or c.type in L.CLASSES:
                    self.add_def(c, scope + [nm], nested, imports)
            out.extend(nested)

    def make_func(self, n, scope, qual, outer=None):
        f = Func()
        top = outer if outer is not None else n
        f.node, f.qual, f.name = n, qual, qual.split(".")[-1]
        f.start, f.end = top.start_point[0] + 1, n.end_point[0] + 1
        f.text = self.text(top)
        f.norm = re.sub(r"\s+", " ", f.text).strip()
        f.params, f.param_text = self.params(n)
        f.optional = list(getattr(self, "last_optional", []))
        f.body = n.child_by_field_name("body") or next(
            (c for c in n.named_children if c.type in ("block", "function_body", "statement_block",
                                                       "constructor_body", "compound_statement", "body_statement")), None)
        head = self.before(top, f.body) if f.body is not None else f.text
        f.header = head
        f.decorators = re.findall(r"[@#]\[?(\w[\w.]*)", head)
        f.in_class = bool(scope)
        f.is_test = self.is_test_file and bool(
            re.match(r"(test|Test)", f.qual.split(".")[-1]) or re.search(r"@(Test|ParameterizedTest)\b|@pytest\.mark\b|#\[test\]|\[(Fact|Test|Theory)\]", head))  # a @pytest.fixture is not a test
        f.skipped = bool(L.SKIP_MARKER.search(head))
        f.kind = self.kind_of(n, f, head)
        f.display = "%s(%s)" % (f.name, ", ".join(f.params))
        return f

    def kind_of(self, n, f, head):
        if f.is_test:
            return "Test"
        ep = re.search(r"@(?:\w+\.)?(get|post|put|delete|patch|route)\s*\(\s*[\"']([^\"']+)", head, re.I) or \
            re.search(r"@(Get|Post|Put|Delete|Patch|Request)Mapping\s*\(\s*(?:value\s*=\s*|path\s*=\s*)?\"([^\"]*)\"", head)
        if ep:
            verb = ep.group(1).upper().replace("REQUEST", "ANY").replace("ROUTE", "ANY")
            return "Endpoint %s %s" % (verb, ep.group(2))
        if n.type in ("constructor_declaration", "secondary_constructor", "init_declaration",
                      "compact_constructor_declaration") or f.name in ("__init__", "constructor", "initialize", "new") and f.in_class:
            return "Constructor"
        words = head.split("(")[0]
        private = bool(re.search(r"\bprivate\b", words)) or (self.lang == "python" and f.name.startswith("_") and not f.name.startswith("__")) \
            or (self.lang == "go" and f.name[:1].islower()) or (self.lang == "rust" and not re.search(r"\bpub\b", words))
        static = bool(re.search(r"\bstatic\b", words)) or "staticmethod" in f.decorators
        is_async = bool(re.search(r"\basync\b", words))
        base = "Method" if f.in_class else "Function"
        if n.type in L.ANON_FUNCTIONS and not f.in_class:
            base = "Function"
        k = ("Static " + base.lower()) if static else base
        if private and self.lang not in ("rust", "go"):
            k = "Private " + k.lower()
        if is_async:
            k = "Async " + k.lower()
        return k

    # ---- steps ---------------------------------------------------------------------------
    def statements(self, n):
        if n is None:
            return []
        if n.type in CONTAINER_TYPES or n.type.endswith("block") or n.type.endswith("_body"):
            out = []
            for c in n.named_children:
                if c.type in L.COMMENTS:
                    continue
                if c.type in CONTAINER_TYPES and c.type not in ("else_clause",):
                    out.extend(self.statements(c))
                else:
                    out.append(c)
            return out
        return [n]

    def direct_calls(self, n, out=None, top=True):
        """Calls in n, not looking inside nested compound statements or nested functions."""
        if out is None:
            out = []
        if n is None:  # an empty `try { }`
            return out
        if not top and (n.type in L.COMPOUND or n.type in L.FUNCTIONS or n.type in L.ANON_FUNCTIONS or n.type in L.CATCHES):
            return out
        if n.type in L.CALLS or n.type == "explicit_constructor_invocation":
            nm = self.callee(n)
            if nm and nm not in out:
                out.append(nm)
            # outer calls only: look into the receiver (a().b()), not into the arguments
            for c in n.named_children:
                if c.type not in ("arguments", "argument_list", "value_arguments", "call_suffix", "token_tree"):
                    self.direct_calls(c, out, top=False)
            return out
        for c in n.named_children:
            self.direct_calls(c, out, top=False)
        return out

    def callee(self, n):
        if n.type == "explicit_constructor_invocation":
            return self.text(n).split("(")[0].strip() + "(…)"
        if n.type in ("object_creation_expression", "new_expression"):
            c = n.child_by_field_name("type") or n.child_by_field_name("constructor")
            return "new " + self.text(c).split("<")[0] if c is not None else None
        if n.type == "method_invocation":
            obj, nm = n.child_by_field_name("object"), n.child_by_field_name("name")
            s = (self.text(obj) + "." if obj is not None else "") + (self.text(nm) if nm is not None else "")
        elif n.type == "macro_invocation":
            c = n.child_by_field_name("macro")
            s = (self.text(c) if c is not None else self.text(n).split("!")[0]) + "!"
        else:
            c = n.child_by_field_name("function") or n.child_by_field_name("name") or n.child_by_field_name("method") \
                or (n.named_children[0] if n.named_children else None)
            s = self.text(c) if c is not None else ""
            if n.type == "member_call_expression":
                obj = n.child_by_field_name("object")
                s = (self.text(obj) + "->" if obj is not None else "") + s
            if n.type == "call" and self.lang == "ruby":
                recv, meth = n.child_by_field_name("receiver"), n.child_by_field_name("method")
                s = ((self.text(recv) + ".") if recv is not None else "") + (self.text(meth) if meth is not None else s)
        s = re.sub(r"\s+", "", s)
        prev = None
        while prev != s:  # drop argument lists, innermost first: a(b(c)).d -> a.d
            prev, s = s, re.sub(r"\([^()]*\)|\[[^\[\]]*\]|<[^<>]*>", "", s)
        s = re.sub(r"^(this|self|\$this)(\.|->)", "", s)
        parts = re.split(r"\.|->|::", s)
        s = ".".join(parts[-2:]) if len(parts) > 1 else s
        return short(s + "()", 120) if s else None  # long names stay whole: a cut name links to nothing

    def cond_text(self, n):
        c = n.child_by_field_name("condition") or n.child_by_field_name("value") or n.child_by_field_name("subject")
        if c is None:
            kids = [k for k in n.named_children if k.type not in CONTAINER_TYPES and not k.type.endswith("block")]
            c = kids[0] if kids else None
        t = self.text(c) if c is not None else ""
        t = t.strip()
        if t.startswith("(") and t.endswith(")"):
            t = t[1:-1]
        return short(t, 50)

    def branch_bodies(self, n):
        """(consequence, alternative) for an if-like node."""
        cons = n.child_by_field_name("consequence") or n.child_by_field_name("body") or next(
            (c for c in n.named_children if c.type in ("block", "statement_block", "then", "compound_statement", "control_structure_body")), None)
        alt = n.child_by_field_name("alternative") or next(
            (c for c in n.named_children if c.type in ("else_clause", "else", "elif_clause", "else_if_clause")), None)
        return cons, alt

    def loop_body(self, n):
        return n.child_by_field_name("body") or next(
            (c for c in n.named_children if c.type in ("block", "statement_block", "do_block", "compound_statement", "control_structure_body")), None)

    def try_parts(self, n):
        body = n.child_by_field_name("body") or next(
            (c for c in n.named_children if c.type in ("block", "statement_block", "compound_statement", "statements")), None)  # "statements": Kotlin
        catches = [c for c in n.named_children if c.type in L.CATCHES]
        fin = next((c for c in n.named_children if c.type in L.FINALLY), None)
        if self.lang == "ruby" and body is None:
            body = n
        return body, catches, fin

    def catch_types(self, c):
        body = c.child_by_field_name("body") or next(
            (k for k in c.named_children if k.type in ("block", "statement_block", "then", "compound_statement", "statements")), None)
        head = self.before(c, body) if body is not None else self.text(c).split("\n")[0]
        head = re.sub(r"^\s*(catch|except\*?|rescue)\b", "", head)
        # a comment on the handler line (`except Exception:  # noqa: BLE001 - why`) names no error type
        head = re.sub(r"/\*.*?\*/|(#|//)[^\n]*", "", head, flags=re.S)
        head = re.sub(r"\bas\s+\w+|=>\s*\w+", "", head)
        types = re.findall(r"\b([A-Z]\w*(?:\.[A-Z]\w*)*)\b", head)
        types = [t for t in types if t not in ("Exception",)] or (["Exception"] if "Exception" in head else [])
        return " | ".join(dict.fromkeys(types)) or "any error"

    def catch_summary(self, c, in_loop):
        body = c.child_by_field_name("body") or next(
            (k for k in c.named_children if k.type in ("block", "statement_block", "then", "compound_statement", "statements")), None)
        sts = [s for s in self.statements(body if body is not None else c) if s.type not in L.COMMENTS]
        if self.lang == "ruby" and body is None:
            sts = [s for s in c.named_children if s.type not in ("exceptions", "exception_variable") and s.type not in L.COMMENTS]
        if not sts or all(s.type in ("pass_statement", "empty_statement") or self.text(s).strip() in ("pass", ";", "...") for s in sts):
            return "does nothing (the error is swallowed)", True
        parts, ends = [], False
        for s in sts:
            txt = self.text(s)
            if s.type in L.THROWS or re.match(r"\s*(throw|raise)\b", txt):
                parts.append("rethrows")
                ends = True
            elif s.type in L.RETURNS or re.match(r"\s*return\b", txt):
                parts.append("returns" + (" " + short(txt.strip()[6:].rstrip(";"), 30) if len(txt.strip()) > 7 else ""))
                ends = True
            elif s.type in L.IFS:
                cons, _ = self.branch_bodies(s)
                inner = " ".join(self.text(x) for x in self.statements(cons))
                if re.match(r"\s*(throw|raise)\b", inner):
                    parts.append("gives up (throws) when %s" % self.cond_text(s))
                else:
                    parts.append("checks %s" % self.cond_text(s))
            else:
                cs = self.direct_calls(s)
                if cs and all(re.match(r"(log|logger|LOG|LOGGER|console|logging|Log|slog|print|puts|eprintln|fmt\.Print)", x) for x in cs):
                    parts.append("logs it")
                elif cs:
                    parts.append(" → ".join(cs[:2]))
                elif re.search(r"[^=!<>]=[^=]", txt):
                    parts.append("sets " + short(re.split(r"[+\-*/]?=", txt)[0].strip().split()[-1] if txt.strip() else txt, 20))
        logs_only = all(p == "logs it" for p in parts)
        if not ends:
            parts.append("then tries again" if in_loop else "and carries on")
        return ", ".join(parts), logs_only and not ends

    def is_guard(self, n):
        """if <cond> { throw/return } with no else -> ('throw'|'return', detail)."""
        cons, alt = self.branch_bodies(n)
        if alt is not None:
            return None
        sts = self.statements(cons)
        return self.way_out(sts[0]) if len(sts) == 1 else None

    def longer(self, n):
        """The same for a block that does more first: (what it ends with, the names called before that, ".name" for a method, ""
        for a change of an object without a call). None when a line before can leave it another way."""
        cons, alt = self.branch_bodies(n)
        sts = self.statements(cons)
        end = self.way_out(sts[-1]) if alt is None and len(sts) > 1 else None
        if not end or any(re.search(r"\b(return|continue|break|yield|goto|_?exit|abort%s)\b" % (
                "" if end[0] == "throw" else "|raise|throw|panic"), self.text(s)) for s in sts[:-1]):
            return None
        calls, todo = [], list(sts[:-1])
        for x in todo:
            if x.type in L.CALLS:
                calls.append(re.sub(r"^.*(\.\w+)$", r"\1", (self.callee(x) or "?").removesuffix("()"), flags=re.S))  # a method keeps its dot
            elif re.match(r"del|global|nonlocal|update_expr|inc_|dec_|send_|assignment_expr|.*unary", x.type) and re.match(
                    r"(del(ete)?|global|nonlocal)\b|[+-]{2}|.*[+-]{2}\W*$|(?s:.*)(=|<-)", self.text(x)) or "assignment" in x.type and re.search(
                    r"[.\[]|^\*", self.text(x.child_by_field_name("left") or x.named_children[0])):
                calls.append("")  # `del rows[i]`, `x.gone = True`, `count = 0` of a name declared elsewhere
            todo += x.named_children
        return end, calls

    def way_out(self, s):
        txt = self.text(s).strip()
        if s.type in L.THROWS or re.match(r"(throw|raise)\b", txt) or re.match(r"panic!?\(", txt):
            x = re.search(r"(?:new\s+|raise\s+)?([A-Z]\w*)", txt)
            return "throw", x.group(1) if x else "an error"
        if s.type in L.RETURNS or re.match(r"return\b", txt):
            return "return", short(txt[6:].rstrip(";").strip(), 30)
        if re.match(r"(continue|break)\b", txt):
            return txt.split()[0].rstrip(";"), ""
        return None

    def label(self, s, depth, in_loop, steps):
        t = s.type
        line, col = s.start_point[0] + 1, s.start_point[1]
        if t in L.IFS:
            g = self.is_guard(s)
            cond = self.cond_text(s)
            if g and g[0] == "throw":
                steps.append((line, col, "Guard: if %s → throw %s" % (cond, g[1]), "guard", depth))
                return
            if g and g[0] == "return":
                steps.append((line, col, "Early return: if %s → return %s" % (cond, g[1]), "return", depth))
                return
            if g:
                steps.append((line, col, "If %s → %s" % (cond, g[0]), "branch", depth))
                return
            cons, alt = self.branch_bodies(s)
            calls = self.direct_calls(cons) if cons is not None else []
            bits = [" → ".join(calls[:3])] if calls else []
            if alt is not None:
                bits.append("else …")
            steps.append((line, col, "If %s%s" % (cond, (": " + "; ".join(bits)) if bits else ""), "branch", depth))
            self.label_body(cons, depth + 1, in_loop, steps, only_compound=True)
            while alt is not None:
                if alt.type in L.IFS or alt.type in ("elif_clause", "else_if_clause"):
                    steps.append((alt.start_point[0] + 1, alt.start_point[1], "Else if %s" % self.cond_text(alt), "branch", depth))
                    c2, alt = self.branch_bodies(alt)
                    self.label_body(c2, depth + 1, in_loop, steps, only_compound=True)
                    continue
                inner = [k for k in alt.named_children if k.type not in L.COMMENTS]
                if len(inner) == 1 and inner[0].type in L.IFS:
                    alt = inner[0]
                    steps.append((alt.start_point[0] + 1, alt.start_point[1], "Else if %s" % self.cond_text(alt), "branch", depth))
                    c2, alt = self.branch_bodies(alt)
                    self.label_body(c2, depth + 1, in_loop, steps, only_compound=True)
                    continue
                self.label_body(alt, depth + 1, in_loop, steps, only_compound=True)
                break
            return
        if t in L.LOOPS:
            body = self.loop_body(s)
            sts = self.statements(body)
            tr = next((x for x in sts if x.type in L.TRIES), None)
            if tr is not None:
                tb, catches, _ = self.try_parts(tr)
                if catches:
                    tries = " → ".join(self.direct_calls(tb)[:3]) or "the block"
                    summ, _ = self.catch_summary(catches[0], True)
                    steps.append((line, col, "Retry loop: tries %s; on %s → %s" % (tries, self.catch_types(catches[0]), summ), "loop", depth))
                    self.label_body(tb, depth + 1, True, steps, only_compound=True)
                    return
            head = self.before(s, body) if body is not None else self.text(s).split("\n")[0]
            calls = self.direct_calls(body) if body is not None else []
            steps.append((line, col, "Loop %s%s" % (short(head.rstrip("{: \n"), 50), (": " + " → ".join(calls[:3])) if calls else ""), "loop", depth))
            self.label_body(body, depth + 1, True, steps, only_compound=True)
            return
        if t in L.TRIES:
            tb, catches, fin = self.try_parts(s)
            tries = " → ".join(self.direct_calls(tb)[:3]) if tb is not None else ""
            if catches:
                bits = ["on %s → %s" % (self.catch_types(c), self.catch_summary(c, in_loop)[0]) for c in catches[:2]]
                steps.append((line, col, "Try %s; %s" % (tries or "block", "; ".join(bits)), "try", depth))
            else:
                steps.append((line, col, "Try %s (with cleanup)" % (tries or "block"), "try", depth))
            self.label_body(tb, depth + 1, in_loop, steps, only_compound=True)
            return
        if t in L.SWITCHES:
            steps.append((line, col, "%s on %s" % ("Match" if "match" in t or "when" in t else "Switch", self.cond_text(s)), "branch", depth))
            return
        if t in L.WITH:
            head = self.text(s).split("\n")[0]
            steps.append((line, col, short(head.rstrip("{: "), 60), "simple", depth))
            self.label_body(self.loop_body(s), depth + 1, in_loop, steps, only_compound=True)
            return
        if t in L.RETURNS or re.match(r"\s*return\b", self.text(s)):
            steps.append((line, col, "Returns %s" % short(re.sub(r"^\s*return\s*", "", self.text(s)).rstrip(";"), 60), "return", depth))
            return
        if t in L.THROWS or re.match(r"\s*(throw|raise)\b", self.text(s)):
            x = re.search(r"(?:new\s+|raise\s+)([A-Z]\w*)", self.text(s)) or re.search(r"(?:throw|raise)\s+([\w.]+)", self.text(s))
            steps.append((line, col, "Throws %s" % (x.group(1) if x else short(self.text(s), 40)), "throw", depth))
            return
        return "simple"

    def label_body(self, body, depth, in_loop, steps, only_compound=False):
        if body is None or depth > 4:
            return
        run = []

        def flush():
            if run and not only_compound:
                steps.append(self.run_label(run, depth))
            run.clear()

        for s in self.statements(body):
            if s.type in L.FUNCTIONS or s.type in L.CLASSES:
                flush()
                continue
            r = self.label(s, depth, in_loop, steps) if (s.type in L.COMPOUND or s.type in L.RETURNS or s.type in L.THROWS
                                                         or re.match(r"\s*(return|throw|raise)\b", self.text(s))) else "simple"
            if r == "simple":
                run.append(s)
            else:
                flush()
        flush()

    def run_label(self, run, depth):
        s0 = run[0]
        calls = []
        for s in run:
            for c in self.direct_calls(s):
                if c not in calls:
                    calls.append(c)
        if calls:
            title = " → ".join(calls[:4]) + (" …" if len(calls) > 4 else "")
        else:
            sets = []
            for s in run:
                m = re.match(r"\s*(?:(?:let|const|var|val|final|auto|my|local)\s+)?(?:[\w<>\[\],.?]+\s+)?([\w.$\[\]]+)\s*(?::=|\+=|-=|\*=|=(?!=))", self.text(s))
                if m:
                    sets.append(m.group(1).replace("this.", "").replace("self.", ""))
            title = ("Sets " + ", ".join(dict.fromkeys(sets))) if sets else short(self.text(s0), 60)
        return (s0.start_point[0] + 1, s0.start_point[1], title, "simple", depth)


def parse_both(fc):
    """Reads both versions of a changed file. A fault of Witness's own there costs this file's function checks, never the other files': returns what to say, or None."""
    try:
        fc.head_mod, fc.base_mod = (parse(fc.path, x, fc.lang) if fc.lang and x is not None else None for x in (fc.head, fc.base))
    except Exception as e:  # noqa: BLE001
        fc.head_mod = fc.base_mod = None
        return "Witness failed on it: %s" % type(e).__name__


def parse(path, source, lang=None):
    lang = lang or L.language_of(path)
    mod = Module(path, lang, source)
    if not lang:
        return mod
    parser = L.parser_for(lang)
    if parser is None:
        return mod
    b = source.encode("utf-8")
    tree = parser.parse(b)
    p = _P(b, lang, path)
    funcs, imports = [], []
    p.collect(tree.root_node, [], funcs, imports)
    for f in funcs:
        steps = []
        if f.body is not None:
            p.label_body(f.body, 0, False, steps)
        f.steps = sorted(steps, key=lambda x: (x[0], x[4]))
        f.facts = facts(p, f)
    mod.functions = funcs
    mod.imports = imports
    mod.parsed = True
    mod._p, mod._tree = p, tree
    return mod


CHAIN_ASSERT = re.compile(r"\.(expect\w*|andExpect|should\w*|assertThat)\s*\(|^\s*(assertThat|expect)\s*\(")
MATCHER = re.compile(r"\.(is[A-Z]\w*|has[A-Z]\w*|contains\w*|toBe\w*|toEqual|toStrictEqual|toMatch\w*|toHave\w*|toThrow\w*|"
                     r"toContain\w*|isEqualTo|value|exists|doesNotExist|andExpect|expectStatus|expectHeader|equals|matches|"
                     r"startsWith|endsWith|isTrue|isFalse|isNull|isNotNull|isEmpty|isNotEmpty|eq|to)\s*\(")


# calls that change something outside the function: a check meant to stop them must run before them
EFFECT = re.compile(r"^(save|write\w*|delete\w*|remove|destroy|update\w*|insert\w*|commit|send\w*|post|put|patch|"
                    r"charge|pay\w*|refund|transfer\w*|withdraw|deposit|execute|exec|run_sql|grant\w*|revoke|publish|"
                    r"emit|upload|unlink|rmtree|drop\w*|create\w*|add_?user|set_?password|setPassword|persist|"
                    r"store|flush|enqueue|dispatch|approve|apply)$", re.I)


def facts(p, f):
    """Facts the detectors compare between base and head."""
    out = {"asserts": [], "catches": [], "guards": [], "longer": [], "conditions": [], "effects": []}

    def leaves(x, deep=0):
        """Whether nothing after this branch runs once it was taken. Of a chain longer than 20 it isn't asked."""
        x = (p.statements(x) or [x])[-1] if x is not None else None
        if x is None or x.type in L.IFS:
            return x is not None and leaves(p.branch_bodies(x)[0], deep) and others_leave(x, deep)
        return bool(re.match(r"(raise|throw|return|continue|break)\b|(\w+\.)?(abort|_?exit|panic!?)\(", p.text(x).strip()))

    def others_leave(n, deep=0):
        """The same of every other branch of this `if`, the one for "none of them" included."""
        x, alts = p.branch_bodies(n)[1] if n.type != "elif_clause" else n.next_named_sibling, []
        while x is not None and len(alts) <= 20:  # Python's branches stand beside each other
            alts += [x] if x.type not in L.COMMENTS else []
            x = x.next_named_sibling if x.type in ("elif_clause", "comment") else None
        if deep + len(alts) > 20:
            return True
        return bool(alts) and alts[-1].type != "elif_clause" and all(
            leaves(p.branch_bodies(x)[0] if x.type == "elif_clause" else x, deep + 1) for x in alts)

    def walk(n, under=()):
        t = n.type
        if n is not f.node and (t in L.FUNCTIONS) and not f.is_test:
            return
        if t in L.CALLS:
            c = p.callee(n) or ""
            nm = c[:-2] if c.endswith("()") else c
            txt = p.text(n)
            if EFFECT.search(nm.split(".")[-1]):
                out["effects"].append(dict(line=n.start_point[0] + 1, callee=nm))
            if L.ASSERT_CALL.match(nm) or nm.startswith(("assert", "expect", "XCTAssert")) or ".assert" in nm \
                    or nm.startswith(("t.Error", "t.Fatal", "require.", "assert.")) or CHAIN_ASSERT.search(txt):
                # a fluent chain (expectStatus().isOk().expectBody().jsonPath(..).isEqualTo(..)) checks several things
                # ... including assertions nested in it (.value(body -> { assertThat(body)... }))
                nested = len(re.findall(r"\b(assert\w*|expect)\s*\(", txt)) - (1 if re.match(r"\s*(assert\w*|expect)\s*\(", txt) else 0)
                weight = max(1, len(MATCHER.findall(txt)) + max(nested, 0))
                out["asserts"].append((n.start_point[0] + 1, short(txt, 200), weight))
                return  # count the outermost assertion only: expect(x).toBe(5) is one check
        elif t == "assert_statement":
            out["asserts"].append((n.start_point[0] + 1, short(p.text(n), 200), 1))
        elif t in L.CATCHES:
            summ, swallowed = p.catch_summary(n, False)
            empty = summ.startswith("does nothing")
            done = next((c for c in n.parent.named_children if c.type == "else_clause"), None) or p.try_parts(n.parent)[0]
            code = lambda xs: [re.sub(r"\s+", " ", p.text(x)).strip().rstrip("; ") for x in xs if x.type not in L.COMMENTS]
            beside = n.parent.parent.named_children if n.parent.parent is not None else []
            body = n.child_by_field_name("body") or next((c for c in n.named_children if c.type == "block"), None)
            out["catches"].append(dict(line=n.start_point[0] + 1, types=p.catch_types(n), summary=summ,
                                       swallowed=empty or swallowed, empty=empty,
                                       does=code(p.statements(body)) if body is not None else [],
                                       # success has left: what comes after the `try` runs only on an error, as this does
                                       after=code(x for x in beside if x.start_byte > n.parent.start_byte)[:1] if leaves(done) else [],
                                       norm=re.sub(r"\s+", " ", p.text(n)).strip()))
        elif t in L.IFS:
            g = p.is_guard(n)
            cond = p.cond_text(n)
            c = n.child_by_field_name("condition")
            lits = []
            if c is not None:
                collect_literals(p, c, lits)
            then = []
            collect_literals(p, p.branch_bodies(n)[0], then) if p.branch_bodies(n)[0] is not None else None
            more = None if g else p.longer(n)
            out["conditions"].append(dict(line=n.start_point[0] + 1, cond=cond, literals=lits, then=then,
                                          norm=re.sub(r"\s+", " ", p.text(c) if c is not None else cond)))
            if g or more:
                end, calls = more or (g, ())
                out["guards" if g else "longer"].append(dict(line=n.start_point[0] + 1, cond=cond, action=end[0], detail=end[1], under=under, calls=calls,
                                          norm=re.sub(r"\s+", "", p.text(c) if c is not None else cond)))
        elif t in ("case_clause", "switch_case", "switch_label", "when_entry", "match_arm", "expression_case"):
            lits = []
            collect_literals(p, n, lits, depth_limit=2)
            then = []
            collect_literals(p, n, then)
            out["conditions"].append(dict(line=n.start_point[0] + 1, cond=short(p.text(n).split("\n")[0], 50),
                                          literals=lits, then=then, norm=short(p.text(n).split("\n")[0], 200)))
        then, no = under, under
        if t in L.IFS:  # what is inside runs only on its condition: with the lines that run after it either way, if any
            body, last = p.branch_bodies(n)[0], n.parent.named_children[-1] if n.parent is not None else n
            here = lambda left, cond: () if left else ((re.sub(r"\s+", "", cond), cond, (n.end_point[0] + 1, last.end_point[0] + 1)),)
            then, no = under + here(others_leave(n), p.cond_text(n)), under + here(leaves(body), "not (%s)" % p.cond_text(n))
            no = no if body is not None else then
        for c in n.named_children:
            walk(c, then if t not in L.IFS or body is None or c.start_byte < body.end_byte else no)

    walk(f.node)
    return out


def collect_literals(p, n, out, depth_limit=8, depth=0):
    if depth > depth_limit:
        return
    if n.type in L.NUMBERS or n.type in L.STRINGS:
        out.append(p.text(n).strip("'\"`"))
        return
    for c in n.named_children:
        collect_literals(p, c, out, depth_limit, depth + 1)
