"""Contracts between services: what each repository provides and what it consumes. Uses no AI.

Services rarely call each other's functions. They talk through contracts: HTTP routes, gRPC methods and
messages on a queue. This module reads one repository and writes down, for every service in it:

  provides   HTTP routes it serves, gRPC services it implements, messages it handles
  consumes   URLs it calls, gRPC methods it calls through a client, messages it publishes

each with the file, line and function. A team can publish that manifest (.witness/contracts.json) without
sharing its code. `join` takes the manifests of many repositories and links consumers to providers.

The rule is the same as for the code map: a link is made only on an exact contract match. A URL whose path is
built at run time, a host that maps to no known service, or a path that two services both serve stays
unlinked, and is reported as such rather than guessed.

  python -m witness_review contracts [--repo .] [--out .witness/contracts.json]
"""
import json
import os
import re
import sys

from . import codemap as C

MANIFEST_VERSION = 1
U = "\x00"  # a part of a string that is only known at run time

BUILD_FILES = ("Dockerfile", "pom.xml", "build.gradle", "build.gradle.kts", "package.json", "go.mod",
               "pyproject.toml", "setup.py", "requirements.txt", "Cargo.toml")
GENERIC_DIRS = {"src", "app", "server", "service", "main", "api", "backend", "cmd", "web"}
GENERATED = re.compile(r"(_pb2(_grpc)?\.py|\.pb\.go|_grpc\.pb\.go|\.pb\.(cc|h)|Grpc\.java|/genproto/|/generated?/"
                       r"|\.g\.cs$|\.designer\.cs$|/node_modules/|\.min\.js$)", re.I)
VERBS = ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")


# ---- reading strings out of source --------------------------------------------------------------

STR = re.compile(r'''(?P<prefix>\$@|@\$|\$|f|F|r|R|b|B|rb|br|u)?(?P<q>"""|\'\'\'|"|'|`)''')


def _string_end(text, i, q):
    j = i
    while j < len(text):
        if text.startswith(q, j):
            return j
        if text[j] == "\\" and q not in ("'''", '"""'):
            j += 2
            continue
        if text[j] == "\n" and q in ("'", '"'):
            return -1
        j += 1
    return -1


def _balanced(text, i, open_ch="(", close_ch=")"):
    """Index just past the bracket closing the one at text[i] (strings respected), or -1."""
    depth, j = 0, i
    while j < len(text):
        ch = text[j]
        if ch in "\"'`":
            m = STR.match(text, j)
            q = m.group("q") if m else ch
            e = _string_end(text, j + len(q), q)
            if e < 0:
                return -1
            j = e + len(q)
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return -1


def split_top(text, sep=","):
    """Split on sep where it is not inside brackets or strings."""
    out, depth, cur, j = [], 0, [], 0
    while j < len(text):
        ch = text[j]
        if ch in "\"'`":
            m = STR.match(text, j)
            q = m.group("q") if m else ch
            e = _string_end(text, j + len(q), q)
            if e < 0:
                cur.append(text[j:])
                break
            cur.append(text[j:e + len(q)])
            j = e + len(q)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if depth == 0 and text.startswith(sep, j):
            out.append("".join(cur))
            cur = []
            j += len(sep)
            continue
        cur.append(ch)
        j += 1
    out.append("".join(cur))
    return [x.strip() for x in out if x.strip()]


