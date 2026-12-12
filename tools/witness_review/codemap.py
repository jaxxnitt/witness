"""Code map: the whole codebase as a mind map you can open folder by folder, with what calls what,
and a review mode that shows where a change landed and what it can break.

  witness-review codemap                   live page at http://localhost:8771 (rebuilds when a file changes)
  witness-review codemap --base main       review mode: the working copy vs main
  witness-review codemap --html FILE       write one self-contained page instead
  witness-review codemap --json            print the map data

Everything is read from the syntax tree (tree-sitter, any language Witness parses). Calls are matched to
definitions by name, preferring the same class, the same file, then files the caller imports or that sit
in the same package, then a name defined only once in the repository. A call that could mean several
definitions is left out rather than guessed.
"""
import argparse
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import time

from . import blocks as B, langs as L

SKIP_DIRS = {".git", "node_modules", "build", "target", "dist", ".venv", "venv", "__pycache__", ".gradle", ".idea",
             ".intellijPlatform", ".next", "out", "coverage", ".tox", ".mypy_cache", ".pytest_cache", "vendor",
             ".witness", "site-packages"}
MAX_BYTES = 1_000_000
# names too generic to match across files unless the caller imports the file that defines them
GENERIC = {"get", "set", "run", "main", "init", "__init__", "add", "update", "load", "save", "start", "stop", "close",
           "open", "read", "write", "call", "apply", "build", "create", "delete", "remove", "parse", "render", "test",
           "setup", "setUp", "tearDown", "toString", "equals", "hashCode", "compareTo", "length", "size", "push",
           "pop", "map", "filter", "reduce", "join", "split", "format", "append", "extend", "keys", "values",
           "items", "copy", "clear", "send", "handle", "process", "execute", "next", "then", "catch", "log", "error",
           "warn", "info", "debug", "print", "constructor", "of", "from", "valueOf", "name", "value", "text", "data"}


BUILTINS = set(dir(__builtins__) if isinstance(__builtins__, dict) is False else __builtins__) | {
    "list", "dict", "set", "str", "int", "float", "len", "open", "print", "range", "type", "super", "isinstance",
    "require", "console", "parseInt", "String", "Number", "Array", "Object", "Promise", "setTimeout", "fetch",
    "println", "printf", "make", "new", "panic", "append", "assert", "assertEquals", "assertTrue", "expect"}