class Strings:
    """Evaluates string expressions in one file: literals, + concatenation, template strings, format calls,
    constants and small helpers in the same file. Anything else becomes U (known only at run time)."""

    ASSIGN = re.compile(r"""(?:^|[\s;{(,])(?:(?:const|let|var|val|final|static|readonly|private|public|protected|internal|"""
                        r"""String|string|str|auto)\s+)*([A-Za-z_$][\w$]*)\s*(?::\s*[\w<>\[\]?.]+\s*)?(?:=|:=)(?![=>])\s*""")
    PROP = re.compile(r"""(?:^|[\s{,])["']?([A-Za-z_$][\w$]*)["']?\s*:\s*(?=["'`]|util\.format|String\.format|[\w.]+\s*\+)""")

    def __init__(self, text, funcs, repo_props=None):
        self.text = text
        self.funcs = funcs or []
        self.line_starts = [0] + [m.end() for m in re.finditer(r"\n", text)]
        self.repo_props = repo_props or {}
        self.assigns = {}  # name -> [(line, expr)]
        for m in self.ASSIGN.finditer(text):
            expr = self._expr_at(m.end())
            if expr:
                self.assigns.setdefault(m.group(1), []).append((self.line_of(m.start(1)), expr))
        self.props = {}
        for m in self.PROP.finditer(text):
            expr = self._expr_at(m.end())
            if expr:
                self.props.setdefault(m.group(1), []).append(expr)
        self.modules = set(re.findall(r"(?:^|[\s,;(])([A-Za-z_$][\w$]*)\s*=\s*require\(", text)) | \
            set(re.findall(r"import\s+(?:\*\s+as\s+)?(\w+)\s+from\b", text))
        self.helpers = {}  # function name -> (params, return expression)
        for m in re.finditer(r"(?:def|function|func|String|string|str|URI|Uri|private|public|static|fun)\s+"
                             r"([A-Za-z_]\w*)\s*\(([^()]*)\)[^{:\n]*[{:]\s*\n?\s*return\s+", text):
            expr = self._expr_at(m.end())
            if expr:
                params = [re.split(r"[\s:]", p.strip().split("=")[0].strip())[-1] if " " in p.strip() and ":" not in p
                          else p.strip().split(":")[0].split("=")[0].strip() for p in m.group(2).split(",") if p.strip()]
                self.helpers[m.group(1)] = (params, expr)

    def line_of(self, pos):
        lo, hi = 0, len(self.line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.line_starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def _expr_at(self, i):
        """The expression starting at i, up to the end of the statement (top-level ; , newline or closing bracket)."""
        depth, j = 0, i
        while j < len(self.text):
            ch = self.text[j]
            if ch in "\"'`":
                m = STR.match(self.text, j)
                q = m.group("q") if m else ch
                e = _string_end(self.text, j + len(q), q)
                if e < 0:
                    return None
                j = e + len(q)
                continue
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0 and ch in ";,":
                break
            elif depth == 0 and ch == "\n":
                nxt = self.text[j:j + 200].lstrip()
                prev = self.text[i:j].rstrip()
                if not (nxt.startswith(("+", ".", "?", ":")) or prev.endswith(("+", "(", ","))):
                    break
            j += 1
        out = self.text[i:j].strip()
        return out if out and len(out) < 600 else None

    def _fn_at(self, line):
        best = None
        for f in self.funcs:
            if f["start"] <= line <= f["end"] and (best is None or f["start"] >= best["start"]):
                best = f
        return best

    def lookup(self, name, line, depth):
        """The value of a variable or constant at a line: the latest assignment in the same function, else a
        single file-level value, else a property of that name (this file, then the repository).
        A dotted name (req.url) is only read when its owner is a module this file imports (endpoints.cartsUrl)
        or a class (Constants.BASE_URL); a field of some object is a run-time value."""
        base = name.split(".")[-1]
        if "." in name:
            owner = name.split(".")[-2]
            if owner in getattr(self, "modules", ()):
                vals = self.repo_props.get(base, [])
                return vals[0] if len(vals) == 1 else U
            if not owner[:1].isupper():
                return U
            outside = {self.eval(e, line, depth + 1) for ln, e in self.assigns.get(base, []) if not self._fn_at(ln)}
            if len(outside) == 1:
                return outside.pop()
            vals = self.repo_props.get(base, [])
            return vals[0] if len(vals) == 1 and base.isupper() else U
        cands = self.assigns.get(base, [])
        fn = self._fn_at(line)
        if fn:
            local = [(ln, e) for ln, e in cands if fn["start"] <= ln < line]
            if local:
                return self.eval(max(local)[1], max(local)[0], depth + 1)
        outside = [e for ln, e in cands if not self._fn_at(ln)]
        values = {self.eval(e, line, depth + 1) for e in outside}
        if len(values) == 1:
            return values.pop()
        props = {self.eval(e, line, depth + 1) for e in self.props.get(base, [])}
        if len(props) == 1:
            return props.pop()
        return U

    def alternatives(self, name, line):
        """Values a local variable may hold at a line when it is set in both arms of an if/else
        (url = a; else url = b), or None when there is one value."""
        fn = self._fn_at(line)
        if not fn:
            return None
        fresh = [(ln, e) for ln, e in self.assigns.get(name, []) if fn["start"] <= ln < line
                 and not re.search(r"\b" + re.escape(name) + r"\b", e)]
        if len(fresh) < 2:
            return None
        (l1, e1), (l2, e2) = fresh[-2], fresh[-1]
        between = self.text[self.line_starts[l1 - 1]:self.line_starts[min(l2, len(self.line_starts)) - 1]]
        if not re.search(r"\belse\b|\belif\b|\bcase\b|\bdefault\s*:", between):
            return None
        vals = []
        for ln, e in ((l1, e1), (l2, e2)):
            v = self.eval(e, ln)
            if v != U and v not in vals:
                vals.append(v)
        return vals if len(vals) > 1 else None

    def literal(self, tok, line, depth):
        m = STR.match(tok)
        prefix, q = (m.group("prefix") or ""), m.group("q")
        body = tok[len(prefix) + len(q):-len(q)] if tok.endswith(q) else tok[len(prefix) + len(q):]
        if q == "`":  # JS template
            return re.sub(r"\$\{([^}]*)\}", lambda mm: self.eval(mm.group(1), line, depth + 1), body)
        if "$" in prefix:  # C# interpolation
            return re.sub(r"\{([^{}]*)\}", lambda mm: self.eval(mm.group(1).split(":")[0], line, depth + 1), body)
        if prefix in ("f", "F"):  # Python f-string
            return re.sub(r"\{([^{}]*)\}", lambda mm: self.eval(mm.group(1).split("!")[0].split(":")[0], line, depth + 1),
                          body)
        return body

    def eval(self, expr, line, depth=0):
        if depth > 6 or not expr:
            return U
        expr = expr.strip()
        while expr.startswith("(") and _balanced(expr, 0) == len(expr):
            expr = expr[1:-1].strip()
        parts = split_top(expr, "+")
        if len(parts) > 1:
            return "".join(self.eval(p, line, depth + 1) for p in parts)
        e = expr
        m = STR.match(e)
        if m and (e.startswith(m.group(0))) and _string_end(e, len(m.group(0)), m.group("q")) == len(e) - len(m.group("q")):
            return self.literal(e, line, depth)
        # format calls: util.format / String.format / fmt.Sprintf / string.Format / "..".format(...)
        fm = re.match(r"(?:util\.format|String\.format|fmt\.Sprintf|string\.Format|String\.Format)\s*\(", e)
        if fm and _balanced(e, fm.end() - 1) == len(e):
            args = split_top(e[fm.end():-1])
            if not args:
                return U
            fmt = self.eval(args[0], line, depth + 1)
            vals = [self.eval(a, line, depth + 1) for a in args[1:]]
            it = iter(vals)
            out = re.sub(r"%[-+ #0]*\d*(?:\.\d+)?[sdvqfx]|\{\d+\}", lambda _m: next(it, U), fmt)
            return out
        cm = re.match(r"([A-Za-z_$][\w$.]*)\s*\(", e)
        if cm and _balanced(e, cm.end() - 1) == len(e):
            name = cm.group(1).split(".")[-1]
            if name in self.helpers:
                params, body = self.helpers[name]
                args = split_top(e[cm.end():-1])
                sub = Strings.__new__(Strings)
                sub.__dict__.update(self.__dict__)
                vals = {p: self.eval(a, line, depth + 1) for p, a in zip(params, args)}
                sub.assigns = dict(self.assigns)
                sub.funcs = []
                out = sub._eval_with(body, vals, depth + 1)
                return out
            if name in ("toString", "trim", "toUri", "toURI", "build", "encode"):
                inner = e[:cm.start(1) + len(cm.group(1)) - len(name) - 1]
                return self.eval(inner, line, depth + 1) if inner else U
            return U
        if re.fullmatch(r"(?:this\.|self\.)?[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", e):
            name = re.sub(r"^(this|self)\.", "", e)
            if name in ("null", "None", "nil", "undefined", "true", "false"):
                return U
            return self.lookup(name, line, depth)
        return U

    def _eval_with(self, body, vals, depth):
        parts = split_top(body, "+")
        out = []
        for p in parts:
            p = p.strip()
            out.append(vals[p] if p in vals else self.eval(p, 0, depth + 1))
        return "".join(out)


# ---- services inside a repository ---------------------------------------------------------------

def _service_dirs(root, files):
    """Top-most folders below the root that look like a deployable unit (a Dockerfile or build file)."""
    cands = set()
    for d, ds, fs in os.walk(root):
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        ds[:] = [x for x in ds if x not in C.SKIP_DIRS and not x.startswith(".") and x not in ("test", "tests")]
        if rel != "." and (any(f in fs for f in BUILD_FILES) or any(f.endswith(".csproj") for f in fs)):
            cands.add(rel)
    top = sorted(c for c in cands if not any(c.startswith(o + "/") for o in cands))
    # a folder holding a single service and nothing else (repo/src/main...) is not a split
    return [t for t in top if any(p.startswith(t + "/") for p in files)]


def _svc_name(rel, repo):
    parts = [p for p in rel.split("/") if p]
    while parts and parts[-1].lower() in GENERIC_DIRS:
        parts.pop()
    return parts[-1] if parts else repo


def norm_host(h):
    h = h.lower().split("://")[-1]
    h = h.split("/")[0].split("@")[-1].split(":")[0]
    h = h.split(U)[0]
    return h.split(".")[0]


SUFFIXES = ("-service", "_service", "service", "-svc", "-api", ".api", "-server", "-app")


def _bare(n):
    n = n.lower()
    for s in SUFFIXES:
        if n.endswith(s) and len(n) > len(s) + 1:
            return n[: -len(s)]
    return n


def services(root, files):
    repo = os.path.basename(os.path.abspath(root))
    dirs = _service_dirs(root, files)
    if len(dirs) <= 1:
        svcs = [{"name": repo, "dir": "", "aliases": {repo.lower()}}]
    else:
        svcs = [{"name": _svc_name(d, repo), "dir": d, "aliases": {_svc_name(d, repo).lower(), d.split("/")[-1].lower()}}
                for d in dirs]
        svcs.append({"name": repo, "dir": "", "aliases": set()})  # files outside any service
    by_dir = {s["dir"]: s for s in svcs}

    def owner(path):
        best = by_dir.get("")
        for s in svcs:
            if s["dir"] and (path == s["dir"] or path.startswith(s["dir"] + "/")) and \
                    (best is None or len(s["dir"]) > len(best["dir"])):
                best = s
        return best

    # names the service is deployed under: spring.application.name, package.json name, docker-compose, Aspire
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x not in C.SKIP_DIRS and not x.startswith(".")]
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        rel = "" if rel == "." else rel
        for f in fs:
            full = os.path.join(d, f)
            if re.fullmatch(r"(application|bootstrap)(-\w+)?\.(ya?ml|properties)", f):
                txt = C.read_text(full) or ""
                m = re.search(r"spring\.application\.name\s*[=:]\s*([\w.-]+)", txt) or \
                    re.search(r"application:\s*\n\s+name:\s*([\w.-]+)", txt)
                if m and "${" not in m.group(1):
                    owner((rel + "/" + f).lstrip("/"))["aliases"].add(m.group(1).lower())
            elif f == "package.json" and rel:
                try:
                    nm = json.loads(C.read_text(full) or "{}").get("name")
                except ValueError:
                    nm = None
                if isinstance(nm, str):
                    owner(rel + "/package.json")["aliases"].add(nm.split("/")[-1].lower())
            elif re.fullmatch(r"(docker-)?compose[\w.-]*\.ya?ml", f):
                _compose_aliases(C.read_text(full) or "", rel, svcs, owner)
    for path in files:
        if path.endswith(".cs") and ("AppHost" in path or path.endswith("Program.cs")):
            txt = C.read_text(os.path.join(root, path)) or ""
            for proj, alias in re.findall(r'AddProject<Projects\.(\w+)>\(\s*"([\w.-]+)"', txt):
                for s in svcs:
                    if s["dir"] and s["dir"].split("/")[-1].replace(".", "_").lower() == proj.lower():
                        s["aliases"].add(alias.lower())
    return svcs, owner


def _compose_aliases(txt, rel, svcs, owner):
    """services:\n  name:\n    build: ./dir   or   image: org/name"""
    blk = re.search(r"^services:\s*\n((?:[ \t]+.*\n?|\s*\n)*)", txt, re.M)
    if not blk:
        return
    for m in re.finditer(r"^  ([\w.-]+):\s*\n((?:    .*\n?|\s*\n)*)", blk.group(1), re.M):
        name, body = m.group(1), m.group(2)
        b = re.search(r"build:\s*(?:\n\s+context:\s*)?([^\s#]+)", body)
        if b:
            target = os.path.normpath(os.path.join(rel, b.group(1))).replace(os.sep, "/").lstrip("./")
            for s in svcs:
                if s["dir"] and (target == s["dir"] or target.startswith(s["dir"] + "/") or s["dir"].startswith(target + "/")
                                 and target):
                    s["aliases"].add(name.lower())
        img = re.search(r"image:\s*['\"]?([^\s'\"#]+)", body)
        if img:
            base = img.group(1).split("/")[-1].split(":")[0].lower()
            for s in svcs:
                if base and base in s["aliases"]:
                    s["aliases"].add(name.lower())


# ---- extraction ---------------------------------------------------------------------------------

def norm_path(p):
    """A route or URL path as segments: literal text, or '{}' for a parameter / run-time part."""
    if p is None:
        return None
    p = p.split("?")[0].split("#")[0]
    p = re.sub(r"\{[^{}/]*\}", "{}", p)            # {id}, {id:int}, {itemId:.*}
    p = re.sub(r"(?<=/):[A-Za-z_]\w*", "{}", p)     # :id
    p = re.sub(r"<(?:\w+:)?\w+>", "{}", p)          # <id>, <int:id>
    p = p.replace(U, "{}")
    segs = [s for s in p.split("/") if s]
    if segs and segs[-1] in ("**", "*"):  # /a/** (Spring), /a/* (Express): anything below /a
        segs[-1] = "{**}"
    segs = [s if s == "{**}" else "{}" if "{}" in s or s in ("*", "**") else s for s in segs]
    return "/" + "/".join(segs)


def _join(*parts):
    out = "/".join(p.strip("/") for p in parts if p and p.strip("/"))
    return "/" + out


def _fn_for(funcs, line, after=8):
    """The function containing a line, else the first one starting just below it (annotations, decorators)."""
    inside = [f for f in funcs if f["start"] <= line <= f["end"]]
    if inside:
        return max(inside, key=lambda f: f["start"])
    below = [f for f in funcs if line < f["start"] <= line + after]
    return min(below, key=lambda f: f["start"]) if below else None


def _call_args(text, m_end):
    """Arguments of a call whose '(' is at text[m_end-1]."""
    e = _balanced(text, m_end - 1)
    if e < 0:
        return None, m_end
    return split_top(text[m_end:e - 1]), e


def _in_comment(text, pos):
    """True when pos sits in a // line comment or on a line of a /* */ block that starts with *."""
    head = text[text.rfind("\n", 0, pos) + 1:pos].lstrip()
    return head.startswith(("*", "//", "/*", "#"))


SPRING_MAP = re.compile(r"@(Request|Get|Post|Put|Delete|Patch)Mapping\b(\s*\()?")
JAXRS = re.compile(r"@(Path|GET|POST|PUT|DELETE|PATCH|HEAD)\b(\s*\()?")
ASPNET_ATTR = re.compile(r"\[(Route|Http(Get|Post|Put|Delete|Patch))\b(\s*\()?")
CS_MAP = re.compile(r"([A-Za-z_]\w*)\s*\.\s*Map(Get|Post|Put|Delete|Patch|Methods)\s*\(")
CS_GROUP = re.compile(r"(?:var\s+)?([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)\s*\.\s*MapGroup\s*\(")
PY_DECOR = re.compile(r"@([A-Za-z_]\w*)\s*\.\s*(route|get|post|put|delete|patch|api_route)\s*\(")
JS_ROUTE = re.compile(r"\b(app|router|server|api|route|routes|r|e|g|mux|v1|v2|group|fastify|express)\s*\.\s*"
                      r"(get|post|put|delete|patch|all|GET|POST|PUT|DELETE|PATCH|Get|Post|Put|Delete|Patch|"
                      r"HandleFunc|Handle|HandlerFunc)\s*\(")
GO_GORILLA = re.compile(r"\.Methods\(([^)]*)\)\s*\.\s*(Path|PathPrefix)\s*\(")
GO_HTTP = re.compile(r"\bhttp\s*\.\s*(HandleFunc|Handle)\s*\(")

CLIENT_FN = re.compile(
    r"(?:(?P<recv>[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*)\s*\.\s*)?"
    r"(?P<fn>getForObject|getForEntity|postForObject|postForEntity|postForLocation|patchForObject|exchange|"
    r"GetFromJsonAsync|PostAsJsonAsync|PutAsJsonAsync|PatchAsJsonAsync|DeleteFromJsonAsync|GetAsync|PostAsync|"
    r"PutAsync|DeleteAsync|PatchAsync|GetStringAsync|GetStreamAsync|GetByteArrayAsync|"
    r"NewRequestWithContext|NewRequest|fetch|urlopen|uri|url|"
    r"get|post|put|delete|patch|head|request|Get|Post|Head|PostForm)\s*(?:<[\w<>\[\]?,. ]*>)?\s*\(")
CLIENT_RECV = {"axios", "http", "https", "request", "requests", "client", "httpclient", "httpClient", "_httpClient",
               "_http", "restTemplate", "resttemplate", "webClient", "webclient", "session", "httpx", "$http", "$",
               "superagent", "got", "ky", "rest", "restClient", "api", "fetch", "aiohttp", "urllib", "Http", "HttpClient",
               "_client", "httpService", "requestor", "needle"}
SERVER_RECV = {"app", "router", "server", "route", "routes", "r", "e", "g", "mux", "v1", "v2", "group", "fastify",
               "express", "api"}
METHOD_OF = {"getforobject": "GET", "getforentity": "GET", "postforobject": "POST", "postforentity": "POST",
             "postforlocation": "POST", "patchforobject": "PATCH", "getfromjsonasync": "GET", "postasjsonasync": "POST",
             "putasjsonasync": "PUT", "patchasjsonasync": "PATCH", "deletefromjsonasync": "DELETE", "getasync": "GET",
             "postasync": "POST", "putasync": "PUT", "deleteasync": "DELETE", "patchasync": "PATCH",
             "getstringasync": "GET", "getstreamasync": "GET", "getbytearrayasync": "GET", "get": "GET", "post": "POST",
             "put": "PUT", "delete": "DELETE", "patch": "PATCH", "head": "HEAD", "postform": "POST"}


def _first_str(args, strs, line):
    for a in args or []:
        a = re.sub(r"^(value|path|template|pattern|url)\s*=\s*", "", a.strip())
        if a.startswith("{") and a.endswith("}"):  # Java array {"/a", "/b"}: take the first
            inner = split_top(a[1:-1])
            a = inner[0] if inner else a
        v = strs.eval(a, line)
        if v != U and U not in v:
            return v
    return None


def _methods_in(argtext):
    return [v for v in VERBS if re.search(r"(?:RequestMethod|HttpMethod|http\.Method|Method)\.?\s*" + v.capitalize()
                                          + r"\b|['\"]" + v + r"['\"]|\b" + v + r"\b", argtext, re.I)]