def git(root, *args):
    r = subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def read_text(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if b"\0" in data[:8000]:
        return None
    return data.decode("utf-8", "replace")


def source_files(root):
    listed = git(root, "ls-files", "--cached", "--others", "--exclude-standard").splitlines()
    if not listed:
        listed = []
        for d, ds, fs in os.walk(root):
            ds[:] = [x for x in ds if x not in SKIP_DIRS and not x.startswith(".")]
            listed += [os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/") for f in fs]
    out = []
    for p in sorted(set(listed)):
        if any(seg in SKIP_DIRS for seg in p.split("/")[:-1]):
            continue
        if L.language_of(p) and os.path.isfile(os.path.join(root, p)):
            out.append(p)
    return out


# ---- one file ---------------------------------------------------------------------------------

def _classes(p, node, scope, out, depth=0):
    """(qualified class name, start line, end line) for every class-like definition."""
    if depth > 40:
        return
    for c in node.named_children:
        if c.type in L.CLASSES:
            nm = p.name_of(c) or c.type
            q = ".".join(scope + [nm])
            out.append((q, nm, c.start_point[0] + 1, c.end_point[0] + 1))
            _classes(p, c, scope + [nm], out, depth + 1)
        elif c.type in L.FUNCTIONS:
            nm = p.name_of(c)
            _classes(p, c, scope + ([nm] if nm else []), out, depth + 1)
        else:
            _classes(p, c, scope, out, depth + 1)


def _calls(p, n, out, top=True, depth=0):
    """Every call made in n, not counting calls inside nested function definitions."""
    if depth > 200:
        return
    if not top and (n.type in L.FUNCTIONS or n.type in L.CLASSES):
        return
    if n.type in L.CALLS or n.type == "explicit_constructor_invocation":
        c = p.callee(n)
        if c:
            raw = p.b[n.start_byte:min(n.end_byte, n.start_byte + 8)].decode("utf-8", "replace")
            if re.match(r"(self|this|\$this)\s*(\.|->)", raw) and "." not in c.rstrip("()"):
                c = "self." + c  # callee() drops the self./this. prefix; keep it, it says where to look
            out.append((c, n.start_point[0] + 1))
    for ch in n.named_children:
        _calls(p, ch, out, False, depth + 1)


def _callee_name(c):
    """'self.store.load_lock()' -> ('load_lock', 'store'); 'new Foo' -> ('Foo', None)."""
    c = c.replace("(…)", "").rstrip("()").rstrip("!").strip()
    new = c.startswith("new ")
    if new:
        c = c[4:]
    parts = [x for x in re.split(r"\.|->|::", c) if x]
    if not parts:
        return None, None, new
    return parts[-1], (parts[-2] if len(parts) > 1 else None), new


IMPORT_TOKEN = re.compile(r"[A-Za-z_][\w-]*")


def _import_tokens(text):
    """Names an import line may refer to as files: modules, path pieces, imported names."""
    toks = set()
    for s in re.findall(r"""['"]([^'"]+)['"]""", text):  # require('./a/b'), import x from '../c'
        for seg in s.split("/"):
            seg = re.sub(r"\.(m?[jt]sx?|py|java|kt|go|rs)$", "", seg)
            if seg and seg not in (".", ".."):
                toks.add(seg)
    for t in IMPORT_TOKEN.findall(re.sub(r"""['"][^'"]*['"]""", " ", text)):
        if t not in ("import", "from", "as", "static", "require", "use", "using", "package", "include", "export",
                     "default", "type", "const", "let", "var"):
            toks.add(t)
    return toks


def scan_file(path, source):
    lang = L.language_of(path)
    info = {"path": path, "lang": lang, "loc": sum(1 for ln in source.splitlines() if ln.strip()),
            "lines": source.count("\n") + 1, "test": L.is_test_path(path), "funcs": [], "classes": [], "imports": []}
    parser = L.parser_for(lang) if lang else None
    if parser is None:
        return info
    b = source.encode("utf-8")
    tree = parser.parse(b)
    p = B._P(b, lang, path)
    funcs, imports = [], []
    try:
        p.collect(tree.root_node, [], funcs, imports)
    except RecursionError:
        funcs = []
    classes = []
    _classes(p, tree.root_node, [], classes)
    info["classes"] = [{"qual": q, "name": nm, "start": s, "end": e} for q, nm, s, e in classes]
    info["imports"] = [t for _, t in imports]
    aliases = {}
    for t in info["imports"]:
        for real, alias in re.findall(r"([\w.]+)\s+as\s+(\w+)", t):
            aliases[alias] = real.split(".")[-1]
    for alias, mod in re.findall(r"""(?:const|let|var)\s+(\w+)\s*=\s*require\(\s*['"]([^'"]+)['"]""", source):
        aliases[alias] = re.sub(r"\.[cm]?[jt]sx?$", "", mod.split("/")[-1])
    info["aliases"] = aliases
    # every import in the file, including ones inside functions, for telling outside names apart
    info["all_imports"] = re.findall(r"^[ \t]*((?:from\s+[\w.]+\s+)?import\s+[^\n;]+)", source, re.M) \
        if lang in ("python", "java", "kotlin", "scala", "javascript", "typescript", "tsx") else []
    seen = set()
    for f in funcs:
        if f.qual in seen:
            continue
        seen.add(f.qual)
        calls = []
        if f.body is not None or True:
            try:
                _calls(p, f.node, calls)
            except RecursionError:
                pass
        info["funcs"].append({"qual": f.qual, "name": f.name, "start": f.start, "end": f.end,
                              "test": bool(getattr(f, "is_test", False)), "calls": calls,
                              "sig": B.short(getattr(f, "display", f.name), 70)})
    return info


# ---- the whole repository ---------------------------------------------------------------------

class Graph:
    def __init__(self, root):
        self.root = root
        self.nodes = []          # dicts, index = id
        self.by_key = {}         # ("dir"|"file"|"class"|"fn", path, qual) -> id
        self.edges = {}          # (from id, to id) -> count   (function or file level)
        self.files = {}          # path -> scan info

    def add(self, key, **kw):
        if key in self.by_key:
            return self.by_key[key]
        nid = len(self.nodes)
        kw["id"] = nid
        self.nodes.append(kw)
        self.by_key[key] = nid
        return nid

    def dir_id(self, d):
        if d in ("", "."):
            return self.add(("dir", "", ""), kind="dir", name=os.path.basename(os.path.abspath(self.root)), parent=None,
                            path="")
        key = ("dir", d, "")
        if key in self.by_key:
            return self.by_key[key]
        parent = self.dir_id(os.path.dirname(d))
        return self.add(key, kind="dir", name=os.path.basename(d), parent=parent, path=d)


FAMILY = {"javascript": "js", "typescript": "js", "tsx": "js", "java": "jvm", "kotlin": "jvm", "scala": "jvm",
          "c": "c", "cpp": "c"}


def family(lang):
    return FAMILY.get(lang, lang)


def _nearest(cands, from_path):
    """The candidate file sharing the longest folder prefix with from_path."""
    fp = from_path.split("/")

    def common(p):
        n = 0
        for a, b in zip(fp, p.split("/")):
            if a != b:
                break
            n += 1
        return n
    best = max(cands, key=common)
    top = common(best)
    ties = [c for c in cands if common(c) == top]
    return best if len(ties) == 1 else None


class _PathIndex:
    """Find repository files by path suffix: 'pkg/mod' -> 'src/pkg/mod.py'."""

    def __init__(self, paths):
        self.paths = set(paths)
        self.by_noext = {}
        for p in paths:
            self.by_noext.setdefault(os.path.splitext(p)[0], []).append(p)
        self.dirs = {}
        for p in paths:
            self.dirs.setdefault(os.path.dirname(p), []).append(p)

    def exact(self, noext):
        return self.by_noext.get(noext.lstrip("/"), [])

    def suffix(self, noext, near):
        """Files whose path without extension ends with noext (on a folder boundary); the nearest if several."""
        noext = noext.strip("/")
        hits = [p for k, ps in self.by_noext.items() if k == noext or k.endswith("/" + noext) for p in ps]
        if len(hits) > 1:
            best = _nearest(hits, near)
            return [best] if best else []
        return hits

    def py_abs(self, modp, near):
        """An absolute Python import: the module path must start at a source root (a folder that is not a package),
        so 'import tarfile' does not match some vendored pkg/_backport/tarfile.py."""
        hits = []
        for k, ps in self.by_noext.items():
            if k == modp or k.endswith("/" + modp):
                prefix = k[: len(k) - len(modp)].rstrip("/")
                if not prefix or not self.exact(prefix + "/__init__"):
                    hits += ps
        if len(hits) > 1:
            best = _nearest(hits, near)
            return [best] if best else []
        return hits

    def suffix_dir(self, d, near):
        d = d.strip("/")
        ds = [x for x in self.dirs if x == d or x.endswith("/" + d)]
        if len(ds) > 1:
            best = _nearest(ds, near)
            ds = [best] if best else []
        return [p for x in ds for p in self.dirs[x]]


def resolve_import(path, lang, text, index):
    """Repository files an import statement refers to. Imports of outside libraries resolve to nothing."""
    here = os.path.dirname(path)
    out = []
    if lang == "python":
        m = re.match(r"\s*from\s+(\.*)([\w.]*)\s+import\s+(.+)", text, re.S)
        if m:
            dots, mod, names = m.group(1), m.group(2), m.group(3)
            names = [n.split(" as ")[0].strip() for n in re.sub(r"[()\\\n]", " ", names).split(",") if n.strip()]
            modp = mod.replace(".", "/")
            if dots:
                base = here
                for _ in range(len(dots) - 1):
                    base = os.path.dirname(base)
                stem = os.path.join(base, modp) if modp else base
                found = index.exact(stem) or index.exact(stem + "/__init__")
                out += found if modp else []
                for n in names:
                    out += index.exact(os.path.join(stem, n)) or index.exact(os.path.join(stem, n, "__init__"))
                if not modp and not out:
                    out += index.exact(stem + "/__init__")
            elif modp:
                out += index.py_abs(modp, path) or index.py_abs(modp + "/__init__", path)
                for n in names:
                    out += index.py_abs(modp + "/" + n, path) or index.py_abs(modp + "/" + n + "/__init__", path)
            return out
        for mod in re.findall(r"(?:^|,)\s*([\w.]+)(?:\s+as\s+\w+)?", re.sub(r"^\s*import\s+", "", text)):
            modp = mod.replace(".", "/")
            out += index.py_abs(modp, path) or index.py_abs(modp + "/__init__", path)
        return out
    if lang in ("javascript", "typescript", "tsx"):
        for spec in re.findall(r"""['"]([^'"]+)['"]""", text):
            if not spec.startswith("."):
                continue
            stem = os.path.normpath(os.path.join(here, re.sub(r"\.[cm]?[jt]sx?$", "", spec))).replace(os.sep, "/")
            out += index.exact(stem) or index.exact(stem + "/index")
        return out
    if lang in ("java", "kotlin", "scala"):
        m = re.search(r"import\s+(?:static\s+)?([\w.]+)(\.\*)?", text)
        if m:
            parts = m.group(1).split(".")
            if m.group(2):
                return index.suffix_dir("/".join(parts), path)
            for k in range(len(parts), 1, -1):  # a.b.C or a.b.C.member
                hit = index.suffix("/".join(parts[:k]), path)
                if hit:
                    return hit
        return out
    if lang == "go":
        for spec in re.findall(r'"([^"]+)"', text):
            segs = spec.split("/")
            for k in range(min(len(segs), 4), 0, -1):
                hit = index.suffix_dir("/".join(segs[-k:]), path)
                if hit:
                    out += hit
                    break
        return out
    for spec in re.findall(r"""['"<]([^'">]+)['">]""", text):  # C includes, Ruby requires, PHP, ...
        stem = re.sub(r"\.\w+$", "", spec)
        out += index.exact(os.path.normpath(os.path.join(here, stem)).replace(os.sep, "/")) or index.suffix(stem, path)
    for tok in re.findall(r"[\w]+(?:(?:::|\\)[\w]+)+", text):  # Rust a::b::c, PHP A\\B\\C
        out += index.suffix(re.sub(r"::|\\", "/", tok).replace("crate/", ""), path)
    return out


def _role(c, classquals):
    """'top' (module level), 'method' (directly in a class), 'class', or 'nested' (inside a function)."""
    kind, path, qual = c
    if kind == "class":
        return "class"
    if "." not in qual:
        return "top"
    return "method" if qual.rsplit(".", 1)[0] in classquals.get(path, ()) else "nested"


def resolve_call(path, caller, name, recv, cands, imported, by_stem, classquals, same_pkg, here_dir):
    """The definition a call refers to, or None when it cannot be told apart from others.
    A wrong arrow is worse than a missing one, so every rule demands a single candidate."""
    role = lambda c: _role(c, classquals)
    one = lambda xs: xs[0] if len(xs) == 1 else None
    local = [c for c in cands if c[1] == path]
    near = [c for c in cands if c[1] in imported or (same_pkg and os.path.dirname(c[1]) == here_dir and c[1] != path)]
    owner_cls = None
    q = caller
    while "." in q:
        q = q.rsplit(".", 1)[0]
        if q in classquals.get(path, ()):
            owner_cls = q
            break
    if recv is None:
        # a function nested in the caller, then anything at this file's top level, then an imported top-level name
        nested = [c for c in local if c[2] == caller + "." + name]
        if nested:
            return nested[0]
        if owner_cls and same_pkg:  # Java/Kotlin: a bare call is a method of the same class
            m = [c for c in local if c[2] == owner_cls + "." + name]
            if m:
                return m[0]
        top = [c for c in local if role(c) in ("top", "class")]
        if top:
            return one(top)
        if local:
            return None
        imp = [c for c in near if role(c) in ("top", "class")]
        if imp:
            return one(imp)
        if name not in GENERIC and name not in BUILTINS and len(name) > 2:
            glob = [c for c in cands if role(c) in ("top", "class")]
            return one(glob) if len(cands) == 1 else None
        return None
    if recv in ("self", "this", "cls", "super"):
        if owner_cls:
            m = [c for c in local if c[2] == owner_cls + "." + name]
            if m:
                return m[0]
        return None  # inherited from somewhere we cannot see for sure
    if recv in by_stem:  # module.func()
        mods = {c[1] for c in cands if c[1] in by_stem[recv]} & set(imported)
        if len(mods) == 1:
            m = next(iter(mods))
            return one([c for c in cands if c[1] == m and role(c) in ("top", "class")])
    # Class.method() (static call)
    cls = [c for c in cands if role(c) == "method" and c[2].rsplit(".", 1)[0].split(".")[-1] == recv
           and (c[1] == path or c in near)]
    if cls:
        return one(cls)
    # obj.method(): we do not know obj's type, so only a distinctive method name defined once nearby counts
    if name in GENERIC or name in BUILTINS or len(name) < 5:
        return None
    meth = [c for c in local + near if role(c) == "method"]
    if len(meth) == 1 and len([c for c in cands if role(c) == "method"]) == 1:
        return meth[0]
    return None


def build(root, sources=None):
    """sources: {path: text} to scan instead of the files on disk (used for the base side of a diff)."""
    t0 = time.time()
    g = Graph(root)
    paths = sorted(sources) if sources is not None else source_files(root)
    for path in paths:
        text = sources[path] if sources is not None else read_text(os.path.join(root, path))
        if text is None:
            continue
        g.files[path] = scan_file(path, text)
    g.dir_id("")
    by_stem = {}
    for path in g.files:
        stem = os.path.splitext(os.path.basename(path))[0]
        by_stem.setdefault(stem, []).append(path)
        if stem in ("__init__", "index", "mod"):
            by_stem.setdefault(os.path.basename(os.path.dirname(path)), []).append(path)
    # nodes: folders, files, classes, functions
    fn_ids, defs = {}, {}
    for path, info in sorted(g.files.items()):
        d = os.path.dirname(path)
        fid = g.add(("file", path, ""), kind="file", name=os.path.basename(path), parent=g.dir_id(d), path=path,
                    lang=info["lang"], loc=info["loc"], lines=info["lines"], test=info["test"])
        cls_ids = {}
        for c in sorted(info["classes"], key=lambda c: c["qual"].count(".")):
            parent = cls_ids.get(c["qual"].rsplit(".", 1)[0]) if "." in c["qual"] else None
            cls_ids[c["qual"]] = g.add(("class", path, c["qual"]), kind="class", name=c["name"],
                                       parent=parent if parent is not None else fid, path=path, line=c["start"],
                                       end=c["end"], loc=c["end"] - c["start"] + 1)
            defs.setdefault(c["name"], []).append(("class", path, c["qual"]))
        for f in info["funcs"]:
            owner = f["qual"].rsplit(".", 1)[0] if "." in f["qual"] else None
            parent = fid
            while owner:
                if owner in cls_ids:
                    parent = cls_ids[owner]
                    break
                if ("fn", path, owner) in g.by_key:
                    parent = g.by_key[("fn", path, owner)]
                    break
                owner = owner.rsplit(".", 1)[0] if "." in owner else None
            nid = g.add(("fn", path, f["qual"]), kind="fn", name=f["name"], parent=parent, path=path, line=f["start"],
                        end=f["end"], loc=f["end"] - f["start"] + 1, test=f["test"] or info["test"], sig=f["sig"],
                        qual=f["qual"])
            fn_ids[(path, f["qual"])] = nid
            defs.setdefault(f["name"], []).append(("fn", path, f["qual"]))
    # imports: which repository files each file refers to
    imported, external = {}, {}
    index = _PathIndex(g.files)
    for path, info in g.files.items():
        targets = set()
        for imp in info["imports"] + info.get("all_imports", []):  # includes imports inside functions
            for t in resolve_import(path, info["lang"], imp, index):
                if t != path and family(g.files[t]["lang"]) == family(info["lang"]):
                    targets.add(t)
        imported[path] = targets
        ext = set()
        for imp in info.get("all_imports", []):
            if resolve_import(path, info["lang"], imp, index):
                continue
            m = re.match(r"\s*from\s+\S+\s+import\s+(.+)", imp)
            body = m.group(1) if m else re.sub(r"^\s*import\s+(static\s+)?", "", imp)
            for part in re.sub(r"[(){}]", " ", body).split(","):
                part = part.strip()
                if " as " in part:
                    ext.add(part.split(" as ")[-1].strip())
                elif part:
                    ext.add(re.split(r"[.\s]", part.rstrip(".*"))[-1] if info["lang"] != "python" or m else part.split(".")[0])
        external[path] = ext
        for t in targets:
            k = (g.by_key[("file", path, "")], g.by_key[("file", t, "")])
            g.edges[k] = g.edges.get(k, 0) + 0  # an import alone: weight 0, still drawn
    same_pkg_langs = {"java", "kotlin", "go", "scala", "csharp", "swift"}
    classquals = {p: {c["qual"] for c in i["classes"]} for p, i in g.files.items()}
    unresolved = resolved = 0
    for path, info in g.files.items():
        here_dir = os.path.dirname(path)
        for f in info["funcs"]:
            src = fn_ids[(path, f["qual"])]
            owner = f["qual"].rsplit(".", 1)[0] if "." in f["qual"] else None
            for callee, _line in f["calls"]:
                name, recv, _new = _callee_name(callee)
                recv = info.get("aliases", {}).get(recv, recv)
                if not name or name not in defs:
                    continue
                fam = family(info["lang"])
                cands = [c for c in defs[name] if family(g.files[c[1]]["lang"]) == fam]
                if not cands:
                    continue
                if (recv is None and name in external[path]) or (recv and recv in external[path]):
                    unresolved += 1  # comes from an outside library
                    continue
                pick = resolve_call(path, f["qual"], name, recv, cands, imported.get(path, set()), by_stem,
                                    classquals, info["lang"] in same_pkg_langs, here_dir)
                if pick is None:
                    unresolved += 1
                    continue
                dst = fn_ids.get((pick[1], pick[2])) if pick[0] == "fn" else g.by_key.get(pick)
                if dst is None or dst == src:
                    continue
                resolved += 1
                g.edges[(src, dst)] = g.edges.get((src, dst), 0) + 1
    g.stats = {"files": len(g.files), "loc": sum(i["loc"] for i in g.files.values()),
               "functions": len(fn_ids), "calls": resolved, "unresolvedCalls": unresolved,
               "seconds": round(time.time() - t0, 2)}
    g.fn_ids = fn_ids
    return g


# ---- review: what changed, and what it can break ----------------------------------------------

def pick_base(root):
    if git(root, "status", "--porcelain").strip():
        return "HEAD"
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if git(root, "rev-parse", "--verify", "-q", ref).strip():
            mb = git(root, "merge-base", "HEAD", ref).strip()
            if mb and mb != git(root, "rev-parse", "HEAD").strip():
                return mb
    return "HEAD~1" if git(root, "rev-parse", "--verify", "-q", "HEAD~1").strip() else None


def _show(root, spec):
    r = subprocess.run(["git", "-C", root, "show", spec], capture_output=True)
    if r.returncode == 0 and b"\0" not in r.stdout[:8000] and len(r.stdout) <= MAX_BYTES:
        return r.stdout.decode("utf-8", "replace")
    return None


def _changed_lines(base, head):
    """Head line numbers that are new or changed, and head line numbers next to which base lines were removed."""
    bl, hl = (base or "").splitlines(), (head or "").splitlines()
    added, near_removed = set(), set()
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, bl, hl, autojunk=False).get_opcodes():
        if op in ("replace", "insert"):
            added.update(range(j1 + 1, j2 + 1))
        if op == "delete":
            near_removed.add(max(1, j1))
    return added, near_removed


def _fn_diff(base_text, head_text, label):
    d = list(difflib.unified_diff((base_text or "").splitlines(), (head_text or "").splitlines(),
                                  "before", "after", n=2, lineterm=""))
    d = d[2:]
    if len(d) > 160:
        d = d[:160] + ["… %d more diff lines" % (len(d) - 160)]
    return d


def review(g, base):
    root = g.root
    names = git(root, "diff", "--name-status", "-M", base, "--").splitlines()
    names += ["A\t" + p for p in git(root, "ls-files", "--others", "--exclude-standard").splitlines()]
    changes = []
    seen = set()
    for row in names:
        parts = row.split("\t")
        if len(parts) < 2:
            continue
        st = parts[0][0]
        old, new = (parts[1], parts[2]) if st == "R" and len(parts) > 2 else (parts[1], parts[1])
        if new in seen or not L.language_of(new) or any(s in SKIP_DIRS for s in new.split("/")[:-1]):
            continue
        seen.add(new)
        head = None if st == "D" else read_text(os.path.join(root, new))
        base_txt = None if st == "A" else _show(root, "%s:%s" % (base, old))
        if head == base_txt:
            continue
        changes.append((new, "A" if base_txt is None else ("D" if head is None else "M"), base_txt, head))

    changed_fns = []
    for path, st, base_txt, head in changes:
        if st == "D":
            info = scan_file(path, base_txt or "")
            fid = g.add(("file", path, ""), kind="file", name=os.path.basename(path),
                        parent=g.dir_id(os.path.dirname(path)), path=path, lang=info["lang"], loc=info["loc"],
                        lines=info["lines"], test=info["test"])
            g.nodes[fid]["status"] = "D"
            for f in info["funcs"]:
                nid = g.add(("fn", path, f["qual"]), kind="fn", name=f["name"], parent=fid, path=path,
                            line=f["start"], end=f["end"], loc=f["end"] - f["start"] + 1, test=info["test"],
                            sig=f["sig"], qual=f["qual"])
                g.nodes[nid]["status"] = "D"
                changed_fns.append(nid)
            continue
        fid = g.by_key.get(("file", path, ""))
        if fid is None:
            continue
        node = g.nodes[fid]
        node["status"] = st
        if st == "M":
            added, near = _changed_lines(base_txt, head)
            node["added"] = sorted(added)
            node["delta"] = [len(added), len(difflib.SequenceMatcher(None, (base_txt or "").splitlines(),
                                                                    (head or "").splitlines()).get_opcodes())]
        head_lines = (head or "").splitlines()
        base_info = scan_file(path, base_txt) if base_txt else {"funcs": []}
        base_funcs = {f["qual"]: f for f in base_info["funcs"]}
        base_lines = (base_txt or "").splitlines()
        head_funcs = {}
        for f in g.files[path]["funcs"]:
            head_funcs[f["qual"]] = f
        for qual, f in head_funcs.items():
            nid = g.fn_ids.get((path, qual))
            if nid is None:
                continue
            htext = "\n".join(head_lines[f["start"] - 1:f["end"]])
            if st == "A" or qual not in base_funcs:
                g.nodes[nid]["status"] = "A"
                g.nodes[nid]["diff"] = _fn_diff("", htext, qual)
                changed_fns.append(nid)
                continue
            bf = base_funcs[qual]
            btext = "\n".join(base_lines[bf["start"] - 1:bf["end"]])
            if re.sub(r"\s+", "", btext) != re.sub(r"\s+", "", htext):
                g.nodes[nid]["status"] = "M"
                g.nodes[nid]["diff"] = _fn_diff(btext, htext, qual)
                changed_fns.append(nid)
        for qual, bf in base_funcs.items():  # functions the change deleted
            if qual in head_funcs:
                continue
            nid = g.add(("fn", path, qual), kind="fn", name=bf["name"], parent=fid, path=path, line=bf["start"],
                        end=bf["end"], loc=bf["end"] - bf["start"] + 1, test=node.get("test"), sig=bf["sig"],
                        qual=qual)
            g.nodes[nid]["status"] = "D"
            g.nodes[nid]["diff"] = _fn_diff("\n".join(base_lines[bf["start"] - 1:bf["end"]]), "", qual)
            changed_fns.append(nid)

    # impact: who calls the changed functions (2 hops), and which tests reach them
    callers = {}
    for (a, b) in g.edges:
        callers.setdefault(b, set()).add(a)
    impact = {}
    for nid in changed_fns:
        frontier, seen_c, hops = {nid}, {nid}, {}
        for depth in (1, 2, 3, 4):
            nxt = set()
            for x in frontier:
                for c in callers.get(x, ()):
                    if c not in seen_c:
                        seen_c.add(c)
                        hops[c] = depth
                        nxt.add(c)
            frontier = nxt
        direct = sorted(c for c, h in hops.items() if h == 1)
        tests = sorted(c for c in hops if g.nodes[c].get("test"))
        g.nodes[nid]["callers"] = direct
        g.nodes[nid]["reachedBy"] = tests
        for c, h in hops.items():
            if h <= 2 and not g.nodes[c].get("status"):
                impact[c] = min(impact.get(c, 9), h)
    for c, h in impact.items():
        g.nodes[c]["impact"] = h
    return {"base": base, "baseLabel": _ref_label(root, base), "files": len(changes),
            "functions": len(changed_fns), "changedFns": changed_fns, "impacted": len(impact)}


def _ref_label(root, base):
    if base == "HEAD":
        return "your uncommitted changes vs the last commit"
    if not re.fullmatch(r"[0-9a-f]{7,40}", base):
        return "this branch vs %s" % base
    for ref in ("main", "master", "origin/main", "origin/master"):
        if git(root, "merge-base", "HEAD", ref).strip() == base:
            return "this branch vs %s" % ref
    return "the working copy vs %s" % git(root, "rev-parse", "--short", base).strip()


def attach_findings(g, base):
    """Witness review findings on the changed code, placed on the function (or file) they are in."""
    try:
        from . import __main__ as M
    except Exception:
        return 0
    import contextlib
    import io
    import tempfile
    out = os.path.join(tempfile.mkdtemp(prefix="witness-codemap-"), "review.json")
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            r = M.main(["--repo", g.root, "--base", base, "--session", "none", "--out", out, "--fail-on", "none"])
    except (SystemExit, Exception):
        return 0
    if not r:
        return 0
    n = 0
    for f in r.get("findings", []):
        path, line = f.get("file") or f.get("path"), f.get("line") or 1
        fid = g.by_key.get(("file", path, ""))
        if fid is None:
            continue
        target = fid
        best = None
        for nd in g.nodes:
            if nd.get("path") == path and nd["kind"] == "fn" and nd.get("line", 0) <= line <= nd.get("end", 0):
                if best is None or nd["loc"] < best["loc"]:
                    best = nd
        if best is not None:
            target = best["id"]
        g.nodes[target].setdefault("findings", []).append(
            {"severity": f.get("severity"), "text": B.short(f.get("text") or "", 400), "line": line,
             "detector": f.get("detector")})
        n += 1
    return n


# ---- output ------------------------------------------------------------------------------------

def to_json(g, rv=None, embed_sources=True):
    nodes = []
    for nd in g.nodes:
        d = {k: v for k, v in nd.items() if k in ("id", "parent") or not (v is None or v is False or v == [] or v == "")}
        nodes.append(d)
    data = {"schema": "witness-codemap/1", "root": os.path.basename(os.path.abspath(g.root)), "stats": g.stats,
            "nodes": nodes, "edges": [[a, b, w] for (a, b), w in g.edges.items()], "review": rv}
    if embed_sources:
        srcs, total = {}, 0
        changed = {nd["path"] for nd in g.nodes if nd.get("status") and nd.get("path")}
        order = sorted(g.files, key=lambda p: (p not in changed, p))
        for p in order:
            t = read_text(os.path.join(g.root, p))
            if t is None:
                continue
            if total + len(t) > 6_000_000 and p not in changed:
                continue
            srcs[p] = t
            total += len(t)
        data["sources"] = srcs
    return data


def stamp(root):
    h = hashlib.sha1()
    for p in source_files(root):
        try:
            st = os.stat(os.path.join(root, p))
        except OSError:
            continue
        h.update(("%s:%d:%d;" % (p, st.st_mtime_ns, st.st_size)).encode())
    h.update(git(root, "rev-parse", "HEAD").encode())
    try:
        h.update(str(os.stat(os.path.join(os.path.dirname(os.path.abspath(__file__)), "codemap.html")).st_mtime_ns).encode())
    except OSError:
        pass
    return h.hexdigest()


def make(root, base=None, review_mode=True, findings=True, embed=True):
    g = build(root)
    rv = None
    if review_mode:
        b = base or pick_base(root)
        if b:
            rv = review(g, b)
            if findings and rv["files"]:
                rv["findings"] = attach_findings(g, b)
    return to_json(g, rv, embed)


def render_html(data, live=False):
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "codemap.html")) as fh:
        page = fh.read()
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return page.replace("/*__DATA__*/null", blob).replace("/*__LIVE__*/false", "true" if live else "false")


def serve(root, port, base):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    cache = {}

    def page():
        s = stamp(root)
        if cache.get("stamp") != s:
            d = make(root, base)
            d["stamp"] = s
            cache.update(stamp=s, data=d, html=render_html(d, live=True))
        return cache["html"]

    def explain(query):
        from urllib.parse import parse_qs
        from . import explain as X
        q = parse_qs(query)
        if "data" not in cache:
            page()
        if q.get("stamp", [""])[0] != cache.get("stamp"):
            return {"error": "The code changed since this page loaded. Reload the page."}
        try:
            nid = int(q.get("id", ["-1"])[0])
            cache["data"]["nodes"][nid]
        except (ValueError, IndexError):
            return {"error": "Unknown item."}
        refresh = q.get("refresh", ["0"])[0] == "1"
        if q.get("mode", [""])[0] == "lines":
            return X.explain_lines(root, cache["data"], nid, refresh)
        prompt = X.prompt_for(cache["data"], nid, q.get("mode", ["auto"])[0])
        return X.ask(root, prompt, refresh=q.get("refresh", ["0"])[0] == "1")

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/stamp"):
                body, ctype = stamp(root).encode(), "text/plain"
            elif self.path.startswith("/explain?"):
                body, ctype = json.dumps(explain(self.path.split("?", 1)[1])).encode(), "application/json"
            elif self.path in ("/", "/index.html") or self.path.startswith("/?"):
                body, ctype = page().encode(), "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
    print("Code map for %s\nOpen http://localhost:%d — it rebuilds itself when a file changes. Ctrl-C to stop."
          % (root, httpd.server_address[1]), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def repo_root(start):
    r = git(start, "rev-parse", "--show-toplevel").strip()
    return r or start


def main(argv=None):
    ap = argparse.ArgumentParser(prog="witness-review codemap",
                                 description="The codebase as a mind map, with what calls what and what a change touches.")
    ap.add_argument("--repo", help="default: the git repository containing the current directory")
    ap.add_argument("--base", help="review the working copy against this ref (default: uncommitted changes, or this "
                                   "branch vs main)")
    ap.add_argument("--no-review", action="store_true", help="just the map, no change review")
    ap.add_argument("--no-findings", action="store_true", help="skip running the Witness review on the change")
    ap.add_argument("--html", nargs="?", const="", metavar="FILE", help="write a page (default .witness/codemap.html)")
    ap.add_argument("--json", nargs="?", const="-", metavar="FILE", help="write the map data as JSON")
    ap.add_argument("--serve", nargs="?", const=8771, type=int, metavar="PORT", help="live page (default port 8771)")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.repo or repo_root(os.getcwd()))
    if a.serve is not None or (a.html is None and a.json is None):
        serve(root, a.serve or 8771, a.base)
        return
    d = make(root, a.base, not a.no_review, not a.no_findings, embed=a.html is not None)
    if a.json:
        s = json.dumps(d, indent=1)
        if a.json == "-":
            print(s)
        else:
            with open(a.json, "w") as fh:
                fh.write(s)
    if a.html is not None:
        path = a.html or os.path.join(root, ".witness", "codemap.html")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(render_html(d))
        st = d["stats"]
        print("Wrote %s  (%d files, %d lines, %d functions, %d calls linked, %.1fs)"
              % (path, st["files"], st["loc"], st["functions"], st["calls"], st["seconds"]), file=sys.stderr)