def _routes(path, lang, text, strs, funcs, fn_by_name):
    out = []

    def add(method, route, line, handler=None, span=None):
        if route is None:
            return
        hit = None
        if handler:
            hn = re.sub(r"^.*\.", "", handler.strip())
            hit = fn_by_name.get(hn) if re.fullmatch(r"[A-Za-z_]\w*", hn) else None
        rec = {"kind": "http", "method": method, "path": norm_path(route), "raw": route, "file": path, "line": line}
        if hit:  # the handler named at registration is the function serving the route
            rec.update(file=hit[0], line=hit[1]["start"], fn=hit[1]["qual"], registered="%s:%d" % (path, line))
        else:
            fn = _fn_for(funcs, line) if not span else None
            rec["fn"] = fn["qual"] if fn else None
            if fn is None and not span and lang in ("java", "kotlin", "csharp", "scala"):
                pos = strs.line_starts[line - 1] if line - 1 < len(strs.line_starts) else 0
                dm = re.search(r"^\s*(?:@[^\n]*\n\s*|\[[^\n]*\]\s*\n\s*)*(?:(?:public|private|protected|internal|static|async|"
                               r"suspend|override|fun)\s+)*[\w<>\[\],.? ]*?\b(\w+)\s*\(", text[pos:pos + 600], re.M)
                if dm:
                    cls = [c for c in strs.classes if c["start"] <= line <= c["end"]] if hasattr(strs, "classes") else []
                    q = max(cls, key=lambda c: c["start"])["qual"] + "." if cls else ""
                    rec["fn"] = q + dm.group(1)
        if span:
            rec["span"] = span
        out.append(rec)

    if lang in ("java", "kotlin", "scala"):
        prefix_by_class = []  # (line of class, prefix)
        anns = []
        for m in list(SPRING_MAP.finditer(text)) + list(JAXRS.finditer(text)):
            if _in_comment(text, m.start()):
                continue
            args = None
            if m.group(2):
                args, _ = _call_args(text, m.end())
            line = strs.line_of(m.start())
            tail = text[m.end():m.end() + 400] if not m.group(2) else text[_balanced(text, m.end() - 1):][:400]
            is_class = bool(re.match(r"\s*(?:@[\w.]+(?:\([^)]*\))?\s*)*(?:public\s+|abstract\s+|final\s+|open\s+|internal\s+)*"
                                     r"(?:class|interface|object)\b", tail))
            anns.append((m.start(), m.group(1), args or [], line, is_class, text[m.start():m.end() + 200]))
        feign = re.search(r"@FeignClient\s*\(([^)]*)\)", text)
        for pos, kind, args, line, is_class, around in sorted(anns):
            if kind in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"):
                continue
            route = _first_str(args, strs, line) if args else ""
            if is_class:
                prefix_by_class.append((line, route or ""))
                continue
            if feign:
                continue  # an interface describing another service's routes: a client, handled below
            if kind == "Path":
                verbs = [k for p2, k, a2, l2, c2, _ in anns if k in VERBS and abs(l2 - line) <= 3]
                method = verbs[0] if verbs else None
            elif kind == "Request":
                ms = _methods_in(" ".join(a for a in args if "method" in a))
                method = ms[0] if len(ms) == 1 else None
            else:
                method = kind.upper()
            pre = max([p for p in prefix_by_class if p[0] <= line], default=(0, ""))[1]
            add(method, _join(pre, route or ""), line)
    if lang in ("java", "kotlin"):
        # Spring Data REST: @RepositoryRestResource(path = "orders") exposes the repository as routes
        rm = re.search(r"@RepositoryRestResource\s*(\(([^)]*)\))?\s*(?:public\s+)?interface\s+(\w+)", text)
        if rm:
            pm = re.search(r"\bpath\s*=\s*\"([^\"]+)\"", rm.group(2) or "")
            if pm and not re.search(r"exported\s*=\s*false", rm.group(2) or ""):
                base, line = "/" + pm.group(1).strip("/"), strs.line_of(rm.start())
                for meth, sub in (("GET", ""), ("POST", ""), ("GET", "/{id}"), ("PUT", "/{id}"), ("PATCH", "/{id}"),
                                  ("DELETE", "/{id}"), ("GET", "/search")):
                    add(meth, base + sub, line)
                for qm in re.finditer(r"(?:@RestResource\s*\(\s*path\s*=\s*\"([^\"]+)\"[^)]*\)\s*)?[\w<>,\s]+?\b"
                                      r"((?:find|count|exists|delete|get|read|query)\w*By\w*)\s*\(", text[rm.end():]):
                    add("GET", base + "/search/" + (qm.group(1) or qm.group(2)), strs.line_of(rm.end() + qm.start(2)))
    if lang == "csharp":
        groups = {}
        for m in CS_GROUP.finditer(text):
            args, _ = _call_args(text, m.end())
            v = _first_str(args, strs, strs.line_of(m.start()))
            if v is not None:
                groups[m.group(1)] = _join(groups.get(m.group(2), ""), v)
        for m in CS_MAP.finditer(text):
            args, _ = _call_args(text, m.end())
            if not args:
                continue
            line = strs.line_of(m.start())
            route = _first_str(args[:1], strs, line)
            verb = m.group(2).upper()
            method = None if verb == "METHODS" else verb
            add(method, _join(groups.get(m.group(1), ""), route or "") if route is not None else None, line,
                args[1] if len(args) > 1 else None)
        cls_route = None
        for m in ASPNET_ATTR.finditer(text):
            args = _call_args(text, m.end())[0] if m.group(3) else []
            line = strs.line_of(m.start())
            v = _first_str(args, strs, line) if args else ""
            tail = text[m.end():m.end() + 300]
            cm = re.search(r"class\s+(\w+?)(Controller)?\b", tail)
            if m.group(1) == "Route" and cm and re.match(r"[^;{]*?\]\s*(?:\[[^\]]*\]\s*)*(?:public\s+|internal\s+|sealed\s+|"
                                                          r"abstract\s+|partial\s+)*class", tail):
                cls_route = (v or "").replace("[controller]", cm.group(1).lower())
                continue
            if m.group(2):
                add(m.group(2).upper(), _join(cls_route or "", v or ""), line)
    if lang == "python":
        prefixes = dict(re.findall(r"(\w+)\s*=\s*(?:APIRouter|Blueprint)\([^)]*?(?:prefix|url_prefix)\s*=\s*['\"]([^'\"]*)['\"]",
                                   text))
        for m in PY_DECOR.finditer(text):
            args, _ = _call_args(text, m.end())
            line = strs.line_of(m.start())
            route = _first_str(args[:1], strs, line)
            if route is None:
                continue
            verb = m.group(2).upper()
            if verb in ("ROUTE", "API_ROUTE"):
                ms = _methods_in(" ".join(a for a in args if "methods" in a))
                methods = ms or ["GET"]
            else:
                methods = [verb]
            for meth in methods:
                add(meth, _join(prefixes.get(m.group(1), ""), route), line)
    if lang in ("javascript", "typescript", "tsx", "go"):
        for m in JS_ROUTE.finditer(text):
            args, _ = _call_args(text, m.end())
            if not args or len(args) < 2:
                continue
            line = strs.line_of(m.start())
            route = _first_str(args[:1], strs, line)
            if route is None or not route.startswith("/"):
                continue
            fn = m.group(2).upper()
            method = None if fn in ("ALL", "HANDLEFUNC", "HANDLE", "HANDLERFUNC") else fn
            if method is None and lang == "go":
                tail = text[_call_args(text, m.end())[1]:][:120]
                mm = re.match(r"\s*\.\s*Methods\(([^)]*)\)", tail)
                if mm:
                    ms = _methods_in(mm.group(1))
                    method = ms[0] if len(ms) == 1 else None
            handler = args[-1] if re.fullmatch(r"[\w.]+", args[-1]) else None
            end = _call_args(text, m.end())[1]
            add(method, route, line, handler, None if handler else [line, strs.line_of(end)])
        if lang == "go":
            for m in GO_GORILLA.finditer(text):
                args, end = _call_args(text, m.end())
                line = strs.line_of(m.start())
                route = _first_str(args[:1], strs, line)
                ms = _methods_in(m.group(1))
                hm = re.match(r"\s*\.\s*Handler(?:Func)?\s*\(\s*([\w.]+)\s*[,)]", text[end:end + 200])
                if route is not None:
                    add(ms[0] if len(ms) == 1 else None, route.rstrip("/") + ("/**" if m.group(2) == "PathPrefix" else ""), line,
                        hm.group(1) if hm else None)
            for m in GO_HTTP.finditer(text):
                args, _ = _call_args(text, m.end())
                line = strs.line_of(m.start())
                route = _first_str(args[:1], strs, line)
                if route is not None and len(args) > 1:
                    add(None, route, line, args[1] if re.fullmatch(r"[\w.]+", args[1]) else None)
    return out


def _params_of(text, strs, lang, f):
    """Parameter names of a function, read from its header."""
    start = strs.line_starts[max(0, f["start"] - 1)] if f["start"] - 1 < len(strs.line_starts) else 0
    seg = text[start:start + 600]
    i = seg.find(f["name"])
    j = seg.find("(", i if i >= 0 else 0)
    if j < 0:
        return []
    e = _balanced(seg, j)
    if e < 0:
        return []
    out = []
    for prm in split_top(seg[j + 1:e - 1]):
        prm = re.split(r"[=]", prm)[0].strip()
        ids = re.findall(r"[A-Za-z_$][\w$]*", prm.split(":")[0] if lang not in ("go",) else prm)
        if not ids:
            continue
        out.append(ids[-1] if lang in ("java", "csharp", "c", "cpp", "scala", "dart") else ids[0])
    return out


def _clients(path, lang, text, strs, funcs, typed_hosts, wrappers=None, found_wrappers=None):
    """HTTP calls in one file. wrappers: {function name: (method, url parameter index)} for helpers elsewhere in
    the repository that take a URL and make the call (helpers.get(url)); found_wrappers collects new ones."""
    out = []
    cls_at = []  # (start, end, class name) for C# typed clients
    if lang == "csharp" and typed_hosts:
        for m in re.finditer(r"\bclass\s+(\w+)", text):
            cls_at.append((m.start(), m.group(1)))
    seen = set()
    matches = [(m, None) for m in CLIENT_FN.finditer(text)]
    if wrappers:
        wre = re.compile(r"(?:(?P<recv>[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*)\s*\.\s*)?(?P<fn>"
                         + "|".join(re.escape(w) for w in sorted(wrappers)) + r")\s*\(")
        for m in wre.finditer(text):
            before = text[max(0, m.start() - 30):m.start()]
            if re.search(r"(function|def|func|fun)\s*$", before) or re.match(r"\s*=\s*(async\s*)?function", text[m.end() - 1:]):
                continue
            matches.append((m, wrappers[m.group("fn")]))
    for m, forced in matches:
        fn = m.group("fn")
        recv = re.sub(r"\s+", "", m.group("recv") or "")
        last = recv.split(".")[-1] if recv else ""
        if m.start() > 0 and text[m.start() - 1] in "@#":
            continue  # @GetMapping etc. are routes
        if lang == "csharp" and fn.lower() in ("get", "post", "put", "delete", "patch", "head"):
            continue
        args, end = _call_args(text, m.end())
        if not args:
            continue
        line = strs.line_of(m.start())
        if (path, line, m.start()) in seen:
            continue
        low = fn.lower()
        method, url_arg = METHOD_OF.get(low), args[0]
        generic = low in ("get", "post", "put", "delete", "patch", "head", "request", "uri", "url", "fetch")
        if forced:
            if len(args) <= forced[1]:
                continue
            method, url_arg, generic, low = forced[0], args[forced[1]], False, "wrapper"
        elif low in ("newrequest", "newrequestwithcontext"):
            i = 1 if low == "newrequestwithcontext" else 0
            if len(args) <= i + 1:
                continue
            ms = _methods_in(args[i])
            method, url_arg = (ms[0] if ms else None), args[i + 1]
        elif low == "exchange":
            ms = _methods_in(" ".join(args[1:2]))
            method = ms[0] if ms else None
        elif low in ("uri", "url"):
            before = text[max(0, m.start() - 200):m.start()]
            mm = list(re.finditer(r"\.\s*(get|post|put|delete|patch|method)\s*\(\s*(HttpMethod\.\w+)?\s*\)", before, re.I))
            if not mm:
                continue
            verb = (mm[-1].group(2) or mm[-1].group(1)).split(".")[-1].upper()
            method = verb if verb in VERBS else None
        elif low == "request" and url_arg and re.fullmatch(r"[A-Za-z_$][\w$]*", url_arg):
            # request(options) with options = { uri|url: ..., method: ... }
            om = list(re.finditer(r"\b" + re.escape(url_arg) + r"\s*=\s*\{", text[:m.start()]))
            if om:
                ob_end = _balanced(text, om[-1].end() - 1, "{", "}")
                body = text[om[-1].end():ob_end - 1] if ob_end > 0 else ""
                um = re.search(r"\b(?:uri|url)\s*:\s*", body)
                vm = re.search(r"\bmethod\s*:\s*['\"](\w+)['\"]", body)
                if um:
                    url_arg = Strings._expr_at(strs, om[-1].end() + um.end())
                method = vm.group(1).upper() if vm else ("GET" if low == "request" and not vm else method)
        elif low == "request" and not recv and method is None and lang in ("javascript", "typescript"):
            method = "GET"  # request(url, callback): the request library's default
        elif url_arg.startswith("{") and lang in ("javascript", "typescript", "tsx"):
            um = re.search(r"\b(?:uri|url)\s*:\s*([^,}]+)", url_arg)
            vm = re.search(r"\bmethod\s*:\s*['\"](\w+)['\"]", url_arg)
            if not um:
                continue
            url_arg, method = um.group(1), (vm.group(1).upper() if vm else None)
        if low == "fetch" and len(args) > 1:
            vm = re.search(r"\bmethod\s*:\s*['\"](\w+)['\"]", args[1])
            method = vm.group(1).upper() if vm else "GET"
        elif low == "fetch":
            method = "GET"
        if url_arg is None:
            continue
        alts = strs.alternatives(url_arg, line) if re.fullmatch(r"[A-Za-z_$][\w$]*", url_arg) else None
        for url in (alts or [strs.eval(url_arg, line)]):
            if url == U:
                fnrec = _fn_for(funcs, line, after=0)
                if found_wrappers is not None and fnrec and re.fullmatch(r"[A-Za-z_$][\w$]*", url_arg or "") and \
                        fnrec["name"] not in C.GENERIC and len(fnrec["name"]) > 3 and not forced:
                    prm = _params_of(text, strs, lang, fnrec)
                    if url_arg in prm and (generic is False or last in CLIENT_RECV):
                        found_wrappers.setdefault(fnrec["name"], set()).add((method, prm.index(url_arg)))
                continue
            host, upath = None, url
            hm = re.match(r"(?:https?|https\+http|lb|grpc)://([^/]*)(.*)", url, re.I)
            if hm:
                host, upath = hm.group(1), hm.group(2)
                if not upath:
                    upath = None if host.endswith(U) or U + U in url else "/"
                elif not upath.startswith("/"):
                    upath = None
            elif typed_hosts and cls_at:
                owner = max([c for c in cls_at if c[0] < m.start()], default=None)
                if owner and typed_hosts.get(owner[1]) and not url.startswith(U):
                    host = typed_hosts[owner[1]]
                    upath = url if url.startswith("/") else "/" + url
            if host is None and not upath.startswith("/"):
                continue  # not a URL ("key", a file name, ...)
            if generic and host is None and last not in CLIENT_RECV and not re.search(r"(?i)http|client|api|rest", last or ""):
                continue  # x.get("/a") on an unknown object could be a map or a router
            if generic and host is None and last in SERVER_RECV and len(args) >= 2 and \
                    re.search(r"function|=>|\breq\b|\bres\b", " ".join(args[1:])):
                continue  # app.get('/x', handler): a route, not a call
            if host is not None and U in host.split(":")[0] and not norm_host(host):
                host = None  # base URL known only at run time
            fnrec = _fn_for(funcs, line, after=0)
            seen.add((path, line, m.start()))
            if host is None and upath is None:
                continue
            out.append({"kind": "http", "method": method, "host": host, "path": norm_path(upath) if upath else None,
                        "raw": url.replace(U, "{}"), "file": path, "line": line, "fn": fnrec["qual"] if fnrec else None})
    # Feign: an interface annotated @FeignClient(name = "svc") whose methods are calls to that service
    fm = re.search(r"@FeignClient\s*\(([^)]*)\)", text)
    if fm:
        nm = re.search(r"(?:name|value)\s*=\s*\"([^\"]+)\"|^\s*\"([^\"]+)\"", fm.group(1))
        pre = re.search(r"path\s*=\s*\"([^\"]*)\"", fm.group(1))
        host = (nm.group(1) or nm.group(2)) if nm else None
        for m in SPRING_MAP.finditer(text):
            if not m.group(2) or _in_comment(text, m.start()):
                continue
            args, _ = _call_args(text, m.end())
            line = strs.line_of(m.start())
            route = _first_str(args, strs, line)
            method = m.group(1).upper() if m.group(1) != "Request" else ((_methods_in(" ".join(args)) or [None])[0])
            fnrec = _fn_for(funcs, line)
            if route is not None:
                out.append({"kind": "http", "method": method, "host": host,
                            "path": norm_path(_join(pre.group(1) if pre else "", route)), "raw": route, "file": path,
                            "line": line, "fn": fnrec["qual"] if fnrec else None})
    return out


def _typed_hosts(root, files, owner):
    """C#: AddHttpClient<CatalogService>(o => o.BaseAddress = new("http://catalog-api")).
    Returns {service: {class: host or None}}: a registration in the class's own service wins; otherwise a single
    literal host registered elsewhere (a web app registering a client class from a shared library)."""
    regs = []
    for p in files:
        if not p.endswith(".cs"):
            continue
        txt = C.read_text(os.path.join(root, p)) or ""
        for m in re.finditer(r"AddHttpClient<(?:\w+\s*,\s*)?(\w+)>\s*\(([^;]*?)\)\s*[;.]", txt):
            hm = re.search(r"\"(?:https?|https\+http)://([^\"/]+)", m.group(2))
            regs.append((owner(p)["name"], m.group(1), hm.group(1) if hm else None))
    out = {"*": {}}
    for svc, cls, host in regs:
        out.setdefault(svc, {})[cls] = host
    for cls in {c for _, c, _ in regs}:
        hosts = {h for _, c, h in regs if c == cls and h}
        if len(hosts) == 1:
            out["*"][cls] = hosts.pop()
    return out


# gRPC: services come from .proto files; servers and clients are found by the generated names they use
PROTO_SVC = re.compile(r"\bservice\s+(\w+)\s*\{(.*?)\n\}", re.S)


def protos(root):
    out = {}
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x not in C.SKIP_DIRS and not x.startswith(".")]
        for f in fs:
            if f.endswith(".proto"):
                txt = C.read_text(os.path.join(d, f)) or ""
                pkg = re.search(r"^\s*package\s+([\w.]+)\s*;", txt, re.M)
                for m in PROTO_SVC.finditer(txt):
                    key = (pkg.group(1) + "." if pkg else "") + m.group(1)
                    out[key] = sorted(set(re.findall(r"\brpc\s+(\w+)\s*\(", m.group(2))))
    return out


def _grpc_server_re(s):
    return re.compile(r"Register" + s + r"Server\b|add_" + s + r"Servicer_to_server|\b" + s + r"ImplBase\b|\b" + s
                      + r"Servicer\b|\b" + s + r"\.service\b|\b" + s + r"\.\s*" + s + r"Base\b|:\s*" + s + r"Base\b|"
                      r"\bimpl\s+" + s + r"\s+for\b|\b" + s + r"Server::new|MapGrpcService<")


def _grpc_client_re(s):
    return re.compile(r"New" + s + r"Client\s*\(|\b" + s + r"Stub\s*\(|\b" + s + r"\.\s*" + s + r"Client\b|\b" + s
                      + r"Grpc\s*\.\s*new\w*Stub\s*\(|new\s+[\w.]*\b" + s + r"\s*\(|\b" + s + r"Client\s*<|\b"
                      + s + r"Client::(?:new|connect)|AddGrpcClient<\s*[\w.]*" + s + r"\.")


def _snake(n):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", n).lower()


def _grpc(path, lang, text, strs, funcs, proto_map, cs_grpc_impl):
    prov, cons = [], []
    for key, rpcs in proto_map.items():
        s = key.split(".")[-1]
        if s not in text:
            continue
        srv = _grpc_server_re(s).search(text)
        if srv and not (srv.group(0).startswith("MapGrpcService<") and s + "Service" not in text and s not in cs_grpc_impl):
            rec = {"kind": "grpc", "key": key, "rpc": None, "file": path, "line": strs.line_of(srv.start()),
                   "fn": None, "service_type": s}
            om = re.match(r"\s*,\s*\{([^{}]*)\}", text[srv.end():srv.end() + 600])
            if om:  # Node: server.addService(X.service, {charge: chargeHandler, ...})
                rec["handlers"] = {k.lower(): v.split(".")[-1] if "." not in v.split("(")[0][-6:] else v
                                   for k, v in re.findall(r"(\w+)\s*:\s*([\w.]+)", om.group(1))}
                rec["handlers"] = {k: re.sub(r"\.bind$", "", v).split(".")[-1] if not v.endswith(".bind") else
                                   v[:-5].split(".")[-1] for k, v in re.findall(r"(\w+)\s*:\s*([\w.]+)", om.group(1))}
                rec["handlers"] = {k.lower(): v for k, v in rec["handlers"].items()}
            elif re.search(r"\{\s*(\w+)(\s*,\s*\w+)*\s*\}", text[srv.end():srv.end() + 200]):
                mm = re.match(r"\s*,\s*\{([\w\s,]*)\}", text[srv.end():srv.end() + 200])
                if mm:
                    rec["handlers"] = {n.strip().lower(): n.strip() for n in mm.group(1).split(",") if n.strip()}
            prov.append(rec)
        cl = _grpc_client_re(s).search(text)
        if cl:
            # the name generated code gives each rpc in this language
            form = {"go": lambda r: {r}, "python": lambda r: {r}, "csharp": lambda r: {r, r + "Async"},
                    "java": lambda r: {r[0].lower() + r[1:]}, "kotlin": lambda r: {r[0].lower() + r[1:]},
                    "rust": lambda r: {_snake(r)}}.get(lang, lambda r: {r, r[0].lower() + r[1:]})
            names = {r: form(r) for r in rpcs}
            found = False
            for r, alts in names.items():
                for mm in re.finditer(r"\.\s*(" + "|".join(re.escape(a) for a in alts) + r")\s*\(", text):
                    if re.match(r"\s*\)", text[mm.end():mm.end() + 5]):
                        continue  # resp.GetAds(): a getter on a message, not a call (every rpc takes a request)
                    line = strs.line_of(mm.start())
                    fnrec = _fn_for(funcs, line, after=0)
                    cons.append({"kind": "grpc", "key": key, "rpc": r, "file": path, "line": line,
                                 "fn": fnrec["qual"] if fnrec else None})
                    found = True
            if not found:
                line = strs.line_of(cl.start())
                fnrec = _fn_for(funcs, line, after=0)
                cons.append({"kind": "grpc", "key": key, "rpc": None, "file": path, "line": line,
                             "fn": fnrec["qual"] if fnrec else None})
    return prov, cons


# messages: queue / topic names and event classes
MSG_PUB = [
    (re.compile(r"\b(?:convertAndSend|send|publish|produce|Publish|Send|sendMessage|emit)\s*\("), "topic"),
    (re.compile(r"\bnew\s+(\w+(?:IntegrationEvent|Event|Message|Command))\s*\("), "event"),
]
MSG_SUB = [
    (re.compile(r"@(?:KafkaListener|RabbitListener|JmsListener|SqsListener|StreamListener)\s*\(([^)]*)\)"), "topic"),
    (re.compile(r"\b(?:subscribe|consume|Subscribe|basic_consume|basicConsume|setQueueNames|"
                r"addQueueNames)\s*\("), "topic"),
    (re.compile(r"(?:IIntegrationEventHandler|IConsumer|IHandleMessages|AddSubscription)\s*<\s*([\w.]+)"), "event"),
]


def _messages(path, lang, text, strs, funcs):
    prov, cons = [], []
    for rx, kind in MSG_SUB:
        for m in rx.finditer(text):
            line = strs.line_of(m.start())
            if kind == "event":
                names = [m.group(1).split(".")[-1]]
            elif m.groups():
                names = [strs.eval(v, line) for v in re.findall(r"(?:topics|queues|destination|value)?\s*=?\s*"
                                                                 r"(\"[^\"]+\"|'[^']+'|[\w.]+)", m.group(1))][:1]
            else:
                args, _ = _call_args(text, m.end())
                names = [strs.eval(args[0], line)] if args else []
            for n in names:
                if n and U not in n and re.fullmatch(r"[\w.\-/:]+", n) and len(n) > 2:
                    fnrec = _fn_for(funcs, line)
                    how = "handler" if re.match(r"@|IIntegrationEventHandler|IConsumer|IHandleMessages", m.group(0)) else "subscribe"
                    if how == "handler" and not fnrec:  # class Handler : IIntegrationEventHandler<E>: its Handle method
                        fnrec = next((f for f in funcs if f["start"] > line and f["name"].lower() in
                                      ("handle", "consume", "handleasync", "consumeasync")), None)
                    prov.append({"kind": kind, "key": n, "file": path, "line": line, "fn": fnrec["qual"] if fnrec else None,
                                 "how": how})
    for rx, kind in MSG_PUB:
        for m in rx.finditer(text):
            line = strs.line_of(m.start())
            if kind == "event":
                n = m.group(1)
            else:
                args, _ = _call_args(text, m.end())
                if not args:
                    continue
                n = strs.eval(args[0], line)
                if not re.fullmatch(r"[\w.\-/:]+", n or "") or U in n:
                    continue
            fnrec = _fn_for(funcs, line, after=0)
            cons.append({"kind": kind, "key": n, "file": path, "line": line, "fn": fnrec["qual"] if fnrec else None})
    return prov, cons


def extract(root, g=None, all_files=None, sources=None):
    """The contract manifest of one repository. g may hold only some files (all_files then lists every file, so
    services are found the same way as for the whole repository)."""
    root = os.path.abspath(root)
    g = g or C.build(root)
    files = [p for p in g.files if not g.files[p]["test"] and not GENERATED.search("/" + p)]
    svcs, owner = services(root, list(all_files or g.files))
    proto_map = protos(root)
    typed_all = _typed_hosts(root, files, owner)
    texts = {}
    repo_props = {}
    for p in files:
        t = sources[p] if sources is not None and p in sources else C.read_text(os.path.join(root, p))
        if t is None:
            continue
        texts[p] = t
        if g.files[p]["lang"] in ("javascript", "typescript", "tsx"):
            for m in Strings.PROP.finditer(t):
                repo_props.setdefault(m.group(1), [])
    for p, t in texts.items():  # CONSTANT = "literal" anywhere in the repository (Java, C#, Go, Python)
        for name, lit in re.findall(r"\b([A-Z][A-Z0-9_]{2,})\s*(?::\s*\w+\s*)?=\s*(\"[^\"\n]*\"|'[^'\n]*')\s*[;\n]", t):
            vals = repo_props.setdefault(name, [])
            if lit[1:-1] not in vals:
                vals.append(lit[1:-1])
    # repository-wide properties (endpoints.cartsUrl): evaluated once per file that defines them
    for p, t in texts.items():
        if any(m.group(1) in repo_props for m in Strings.PROP.finditer(t)):
            s = Strings(t, g.files[p]["funcs"])
            for name, exprs in s.props.items():
                if name in repo_props:
                    for e in exprs:
                        v = s.eval(e, 0)
                        if v != U and v not in repo_props[name]:
                            repo_props[name].append(v)
    cs_impl = set()
    handlers = {}  # service -> function name -> (path, function), only names defined once in the service
    for p in texts:
        for f in g.files[p]["funcs"]:
            d = handlers.setdefault(owner(p)["name"], {})
            d[f["name"]] = None if f["name"] in d else (p, f)
    handlers = {s: {n: v for n, v in d.items() if v} for s, d in handlers.items()}
    provides, consumes = [], []
    found_w = {}
    for p, t in texts.items():
        info = g.files[p]
        lang, funcs = info["lang"], info.get("spans") or info["funcs"]
        svc = owner(p)["name"]
        strs = Strings(t, funcs, repo_props)
        strs.classes = info["classes"]
        recs_p = _routes(p, lang, t, strs, funcs, handlers.get(svc, {}))
        typed = dict(typed_all["*"], **typed_all.get(svc, {}))
        recs_c = _clients(p, lang, t, strs, funcs, typed, found_wrappers=found_w)
        gp, gc = _grpc(p, lang, t, strs, funcs, proto_map, cs_impl)
        mp, mc = _messages(p, lang, t, strs, funcs)
        for r in recs_p + gp + mp:
            r["service"] = svc
            provides.append(r)
        for r in recs_c + gc + mc:
            r["service"] = svc
            if not r.get("fn"):  # inside an inline route handler: app.get('/cart', function (req, res) {...})
                inr = [x for x in recs_p if x.get("span") and x["span"][0] <= r["line"] <= x["span"][1]]
                if inr:
                    x = max(inr, key=lambda x: x["span"][0])
                    r["route"] = "%s %s" % (x["method"] or "*", x["path"])
            consumes.append(r)
    # helpers that take a URL and make the call: their callers are the real consumers
    wrappers = {n: next(iter(v)) for n, v in found_w.items() if len(v) == 1}
    if wrappers:
        for p, t in texts.items():
            if not any(w in t for w in wrappers):
                continue
            info = g.files[p]
            spans = info.get("spans") or info["funcs"]
            strs = Strings(t, spans, repo_props)
            typed = dict(typed_all["*"], **typed_all.get(owner(p)["name"], {}))
            for r in _clients(p, info["lang"], t, strs, spans, typed, wrappers=wrappers):
                if r.get("via"):
                    pass
                r["service"] = owner(p)["name"]
                key = (r["file"], r["line"])
                if not any((c["file"], c["line"]) == key for c in consumes if c["kind"] == "http"):
                    consumes.append(r)
    # gRPC servers: give each rpc the function implementing it in the same service
    by_svc_fns = {}
    for p in files:
        for f in g.files[p]["funcs"]:
            by_svc_fns.setdefault(owner(p)["name"], []).append((p, f))
    extra = []
    for r in [r for r in provides if r["kind"] == "grpc" and r["rpc"] is None]:
        for rpc in proto_map.get(r["key"], []):
            alts = {rpc.lower(), _snake(rpc), (rpc + "Async").lower()}
            h = (r.get("handlers") or {}).get(rpc.lower())
            if h:
                alts = {h.lower()}
            hits = [(p, f) for p, f in by_svc_fns.get(r["service"], []) if f["name"].lower() in alts]
            if len(hits) >= 1:
                p, f = min(hits, key=lambda h: (h[0] != r["file"], h[0]))
                extra.append({"kind": "grpc", "key": r["key"], "rpc": rpc, "file": p, "line": f["start"], "fn": f["qual"],
                              "service": r["service"]})
            else:
                extra.append({"kind": "grpc", "key": r["key"], "rpc": rpc, "file": r["file"], "line": r["line"],
                              "fn": None, "service": r["service"]})
    provides += extra
    rpc_level = {(c["service"], c["key"]) for c in consumes if c["kind"] == "grpc" and c.get("rpc")}
    consumes = [c for c in consumes if not (c["kind"] == "grpc" and not c.get("rpc") and (c["service"], c["key"]) in rpc_level)]
    return {"version": MANIFEST_VERSION, "repo": os.path.basename(root), "root": root,
            "services": [{"name": s["name"], "dir": s["dir"], "aliases": sorted(s["aliases"])} for s in svcs],
            "protos": {k: v for k, v in proto_map.items()},
            "provides": provides, "consumes": consumes}


# ---- joining manifests --------------------------------------------------------------------------

def _seg_match(client, route):
    """How well a called path fits a route, or None if it can't reach it. A literal agreeing with a literal counts
    most; a run-time value fits a route parameter better than a fixed word; a prefix route (/a/**) fits last."""
    a = [x for x in client.strip("/").split("/") if x]
    b = [x for x in route.strip("/").split("/") if x]
    prefix = bool(b) and b[-1] == "{**}"
    if prefix:
        b = b[:-1]
        if len(a) < len(b):
            return None
        a_cmp = a[:len(b)]
    else:
        if len(a) != len(b):
            return None
        a_cmp = a
    score, weak = 0, 0
    for x, y in zip(a_cmp, b):
        if x == "{}" and y == "{}":
            score += 1
        elif x == "{}":
            weak += 1  # a run-time value would have to equal a fixed word of the route
        elif y == "{}":
            continue
        elif x.lower() != y.lower():
            return None
        else:
            score += 2
    return score - (100 if prefix else 0), weak


def join(manifests):
    """Link every consumer to the provider it reaches. Returns services, links and what stayed unlinked."""
    svc_list = []
    for mf in manifests:
        for s in mf["services"]:
            svc_list.append({"repo": mf["repo"], "name": s["name"], "aliases": set(s["aliases"]) | {s["name"].lower()}})
    alias_to = {}
    for s in svc_list:
        for a in s["aliases"]:
            alias_to.setdefault(a, set()).add((s["repo"], s["name"]))
    bare_to = {}
    for s in svc_list:
        for a in s["aliases"]:
            bare_to.setdefault(_bare(a), set()).add((s["repo"], s["name"]))

    def resolve_host(h):
        n = norm_host(h)
        if not n or n in ("localhost", "127", "0", "host", "[") or re.fullmatch(r"\d+", n):
            return None, "unknown"
        hit = alias_to.get(n) or bare_to.get(_bare(n))
        if hit and len(hit) == 1:
            return next(iter(hit)), "ok"
        if hit:
            return None, "ambiguous"
        return None, "external"

    routes = {}
    events, topics, grpc = {}, {}, {}
    for mf in manifests:
        for r in mf["provides"]:
            sid = (mf["repo"], r["service"])
            rec = dict(r, repo=mf["repo"])
            if r["kind"] == "http":
                routes.setdefault(sid, []).append(rec)
            elif r["kind"] == "grpc" and r.get("rpc"):
                grpc.setdefault((r["key"].split(".")[-1], r["rpc"]), []).append(rec)
            elif r["kind"] == "grpc":
                grpc.setdefault((r["key"].split(".")[-1], None), []).append(rec)
            elif r["kind"] == "event":
                events.setdefault(r["key"], []).append(rec)
            elif r["kind"] == "topic":
                topics.setdefault(r["key"], []).append(rec)
    links, unlinked = [], []

    def best_routes(cands, c):
        """(routes the call reaches, why not). Only routes the path fits without a run-time value having to
        equal a fixed word count; when the path fits but the method doesn't, that is reported."""
        fit, other_method = [], []
        for r in cands:
            m = _seg_match(c["path"], r["path"])
            if m is None or m[1]:
                continue
            if c.get("method") and r.get("method") and c["method"] != r["method"]:
                other_method.append(r)
            else:
                fit.append((m[0], r))
        if fit:
            top = max(sc for sc, _ in fit)
            return [r for sc, r in fit if sc == top], None
        if other_method:
            return [], "method mismatch: sends %s, %s accepts %s" % (
                c["method"], other_method[0]["path"], ", ".join(sorted({r["method"] for r in other_method})))
        return [], None

    for mf in manifests:
        for c in mf["consumes"]:
            src = (mf["repo"], c["service"])
            cc = dict(c, repo=mf["repo"])
            if c["kind"] == "http":
                if c.get("host"):
                    sid, why = resolve_host(c["host"])
                    if sid is None:
                        if why != "external":
                            unlinked.append({"consumer": cc, "reason": "host " + why})
                        continue
                    if sid == src:
                        continue
                    if c["path"] is None:  # the service is known, the route is not
                        links.append({"kind": "http", "from": cc, "to": [], "src": src, "dst": sid, "key": "(path known only at run time)",
                                      "level": "service"})
                        continue
                    hits, why = best_routes(routes.get(sid, []), c)
                    if not hits:
                        unlinked.append({"consumer": cc, "reason": why or ("no matching route in " + sid[1]), "service": sid,
                                         "mismatch": bool(why)})
                        continue
                    paths = {h["path"] for h in hits}
                    if len(paths) > 1:
                        unlinked.append({"consumer": cc, "reason": "matches several routes", "service": sid})
                        continue
                    links.append({"kind": "http", "from": cc, "to": hits, "key": (hits[0]["method"] or "*") + " " + hits[0]["path"],
                                  "src": src, "dst": sid})
                else:
                    if c["path"] is None or c["path"].startswith("/{}") or \
                            sum(1 for s in c["path"].split("/") if s and s != "{}") < 2:
                        continue  # too little of the path is known to say which service it reaches
                    found = {}
                    for sid, rs in routes.items():
                        if sid == src:
                            continue
                        hs, _ = best_routes(rs, c)
                        if hs:
                            found[sid] = hs
                    if len(found) == 1:
                        sid, hits = next(iter(found.items()))
                        if len({h["path"] for h in hits}) == 1:
                            links.append({"kind": "http", "from": cc, "to": hits, "src": src, "dst": sid,
                                          "key": (hits[0]["method"] or "*") + " " + hits[0]["path"], "by_path_only": True})
                            continue
                    if found:
                        unlinked.append({"consumer": cc, "reason": "path served by %d services" % len(found)})
            elif c["kind"] == "grpc":
                s = c["key"].split(".")[-1]
                hits = [h for h in grpc.get((s, c.get("rpc")), []) if (h["repo"], h["service"]) != src]
                if not hits and c.get("rpc"):
                    hits = [h for h in grpc.get((s, None), []) if (h["repo"], h["service"]) != src]
                owners = {(h["repo"], h["service"]) for h in hits}
                if not owners and any((h["repo"], h["service"]) == src for h in grpc.get((s, c.get("rpc")), []) + grpc.get((s, None), [])):
                    continue  # a service calling itself (a test client shipped next to the server)
                if len(owners) == 1:
                    links.append({"kind": "grpc", "from": cc, "to": hits[:1], "src": src, "dst": owners.pop(),
                                  "key": s + "/" + (c.get("rpc") or "*")})
                else:
                    unlinked.append({"consumer": cc, "reason": "no server for " + s if not owners else
                                     "%d servers for %s" % (len(owners), s)})
            elif c["kind"] in ("event", "topic"):
                table = events if c["kind"] == "event" else topics
                per = {}
                for h in table.get(c["key"], []):
                    d = (h["repo"], h["service"])
                    if d != src and (d not in per or (per[d].get("how") != "handler" and h.get("how") == "handler")):
                        per[d] = h
                for d, h in per.items():
                    links.append({"kind": c["kind"], "from": cc, "to": [h], "src": src, "dst": d, "key": c["key"]})
    return {"services": [{"repo": s["repo"], "name": s["name"], "aliases": sorted(s["aliases"])} for s in svc_list],
            "links": links, "unlinked": unlinked}


def _published(path):
    """A contracts.json from a file, or None (said) when it isn't one. It says what another service offers and calls,
    never where that code is: a `root` in it would have Witness show lines of any folder it names."""
    try:
        with open(path) as fh:
            mf = json.load(fh)
        mf.pop("root", None)
        join([mf])
        ok = isinstance(mf["repo"], str) and all(isinstance(c.get("file"), str) and isinstance(c.get("line"), int)
                                                 for c in mf["provides"] + mf["consumes"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        ok = False
    if not ok:
        print("witness: %s was not read: it is not a contracts.json" % path, file=sys.stderr)
    return mf if ok else None


def peers(root, base=None):
    """Other repositories this one talks to, from .witness/workspace.json: {"repos": ["../orders", "x.json"]}.
    Each is a folder (its manifest is cached here per commit) or a contracts.json someone published."""
    cfg = os.path.join(root, ".witness", "workspace.json")
    if base and C.names(root, "diff", "--name-only", base, "--", ".witness/workspace.json"):
        # the change under review would choose which folders on this machine are read
        print("witness: .witness/workspace.json is changed here, so the other repositories it lists were not read", file=sys.stderr)
        return []
    try:
        with open(cfg) as fh:
            entries = json.load(fh).get("repos", [])
    except (OSError, ValueError):
        return []
    out = []
    for e in entries:
        p = e if os.path.isabs(e) else os.path.normpath(os.path.join(root, e))
        if os.path.abspath(p) == os.path.abspath(root):
            continue
        if os.path.isfile(p):
            mf = _published(p)
            if mf:
                out.append(mf)
            continue
        if not os.path.isdir(p):
            continue
        state = _state(p)
        cache = os.path.join(root, ".witness", "cache", "peers", "%s-%s.json" % (os.path.basename(p), state[:12]))
        if state and os.path.isfile(cache):
            with open(cache) as fh:
                out.append(json.load(fh))
            continue
        mf = extract(p)
        if state:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            with open(cache, "w") as fh:
                json.dump(mf, fh)
        out.append(mf)
    return out


def _state(repo):
    """A fingerprint of a repository's tracked files as they are now, or "" if it isn't one. From names, sizes and
    times: asking git which files changed (status, diff-files) runs the clean filters that repository configures."""
    import hashlib
    h, files = hashlib.sha256(), [p for p in C.names(repo, "ls-files", may_fail=True) if not p.startswith(".witness/")]
    for p in files:
        try:
            st = os.lstat(os.path.join(repo, p))
            h.update(("%s\0%d\0%d\n" % (p, st.st_size, st.st_mtime_ns)).encode("utf-8", "surrogateescape"))
        except OSError:
            h.update(("%s\0gone\n" % p).encode("utf-8", "surrogateescape"))
    return h.hexdigest() if files else ""


def _fresh(repo, cached):
    try:
        with open(cached) as fh:
            return json.load(fh).get("state") == (_state(repo) or None)
    except (OSError, ValueError):
        return False


def summary(j):
    by_pair = {}
    for l in j["links"]:
        k = (l["src"], l["dst"])
        by_pair.setdefault(k, []).append(l)
    lines = ["%d services, %d links between them (%d service pairs), %d calls left unlinked"
             % (len(j["services"]), len(j["links"]), len(by_pair), len(j["unlinked"]))]
    for (a, b), ls in sorted(by_pair.items(), key=lambda kv: -len(kv[1])):
        kinds = sorted({l["kind"] for l in ls})
        lines.append("  %s -> %s   %d (%s)" % (a[1], b[1], len(ls), ", ".join(kinds)))
    reasons = {}
    for u in j["unlinked"]:
        reasons[u["reason"].split(" in ")[0]] = reasons.get(u["reason"].split(" in ")[0], 0) + 1
    if reasons:
        lines.append("unlinked: " + ", ".join("%s %d" % kv for kv in sorted(reasons.items(), key=lambda kv: -kv[1])))
        for u in j["unlinked"][:10]:  # each one is a call whose contract nobody checks: where it is, and why
            c = u["consumer"]
            lines.append("  %s:%s  %s" % (c.get("file"), c.get("line"), u["reason"]))
    return "\n".join(lines)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="witness_review contracts", description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out", help="write the manifest here (default: REPO/.witness/contracts.json)")
    ap.add_argument("--print", action="store_true", help="print the manifest instead of a summary")
    a = ap.parse_args(argv)
    root = C.repo_root(a.repo) if hasattr(C, "repo_root") else a.repo
    mf = extract(root)
    mf["head"], mf["state"] = C.git(root, "rev-parse", "HEAD", may_fail=True).strip(), _state(root)
    mf.pop("root", None)  # a published manifest carries no local paths
    out = a.out or os.path.join(root, ".witness", "contracts.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as fh:
        json.dump(mf, fh, indent=1)
    if a.print:
        print(json.dumps(mf, indent=1))
        return 0
    kinds = {}
    for r in mf["provides"]:
        kinds["provides " + r["kind"]] = kinds.get("provides " + r["kind"], 0) + 1
    for r in mf["consumes"]:
        kinds["consumes " + r["kind"]] = kinds.get("consumes " + r["kind"], 0) + 1
    print("%s: %d services; %s" % (mf["repo"], len(mf["services"]), ", ".join("%s %d" % kv for kv in sorted(kinds.items()))))
    print("wrote " + os.path.relpath(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
