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
import collections
import difflib
import functools
import hashlib
import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
import tokenize

from . import blocks as B, configs, langs as L


SKIP_DIRS = {".git", "node_modules", "build", "target", "dist", ".venv", "venv", "__pycache__", ".gradle", ".idea",
             ".intellijPlatform", ".next", "out", "coverage", ".tox", ".mypy_cache", ".pytest_cache", "vendor",
             ".witness", "site-packages"}
MAX_BYTES = 1_000_000
LONG_LINE = 20_000  # no one wrote it by hand: its middle isn't read, and the review says so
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



def _known(s):
    from .detectors import marker
    return configs.known(s, marker(s)) if configs.KNOWN else s


def clip(s, n):
    """s cut to at most n characters at a word or sentence boundary, with "…" when cut: a reviewer reading a
    comment should never meet half a word ("Invoice.installmen")."""
    s = _known(str(s or ""))  # before it is cut: half of one isn't recognised
    s = re.sub(r"\s*[\r\n]\s*", " ", s.strip())  # spaces inside a line stay: they can be part of a value
    if len(s) <= n:
        return s
    cut = s[:n - 1]
    # a sentence end, not an abbreviation: "e.g. " and "i.e. " are not where a sentence stops
    ends = [m.start() for m in re.finditer(r"(?<!\be\.g)(?<!\bi\.e)(?<!\betc)(?<!\bvs)[.;] ", cut)]
    stop = ends[-1] if ends else -1
    cut = cut[:stop + 1] if stop > n * 0.6 else cut.rsplit(" ", 1)[0] if " " in cut else cut
    cut = cut.rstrip(",;:")
    return cut + ("`…" if cut.count("`") % 2 else "…")  # never leave a code span open


PROSE = ("issue", "why", "trigger", "consequence", "expect", "title", "reason")


def prose(s):
    """A model's words as plain words: text in the pull request can steer them, so they carry no mark of Witness's own
    (a check mark, "Shown by running the code"), link, @mention or HTML. What is in backticks stays as it is."""
    parts = re.split(r"(`[^`]*`)", str(s).replace("\\`", "`"))
    for k in range(0, len(parts), 2):
        t = re.sub(r"\*\*\s*shown by running the code\s*\*\*", "", parts[k], flags=re.I)
        t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
        t = re.sub(r"\bhttps?://", "", t)
        t = re.sub(r"(?<!\w)@(\w[\w/-]*)", r"`@\1`", t)
        parts[k] = re.sub(r"<(?=[A-Za-z/!])", "&lt;", t)
    return re.sub("[\u2705\u2611\u2714]\ufe0f?", "", "".join(parts))


def answer(v):
    """A model's parsed JSON answer with its prose fields as prose() leaves them; code, paths and names stay exact."""
    if isinstance(v, list):
        return [answer(x) for x in v]
    if isinstance(v, dict):
        return {k: prose(x) if k in PROSE and isinstance(x, str) else answer(x) for k, x in v.items()}
    return v


class GitError(RuntimeError):
    pass


def git(root, *args, may_fail=False, env=None):
    """What a git command prints. A command that fails raises: read as an empty answer, a failed `git diff` is a review
    that found nothing. may_fail is for questions where failing is the answer ("is this a commit?"), and gives ""."""
    r = subprocess.run(["git", "-C", root] + list(args), capture_output=True, encoding="utf-8", errors="replace", env=env)
    if r.returncode and not may_fail:
        raise GitError("git %s failed: %s" % (" ".join(args[:3]), r.stderr.strip()[-300:]))
    return r.stdout if r.returncode == 0 else ""


_ODD = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


# other people's code, put there by a tool; a package of your own may be named `venv`, but not at the top
INSTALLED = re.compile(r"^venv/|(^|/)(\.venv|site-packages|node_modules|\.[nt]ox)/")


def names(root, *args, may_fail=False, env=None):
    """The files a git command lists. A name that isn't UTF-8, or holds a line break or another control character, comes
    back with "\ufffd" in it: no such file can be read, so a changed one is listed as not reviewed and none of them can
    break a line of the review."""
    out = git(root, args[0], "-z", *args[1:], may_fail=may_fail, env=env)
    own = lambda p: not ("--others" in args and "--ignored" not in args and INSTALLED.search(p))  # an environment nobody ignored
    return [_ODD.sub("\ufffd", p) for p in out.split("\0") if p and own(p)]


@functools.lru_cache(maxsize=None)
def _imported(root):
    """Every module the repository's Python files import, and each package above it: one search of the repository."""
    out = set()
    for ln in git(root, "grep", "-hoE", "--untracked", r"(from|import) +[^][:space:],;()#]+", "--", "*.py",
                  may_fail=True).splitlines():
        name = ln.split()[-1]
        while name and name not in out:
            out.add(name)
            name = name.rpartition(".")[0]
    return out


@functools.lru_cache(maxsize=None)
def import_root(root, folder):
    """The folder of the repository that must be on Python's path to import the modules in `folder`, as the repository's
    own imports have it: for libs/price/src/price (a package) that is libs/price/src, or "" when code says
    `import libs.price.src.price`."""
    parts = folder.split("/") if folder else []
    has = lambda k: os.path.exists(os.path.join(root, *parts[:k], "__init__.py"))
    top = len(parts)
    while top and has(top):
        top -= 1
    if top == len(parts):  # not a package: only a source folder's own name is left out of an import
        top = max([k + 1 for k, p in enumerate(parts) if p in ("src", "lib", "python")] or [0])
    longer = [k for k in range(top) if all(p.isidentifier() for p in parts[k:])]
    if longer:
        say = {k: ".".join(parts[k:max(top + 1, k + 1)]) for k in longer}
        top = next((k for k in longer if say[k] in _imported(root)), top)
    return "/".join(parts[:top])


def module_name(root, path):
    """How Python code imports a file of the repository: price.tax for libs/price/src/price/tax.py."""
    at = import_root(root, os.path.dirname(path))
    p = re.sub(r"\.py$", "", path[len(at) + 1:] if at else path)
    return (p[:-9] if p.endswith("/__init__") else p).replace("/", ".")


def changed(root, base, staged=False):
    """[(status letter, old path, new path)]: the working copy with its untracked files (or, staged, the index) vs base."""
    row, out = names(root, "diff", *(["--cached"] if staged else []), "--name-status", "-M", base, "--"), []
    while row:
        n = 3 if row[0][0] in "RC" else 2
        out.append((row[0][0], row[1], row[n - 1]))
        row = row[n:]
    return out + ([] if staged else [("A", p, p) for p in names(root, "ls-files", "--others", "--exclude-standard")])


# the real lines, whatever the pull request's .gitattributes says (`*.py -diff` turns a change into "Binary files
# differ") and without running a program a git config names to show them
TRUE_DIFF = ("diff", "--text", "--no-ext-diff", "--no-textconv")


def file_diff(root, base, path, context):
    diff = git(root, *TRUE_DIFF, "-U%d" % context, base, "--", path).replace("\0", " ")
    was = [a for a, b in moved(root, base).items() if b == path] if "\nnew file mode " in diff[:2000] else []
    if was:  # a renamed file: against its old text, as GitHub shows it
        diff = git(root, *TRUE_DIFF, "-M", "-U%d" % context, base, "--", was[0], path).replace("\0", " ")
    return diff


@functools.lru_cache(maxsize=8)
def moved(root, base):
    """{old path: new path} of the files this change renamed. Kept: git compares every added file with every deleted one."""
    row = git(root, "diff", "--name-status", "-M", "--diff-filter=R", "-z", base).split("\0")
    return dict(zip(row[1::3], row[2::3]))


CREDENTIALS = re.compile(r"(?i)(^|/)(\.env(\.(?!example$|sample$|template$|dist$)[^/]+)?|\.?kubeconfig|vault\.ya?ml|\.pgpass|\.git-credentials|\.dockercfg|\.docker/config\.json|\.terraformrc|id_(rsa|dsa|ecdsa|ed25519)|"
                         r"[^/]+\.env|\.envrc|secrets\.(ya?ml|json|toml)|service[-_]account[^/]*\.json|\.npmrc|\.pypirc|\.netrc|\.htpasswd|credentials(\.json)?|"
                         r"[^/]+\.(pem|key|ppk|p12|pfx|jks|keystore|kubeconfig|tfvars|tfstate|kdbx))$")


def pr_diff(root, base, limit, pathspec=()):
    """(the pull request's diff for a model, [files left out of it]). Source code comes first, so a large data file
    can't push it past the limit; images and other binaries are left out, and so are files that hold credentials and
    installed packages. Vendored code comes last."""
    rows = [r.split("\t", 2) for r in git(root, "diff", "--numstat", "--no-renames", "-z", base, "--", *pathspec).split("\0")]
    files = [r[2] for r in rows if len(r) == 3 and not CREDENTIALS.search(r[2]) and not INSTALLED.search(r[2]) and (r[0] != "-" or L.language_of(r[2]) or
                                                    read_text(os.path.join(root, r[2])) is not None)]
    files.sort(key=lambda p: (bool(re.search(r"(^|/)vendor/", p)), not L.language_of(p), L.is_test_path(p)))  # stable: git's order within each
    for around in (30, 10, 5):  # a large change with less code around it says more than half of it with plenty
        text, left = _fit(root, base, files, limit, around)
        if not any(map(L.language_of, left)):
            break
    return text, left


def _fit(root, base, files, limit, around):
    from .detectors import marker
    out, size, left, mark = [], 0, [], marker()
    for p in files:  # by the path git gives: a file's own text can hold a line that looks like another file's header
        whole = [_show(root, "%s:%s" % (base, p)), read_text(os.path.join(root, p))] if p.endswith((".yaml", ".yml")) else []
        d = configs.hide(p, file_diff(root, base, p, around), mark, {v for t in whole for _, _, v, _ in configs.scan(t or "")})
        if size + len(d) > limit:
            left.append(p)
            if L.language_of(p) and limit - size > 2000:  # part of a source file is better than none of it
                out.append(d[:limit - size])
                size = limit
            continue
        out.append(d)
        size += len(d)
    return "".join(out), left


# git exports these to hooks (GIT_INDEX_FILE always, during a commit); inherited by `git worktree add` or commands run
# inside a worktree, they point at the main repository's index and break the checkout
_GIT_LOCAL = ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX",
              "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def git_env():
    return {k: v for k, v in os.environ.items() if k not in _GIT_LOCAL}


def worktree_add(root, wt, rev):
    """A detached worktree of rev at wt. Raises GitError instead of leaving an empty folder behind silently."""
    for _ in range(3):  # git fails when another run on this repository removes its own worktree at that moment
        r = subprocess.run(["git", "-C", root, "worktree", "add", "--detach", "-f", wt, rev], capture_output=True,
                           text=True, env=git_env())
        if not r.returncode or "could not create directory" not in r.stderr:
            break
    if r.returncode or not os.path.exists(os.path.join(wt, ".git")):
        raise GitError("could not check out %s in a temporary worktree: %s" % (rev, (r.stderr or "").strip()[-200:]))
    from .tree import cut
    cut(wt)
    _version_files(root, wt, rev)


def _version_files(root, wt, rev):
    """Give an old checkout the version file its build writes (setuptools-scm, hatch-vcs): git ignores it, so a checkout
    has none and `import package` fails. Only that file, only while neither side tracks it, and only when this change
    leaves the build's own files alone: any other generated file could be this change's code, run as the old version."""
    from .tree import share
    setup = ["pyproject.toml", "setup.py", "setup.cfg"]
    said = "\n".join(read_text(os.path.join(wt, f)) or "" for f in setup)
    for p in re.findall(r"""(?m)^[^#\n]*?\b(?:version_file|write_to|version-file)["']?\s*[=:]\s*["']([^"'\n]+\.py)["']""", said):
        src, dst = os.path.join(root, p), os.path.join(wt, p)
        if os.path.normpath(p) != p or p.startswith(("/", "..")) or os.path.lexists(dst) or not os.path.isfile(src) or \
                os.path.realpath(src) != os.path.join(os.path.realpath(root), p) or not os.path.isdir(os.path.dirname(dst)):
            continue
        if git(root, "ls-files", "--", ":(literal)" + p) or git(root, "diff", "--name-only", rev, "--", *setup) or \
                not git(root, "ls-files", "--others", "--ignored", "--exclude-standard", "--", ":(literal)" + p):
            continue
        share(os.path.dirname(dst), os.path.basename(dst), read_text(src) or "")


def worktree_remove(root, wt):
    subprocess.run(["git", "-C", root, "worktree", "remove", "--force", wt], capture_output=True, env=git_env())
    shutil.rmtree(wt, ignore_errors=True)


def decode(data, path):
    """A file's text, or None if it isn't text Witness can read: too large, UTF-16, or a binary. A NUL byte in source
    code is read as a space: it makes git and most tools call the file binary, which would hide it. The middle of a very
    long line becomes its fingerprint (some patterns take minutes on one), and the line is listed as not read whole."""
    if len(data) > MAX_BYTES or data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return None
    if b"\0" in data:
        if not L.language_of(path) and b"\0" in data[:8000]:
            return None
        data = data.replace(b"\0", b" ")
    text = data.decode("utf-8", "replace")
    if len(data) > LONG_LINE:
        lines = text.split("\n")
        for k, ln in enumerate(lines):
            if len(ln) > LONG_LINE:
                CLIPPED.setdefault(path, k + 1)
                lines[k] = "%s…%s…%s" % (ln[:2000], hashlib.sha1(ln.encode("utf-8", "replace")).hexdigest(), ln[-2000:])
        text = "\n".join(lines)
    return text


CLIPPED = {}  # a file as it was opened -> its first line that was too long to read whole


def long_line(data):
    """The number of data's first line that is too long to be read whole, or 0."""
    return 0 if len(data) <= LONG_LINE else next((k for k, ln in enumerate(data.split(b"\n"), 1) if len(ln) > LONG_LINE), 0)


def head_of(path):
    """A file's bytes, up to just past the size that is too large to read."""
    try:
        with open(path, "rb") as fh:
            return fh.read(MAX_BYTES + 1)
    except OSError:
        return b"\xff\xfe"  # can't be opened: as unreadable as another encoding


def why_unread(root, path, data=None):
    """Why a changed file, or a part of it, was not reviewed; None when it was. `data`: what is being committed, when that
    isn't what is in the working copy."""
    full = os.path.join(root, path)
    if "\ufffd" in path:
        return "its name isn't text"
    if os.path.isdir(full) and not os.path.islink(full):
        return "a submodule: its own changes aren't part of this review"
    if any(s in SKIP_DIRS for s in path.split("/")[:-1]):
        return "in a folder that usually holds generated or third-party code" if L.language_of(path) else None
    ln = CLIPPED.get(full) if data is None else long_line(data)
    if ln and (data is None or len(data) <= MAX_BYTES):
        return "line %d is over %d characters, so its middle was not read" % (ln, LONG_LINE)
    if data is not None:
        return None if not L.language_of(path) or decode(data, path) is not None else \
            "over 1 MB" if len(data) > MAX_BYTES else "not text Witness can read"
    if not L.language_of(path) or not os.path.lexists(full):
        return None
    if os.path.realpath(full) != os.path.join(os.path.realpath(root), path):
        inside = os.path.realpath(full).startswith(os.path.realpath(root) + os.sep)
        return "a link to another file here" if inside else "a link that leaves the repository"
    if read_text(full) is not None:
        return None
    return "over 1 MB" if os.path.getsize(full) > MAX_BYTES else "not text Witness can read"


def read_text(path):
    try:
        if os.path.getsize(path) > MAX_BYTES or "\ufffd" in path:  # see names(): this may be another file's name
            return None
        with open(path, "rb") as fh:
            return decode(fh.read(), path)
    except OSError:
        return None


_INSIDE = set()  # the repositories under review
# the Python running Witness may live in the repository (.venv) and its files may be links; no other folder is trusted
# by its name: a pull request can commit a site-packages/ or a node_modules/ of its own
_OWN = tuple({os.path.abspath(p) + os.sep for p in (sys.prefix, sys.base_prefix)})


def stay_inside(root):
    """From here on, this process refuses to open a file of the repository through a link that leaves it or leads into
    its .git, and to write through any link: a pull request can commit `helpers.py -> ~/.ssh/id_rsa`, and Witness would
    put that file in a prompt or a comment, or `.witness/review.json -> ../.git/hooks/pre-commit`. One hook on every
    open (Python's audit events), so a read or a write added later is covered too."""
    if not _INSIDE:
        v = re.search(r"(\d+)\.(\d+)", subprocess.run(["git", "--version"], capture_output=True, text=True).stdout)
        if v and (int(v.group(1)), int(v.group(2))) < (2, 31):  # the first git that takes the settings in _safe_git
            raise SystemExit("witness: needs git 2.31 or newer (this is %s): an older one ignores the settings that stop "
                             "a repository's own git config from running programs" % v.group(0))

        def check(event, args):
            if event != "open" or not isinstance(args[0], (str, bytes)):
                return
            p = os.fsdecode(args[0])
            if args[1] is None and not os.path.isabs(p):  # os.open below an open folder (dir_fd), as rmtree and
                return  # tree.put do: the name is not one in the current folder, and they follow no link
            p = os.path.abspath(p)
            for r, real in tuple(_INSIDE):
                if p.startswith(r + os.sep) and not p.startswith((r + os.sep + ".git" + os.sep,) + _OWN):
                    to = os.path.realpath(p)
                    if to == real + p[len(r):]:
                        continue  # no link on the way
                    if to != real and not to.startswith(real + os.sep):
                        raise PermissionError(13, "a link that leaves the repository", p)
                    if any(x.lower() == ".git" for x in to[len(real):].split(os.sep)):  # .GIT is .git on a Mac
                        raise PermissionError(13, "a link into .git", p)
                    if (args[2] or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                        raise PermissionError(13, "a link: Witness writes only to real files", p)
        sys.addaudithook(check)
    for r in {os.path.abspath(root), os.path.realpath(root)}:
        _INSIDE.add((r, os.path.realpath(root)))


def source_files(root):
    listed = names(root, "ls-files", "--cached", "--others", "--exclude-standard", may_fail=True)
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


def _calls(p, n, out, top=True, depth=0, inside=False):
    """Every call made in n, not counting calls inside nested function definitions (unless `inside`)."""
    if depth > 200:
        return
    if not top and not inside and (n.type in L.FUNCTIONS or n.type in L.CLASSES):
        return
    if n.type in L.CALLS or n.type == "explicit_constructor_invocation":
        c = p.callee(n)
        if c:
            raw = p.b[n.start_byte:min(n.end_byte, n.start_byte + 8)].decode("utf-8", "replace")
            if re.match(r"(self|this|\$this)\s*(\.|->)", raw) and "." not in c.rstrip("()"):
                c = "self." + c  # callee() drops the self./this. prefix; keep it, it says where to look
            out.append((c, n.start_point[0] + 1))
    for ch in n.named_children:
        _calls(p, ch, out, False, depth + 1, inside)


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


_SCAN_CACHE = {}


CACHE_VERSION = 6


def _cache_dir():
    """The parse cache lives in the user's own cache folder, never in the repository under review: a pull request
    (or an agent) can commit any file to the repository, and a cache read from there would let it run code."""
    base = os.environ.get("WITNESS_CACHE_DIR") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "witness")
    return os.path.join(base, "scans")


def _cache_path(root):
    import hashlib
    try:  # parses from a different parser setup (none, or another version) must not be reused
        from importlib.metadata import version
        parser = version("tree-sitter-language-pack")
    except Exception:  # noqa: BLE001 - not installed (or no metadata): its own cache
        parser = "none"
    key = hashlib.sha256((os.path.realpath(root) + "\0" + parser).encode()).hexdigest()[:16]
    return os.path.join(_cache_dir(), "%s-v%d.pickle" % (key, CACHE_VERSION))


def _cache_key():
    """A per-user secret: each cache file is signed with it, and a file whose signature doesn't match is ignored."""
    path = os.path.join(_cache_dir(), "key")
    try:
        with open(path, "rb") as fh:
            k = fh.read()
        if len(k) == 32:
            return k
    except OSError:
        pass
    k = os.urandom(32)
    os.makedirs(_cache_dir(), mode=0o700, exist_ok=True)
    fd = os.open(path + ".%d.tmp" % os.getpid(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(k)
    os.replace(path + ".%d.tmp" % os.getpid(), path)
    return k


def load_scan_cache(root):
    """Parse results saved by an earlier run, so a new process (a hook, the CLI) re-parses only changed files."""
    import hashlib
    import hmac
    import pickle
    try:
        with open(_cache_path(root), "rb") as fh:
            blob = fh.read()
        sig, data = blob[:32], blob[32:]
        if not hmac.compare_digest(sig, hmac.new(_cache_key(), data, hashlib.sha256).digest()):
            return  # not written by this user's Witness: never unpickle it
        got = pickle.loads(data)
        if isinstance(got, dict):
            _SCAN_CACHE.update(got)
    except Exception:  # noqa: BLE001 - a cache that won't load is rebuilt
        pass


def save_scan_cache(root, g):
    """Keep only entries for files in this map, so the cache does not grow without end."""
    import pickle
    keep = {}
    for k, v in _SCAN_CACHE.items():
        if k[0] in g.files and g.files[k[0]] is v:
            keep[k] = v
    import hashlib
    import hmac
    path = _cache_path(root)
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        data = pickle.dumps(keep, protocol=pickle.HIGHEST_PROTOCOL)
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "wb") as fh:
            fh.write(hmac.new(_cache_key(), data, hashlib.sha256).digest() + data)
        os.replace(tmp, path)
    except OSError:
        pass


def scan_file(path, source):
    """scan_file, remembered by path and content: a rebuild re-parses only files that changed."""
    key = (path, len(source), hashlib.blake2b(source.encode("utf-8", "replace"), digest_size=16).digest())
    hit = _SCAN_CACHE.get(key)
    if hit is None:
        if len(_SCAN_CACHE) > 300_000:
            _SCAN_CACHE.clear()
        hit = _SCAN_CACHE[key] = _scan_file(path, source)
    return hit


def _scan_file(path, source):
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
    # every import in the file, including ones inside functions, for telling outside names apart
    info["all_imports"] = re.findall(r"^[ \t]*((?:from\s+[\w.]+\s+)?import\s+[^\n;]+)", source, re.M) \
        if lang in ("python", "java", "kotlin", "scala", "javascript", "typescript", "tsx") else []
    if lang in ("javascript", "typescript", "tsx"):  # import { a,\n b } from 'x' spans lines
        info["all_imports"] += [re.sub(r"\s+", " ", m) for m in re.findall(
            r"""^[ \t]*(import\s+(?:type\s+)?[\w$]*\s*,?\s*\{[^}]*\}\s*from\s*['"][^'"]+['"])""", source, re.M)]
    # names given a value in this file (x = ..., const x = ...): a bare call to one is a local, not a definition elsewhere
    info["assigned"] = set(re.findall(r"(?:^|[;{(,\s])([A-Za-z_$][\w$]*)\s*=(?!=)", source))
    aliases = {}
    for t in info["imports"] + info["all_imports"]:
        for alias, mod in re.findall(r"""\*\s+as\s+(\w+)\s+from\s+['"]([^'"]+)['"]""", t):  # import * as X from 'm'
            aliases[alias] = re.sub(r"\.[cm]?[jt]sx?$", "", mod.split("/")[-1])
        for real, alias in re.findall(r"([\w.]+)\s+as\s+(\w+)", t):
            aliases.setdefault(alias, real.split(".")[-1])
    for alias, mod in re.findall(r"""(?:const|let|var)\s+(\w+)\s*=\s*require\(\s*['"]([^'"]+)['"]""", source):
        aliases[alias] = re.sub(r"\.[cm]?[jt]sx?$", "", mod.split("/")[-1])
    info["aliases"] = aliases
    info["types"] = declared_types(lang, source)
    if lang == "go":  # func (d *T) m() is a method of T, written outside T's body
        for f in funcs:
            rcv = f.node.child_by_field_name("receiver") if f.node.type == "method_declaration" else None
            m = re.search(r"(\w+)(?:\[[^\]]*\])?\s*\)\s*$", p.text(rcv)) if rcv is not None else None
            if m and "." not in f.qual:
                f.qual = m.group(1) + "." + f.qual
    # every function's lines, overloads included (the list below keeps one entry per name)
    info["spans"] = [{"qual": f.qual, "name": f.name, "start": f.start, "end": f.end} for f in funcs]
    stub = lambda f: any(d.split(".")[-1] == "overload" for d in getattr(f, "decorators", None) or [])
    real, seen = {f.qual for f in funcs if not stub(f)}, set()
    for f in funcs:
        if f.qual in seen or stub(f) and f.qual in real:  # @overload: the definition that runs comes after its stubs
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
    # the rest: calls made when the file is loaded, and in functions that aren't listed (a decorated one in another, a handler)
    every, listed = [], {c for f in info["funcs"] for c in f["calls"]}
    try:
        _calls(p, tree.root_node, every, inside=True)
    except RecursionError:
        pass
    info["outside"] = [c for c in every if c not in listed]
    return info


# ---- the whole repository ---------------------------------------------------------------------

class Graph:
    def __init__(self, root):
        self.root = root
        self.nodes = []          # dicts, index = id
        self.by_key = {}         # ("dir"|"file"|"class"|"fn", path, qual) -> id
        self.edges = {}          # (from id, to id) -> count   (function or file level)
        self.sites = {}          # (from id, to id) -> lines of the linked calls
        self.outside = {}        # to id -> [(file id, line)]: linked calls made outside every listed function
        self.files = {}          # path -> scan info
        self.unread = []         # changed source files Witness could not read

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
        self.by_noext, self.by_last, self.dirs, self.dirs_by_last = {}, {}, {}, {}
        for p in paths:
            k = os.path.splitext(p)[0]
            self.by_noext.setdefault(k, []).append(p)
            self.by_last.setdefault(k.rsplit("/", 1)[-1], set()).add(k)
            self.dirs.setdefault(os.path.dirname(p), []).append(p)
        for d in self.dirs:
            self.dirs_by_last.setdefault(d.rsplit("/", 1)[-1], set()).add(d)

    def exact(self, noext):
        return self.by_noext.get(noext.lstrip("/"), [])

    def _keys(self, noext):
        """Index keys equal to noext or ending in '/' + noext, looked up by their last segment (no full scan)."""
        cache = self.__dict__.setdefault("_kcache", {})  # the same module is imported from many files
        got = cache.get(noext)
        if got is None:
            last = noext.rsplit("/", 1)[-1]
            got = cache[noext] = [k for k in self.by_last.get(last, ()) if k == noext or k.endswith("/" + noext)]
        return got

    def suffix(self, noext, near):
        """Files whose path without extension ends with noext (on a folder boundary); the nearest if several."""
        noext = noext.strip("/")
        hits = [p for k in self._keys(noext) for p in self.by_noext[k]]
        if len(hits) > 1:
            best = _nearest(hits, near)
            return [best] if best else []
        return hits

    def py_abs(self, modp, near):
        """An absolute Python import: the module path must start at a source root (a folder that is not a package),
        so 'import tarfile' does not match some vendored pkg/_backport/tarfile.py."""
        hits = []
        for k in self._keys(modp):
            prefix = k[: len(k) - len(modp)].rstrip("/")
            if not prefix or not self.exact(prefix + "/__init__"):
                hits += self.by_noext[k]
        if len(hits) > 1:
            best = _nearest(hits, near)
            return [best] if best else []
        return hits

    def suffix_dir(self, d, near):
        d = d.strip("/")
        ds = [x for x in self.dirs_by_last.get(d.rsplit("/", 1)[-1], ()) if x == d or x.endswith("/" + d)]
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


TYPE_DECL = {
    # Type name  (Java, C#, Kotlin-free typed languages): fields, locals, parameters
    "c_style": re.compile(r"\b([A-Z]\w*)(?:<[^;=(){}]*?>)?(?:\[\])*\s+(\w+)\s*(?=[=;,)])"),
    # name: Type  (TypeScript, Kotlin, Python annotations, Swift, Scala)
    "colon": re.compile(r"\b(\w+)\??\s*:\s*([A-Z]\w*)"),
    # name = new Type(  /  name = Type(  (Java, JS/TS, Python constructors)
    "new": re.compile(r"\b(\w+)\s*=\s*(?:new\s+)?([A-Z]\w*)\s*(?:<[^>]*>)?\("),
}
TYPED = {"java": ("c_style", "new"), "csharp": ("c_style", "new"), "kotlin": ("colon", "new"),
         "scala": ("colon", "new"), "swift": ("colon", "new"), "typescript": ("colon", "new"), "tsx": ("colon", "new"),
         "javascript": ("new",), "python": ("colon", "new"), "dart": ("c_style", "new")}


def declared_types(lang, source):
    """{variable or field name: class name} read from declarations; a name declared with two types is dropped."""
    seen = {}
    for kind in TYPED.get(lang, ()):
        for m in TYPE_DECL[kind].finditer(source):
            var, typ = (m.group(2), m.group(1)) if kind == "c_style" else (m.group(1), m.group(2))
            if var in ("return", "new", "class", "extends", "implements", "throws", "this") or not typ[:1].isupper():
                continue
            if seen.get(var, typ) != typ:
                seen[var] = None
            else:
                seen[var] = typ
    return {k: v for k, v in seen.items() if v}


# languages where another file's function is visible only through an import or a shared package, both of which
# are already followed; in these a name defined once somewhere else is not evidence of a call
IMPORT_SCOPED = {"python", "js", "go", "jvm", "csharp", "rust", "swift", "dart"}


class _Defs:
    """Definitions indexed for call matching: by (language family, name), then by file and by folder."""

    def __init__(self, g, classquals):
        self.idx, self.classes = {}, {}
        for path, info in g.files.items():
            fam, d, cq = family(info["lang"]), os.path.dirname(path), classquals[path]
            recs = [("class", path, c["qual"], "class", d) for c in info["classes"]]
            for f in info["funcs"]:
                q = f["qual"]
                role = "top" if "." not in q else ("method" if q.rsplit(".", 1)[0] in cq else "nested")
                recs.append(("fn", path, q, role, d))
            for r in recs:
                name = r[2].rsplit(".", 1)[-1]
                e = self.idx.setdefault((fam, name), {"file": {}, "dir": {}, "n": 0, "methods": 0})
                e["file"].setdefault(path, []).append(r)
                e["dir"].setdefault(d, []).append(r)
                e["n"] += 1
                e["methods"] += r[3] == "method"
                if r[0] == "class":
                    self.classes.setdefault((fam, name), set()).add(path)

    def get(self, fam, name):
        return self.idx.get((fam, name))


def resolve_call(path, caller, name, recv, e, imported, by_stem, classquals, same_pkg, here_dir, types=None,
                 fam=None, defs=None, assigned=None):
    """The definition a call refers to, or None when it cannot be told apart from others.
    A wrong arrow is worse than a missing one, so every rule demands a single candidate."""
    one = lambda xs: xs[0] if len(xs) == 1 else None  # noqa: E731
    local = e["file"].get(path, [])
    near = [r for f in imported for r in e["file"].get(f, ())]
    if same_pkg:
        near += [r for r in e["dir"].get(here_dir, ()) if r[1] != path and r[1] not in imported]
    owner_cls = None
    q = caller
    while "." in q:
        q = q.rsplit(".", 1)[0]
        if q in classquals.get(path, ()):
            owner_cls = q
            break
    if recv is None:
        nested = [r for r in local if r[2] == caller + "." + name]
        if nested:
            return nested[0]
        if owner_cls and same_pkg:  # Java/Kotlin: a bare call is a method of the same class
            m = [r for r in local if r[2] == owner_cls + "." + name]
            if m:
                return m[0]
        top = [r for r in local if r[3] in ("top", "class")]
        if top:
            return one(top)
        if local:
            return None
        imp = [r for r in near if r[3] in ("top", "class")]
        if imp:
            return one(imp)
        if e["n"] == 1 and name not in GENERIC and name not in BUILTINS and len(name) > 2 and \
                name not in (assigned or ()) and fam not in IMPORT_SCOPED:
            r = next(r for rs in e["file"].values() for r in rs)
            return r if r[3] in ("top", "class") else None
        return None
    if recv in ("self", "this", "cls", "super"):
        if owner_cls:
            m = [r for r in local if r[2] == owner_cls + "." + name]
            if m:
                return m[0]
        return None  # inherited from somewhere we cannot see for sure
    if recv in by_stem:  # module.func()
        mods = set(by_stem[recv]) & set(imported)
        if len(mods) == 1:
            m = next(iter(mods))
            return one([r for r in e["file"].get(m, ()) if r[3] in ("top", "class")])
    cls_of = lambda r: r[2].rsplit(".", 1)[0].split(".")[-1]  # noqa: E731
    # Class.method() (static call) or obj.method() where obj's declared type is known
    typ = recv if recv[:1].isupper() else (types or {}).get(recv)
    if typ and defs is not None:
        homes = defs.classes.get((fam, typ), set())
        if len(homes) > 1:  # several classes with this name: prefer the one this file can see
            homes = {h for h in homes if h == path or h in imported or (same_pkg and os.path.dirname(h) == here_dir)}
        if len(homes) == 1:
            h = next(iter(homes))
            return one([r for r in e["file"].get(h, ()) if r[3] == "method" and cls_of(r) == typ])
        return None
    # obj.method() with an unknown type: only a distinctive method name defined once in the repository
    if name in GENERIC or name in BUILTINS or len(name) < 5 or e["methods"] != 1:
        return None
    meth = [r for r in local + near if r[3] == "method"]
    return one(meth)


def build(root, sources=None):
    """sources: {path: text} to scan instead of the files on disk (used for the base side of a diff)."""
    t0 = time.time()
    stay_inside(root)
    if sources is None:
        configs.learn(root)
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
    D = _Defs(g, classquals)
    unresolved = resolved = 0
    own = {}  # (path, name): whether the file gives the name a meaning of its own; read once, not once a call
    for path, info in g.files.items():
        here_dir = os.path.dirname(path)
        fam = family(info["lang"])
        imp_here, ext_here, aliases = imported.get(path, set()), external[path], info.get("aliases", {})
        same_pkg = info["lang"] in same_pkg_langs
        types = info.get("types") or {}
        for f in info["funcs"] + [{"qual": "", "calls": info.get("outside", ())}]:
            src = fn_ids.get((path, f["qual"]))
            for callee, line in f["calls"]:
                name, recv, _new = _callee_name(callee)
                recv = aliases.get(recv, recv)
                e = D.get(fam, name) if name else None
                if e is None:
                    continue
                if (recv is None and name in ext_here) or (recv and recv in ext_here):
                    unresolved += src is not None  # comes from an outside library
                    continue
                pick = resolve_call(path, f["qual"], name, recv, e, imp_here, by_stem, classquals, same_pkg,
                                    here_dir, types, fam, D, info.get("assigned"))
                if pick is None:
                    unresolved += src is not None
                    continue
                dst = fn_ids.get((pick[1], pick[2])) if pick[0] == "fn" else g.by_key.get(tuple(pick[:3]))
                if dst is None or dst == src:
                    continue
                if src is None:
                    if pick[1] != path and (path, name) not in own:
                        own[path, name] = rebinds(_lines(root, path), name)
                    if rebinds(_lines(root, path)[line - 1:line], name) if pick[1] == path else own[path, name]:
                        continue
                if src is None:
                    g.outside.setdefault(dst, []).append((g.by_key[("file", path, "")], line))
                    continue
                resolved += 1
                g.edges[(src, dst)] = g.edges.get((src, dst), 0) + 1
                g.sites.setdefault((src, dst), []).append(line)
    g.stats = {"files": len(g.files), "loc": sum(i["loc"] for i in g.files.values()),
               "functions": len(fn_ids), "calls": resolved, "unresolvedCalls": unresolved,
               "seconds": round(time.time() - t0, 2)}
    g.fn_ids = fn_ids
    g.imported, g.defs = imported, D
    return g


# ---- review: what changed, and what it can break ----------------------------------------------

def pick_base(root):
    if git(root, "status", "--porcelain").strip():
        return "HEAD"
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if git(root, "rev-parse", "--verify", "-q", ref, may_fail=True).strip():
            mb = git(root, "merge-base", "HEAD", ref, may_fail=True).strip()
            if mb and mb != git(root, "rev-parse", "HEAD").strip():
                return mb
    return "HEAD~1" if git(root, "rev-parse", "--verify", "-q", "HEAD~1", may_fail=True).strip() else None


def blob(root, spec):
    """A committed file's bytes, or None if there is none."""
    r = subprocess.run(["git", "-C", root, "show", spec], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def _show(root, spec):
    data = blob(root, spec)
    return None if data is None else decode(data, spec.split(":", 1)[-1])


def matcher(a, b):
    """How two lists of lines line up. Exact, unless lines that repeat thousands of times would make that take minutes."""
    n = collections.Counter(b)
    return difflib.SequenceMatcher(None, a, b, autojunk=sum(n[x] for x in a) > 5_000_000)


def _changed_lines(base, head):
    """Head line numbers that are new or changed, and head line numbers next to which base lines were removed."""
    bl, hl = (base or "").splitlines(), (head or "").splitlines()
    added, near_removed = set(), set()
    for op, i1, i2, j1, j2 in matcher(bl, hl).get_opcodes():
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


def _module_consts(text, funcs):
    """{name: statement text} for module-level `NAME = ...` assignments in Python source, outside every function."""
    rows = (text or "").splitlines()
    inside = set()
    for f in funcs:
        inside.update(range(f["start"], f["end"] + 1))
    out, i = {}, 0
    while i < len(rows):
        m = re.match(r"([A-Za-z_]\w*)\s*(?::[^=]+)?=(?!=)", rows[i])
        if m and (i + 1) not in inside:
            j = i + 1
            while j < len(rows) and (not rows[j].strip() or rows[j][:1] in " \t)]}") and (j + 1) not in inside:
                j += 1
            out[m.group(1)] = "\n".join(rows[i:j]).rstrip()
            i = j
        else:
            i += 1
    return out


TEST_REACH_DEPTH = 8


def review(g, base):
    root = g.root
    changes = []
    seen = set()
    for st, old, new in changed(root, base):
        if new in seen:
            continue
        seen.add(new)
        if st != "D" and why_unread(root, new):
            g.unread.append(new)
        if not L.language_of(new) or any(s in SKIP_DIRS for s in new.split("/")[:-1]):
            continue
        head = None if st == "D" else read_text(os.path.join(root, new))
        base_txt = None if st == "A" else _show(root, "%s:%s" % (base, old))
        if head is None and st != "D" or base_txt is None and st != "A":  # not deleted, not new: unreadable
            if new not in g.unread:
                g.unread.append(new)
            continue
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
            node["delta"] = [len(added), len(matcher((base_txt or "").splitlines(), (head or "").splitlines()).get_opcodes())]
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
            if not same_code(btext, htext, path):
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
        # A changed module-level constant (a regex, a table) changes every function in the file that reads it.
        if st == "M" and path.endswith(".py"):
            bc = _module_consts(base_txt, base_info["funcs"])
            hc = _module_consts(head, list(head_funcs.values()))
            moved = sorted(k for k in set(bc) | set(hc)
                           if not same_code(bc.get(k, ""), hc.get(k, ""), path))
            readers = {}
            for qual, f in head_funcs.items():
                nid = g.fn_ids.get((path, qual))
                if nid is None or nid in changed_fns or g.nodes[nid].get("test"):
                    continue
                htext = "\n".join(head_lines[f["start"] - 1:f["end"]])
                for k in moved:
                    if re.search(r"\b%s\b" % re.escape(k), htext):
                        readers.setdefault(k, []).append(qual)
            moved = [k for k in moved if len(readers.get(k, [])) <= 5]  # a constant read everywhere: too broad to run
            for qual, f in head_funcs.items():
                nid = g.fn_ids.get((path, qual))
                if nid is None or nid in changed_fns or g.nodes[nid].get("test"):
                    continue
                used = [k for k in moved if qual in readers.get(k, [])]
                if used:
                    g.nodes[nid]["status"] = "M"
                    g.nodes[nid]["via"] = used
                    g.nodes[nid]["diff"] = ["# `%s` reads module-level %s, which this change edits:" % (
                        qual, ", ".join("`%s`" % k for k in used))] + sum(
                        (_fn_diff(bc.get(k, ""), hc.get(k, ""), k) for k in used), [])
                    changed_fns.append(nid)

    # impact: who calls the changed functions (2 hops), and which tests reach them
    callers = {}
    for (a, b) in g.edges:
        callers.setdefault(b, set()).add(a)
    impact = {}
    for nid in changed_fns:
        frontier, seen_c, hops = {nid}, {nid}, {}
        for depth in range(1, TEST_REACH_DEPTH + 1):  # library tests reach internals through many layers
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


def _call_sites(g, caller_id, callee_id):
    """Line numbers in the caller where it calls the callee: the calls that were linked, not every same-named call."""
    if (caller_id, callee_id) in g.sites:
        return sorted(set(g.sites[(caller_id, callee_id)]))
    c, t = g.nodes[caller_id], g.nodes[callee_id]
    info = g.files.get(c.get("path"))
    if not info:
        return []
    f = next((f for f in info["funcs"] if f["qual"] == c.get("qual")), None)
    want = t.get("name")
    return sorted({ln for callee, ln in (f["calls"] if f else []) if _callee_name(callee)[0] == want})


_LINES = {}


def _lines(root, path):
    """A file's lines, re-read when the file changes."""
    full = os.path.join(root, path)
    try:
        st = os.stat(full)
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return []
    hit = _LINES.get(full)
    if hit is None or hit[0] != stamp:
        if len(_LINES) > 2000:
            _LINES.clear()
        hit = _LINES[full] = (stamp, (read_text(full) or "").splitlines())
    return hit[1]


def _where(g, nid):
    n = g.nodes[nid]
    return "%s::%s" % (n.get("path"), n.get("qual") or n["name"])


def context_pack(g, rv, budget=8000):
    """The smallest text an AI reviewer needs for this change: each changed function's diff, the exact lines
    that call it (in any file), and the tests that reach it, most risky first, within a token budget
    (estimated as characters / 4). Returns (text, stats)."""
    root = g.root
    changed = [i for i in (rv or {}).get("changedFns", []) if not g.nodes[i].get("test")]
    risk = lambda i: (len(g.nodes[i].get("findings") or []) * 100 +  # noqa: E731
                      (10 if g.nodes[i].get("status") != "D" and not g.nodes[i].get("reachedBy") else 0) +
                      len(g.nodes[i].get("callers") or []))
    changed.sort(key=risk, reverse=True)
    changed_files = {g.nodes[i]["path"] for i in rv.get("changedFns", [])} if rv else set()
    out = ["# Change under review: %s" % rv["baseLabel"],
           "%d functions changed in %d files. Callers and tests below come from Witness's call graph, not guesses."
           % (len(changed), rv["files"]), ""]
    used, shown, outside = 0, 0, 0
    for i in changed:
        n = g.nodes[i]
        part = ["## %s (%s)" % (_where(g, i), {"A": "new", "M": "changed", "D": "deleted"}[n["status"]])]
        tests = n.get("reachedBy") or []
        part.append("Tests that reach it: " + (", ".join(_where(g, t) for t in tests[:8]) +
                                               (" and %d more" % (len(tests) - 8) if len(tests) > 8 else "")
                                               if tests else "NONE"))
        for f in n.get("findings") or []:
            part.append("Witness warning, line %s: %s" % (f["line"], f["text"]))
        if n.get("diff"):
            part += ["```diff"] + n["diff"][:80] + ["```"]
        callers = n.get("callers") or []
        if callers:
            part.append("Called from:")
        for c in callers[:12]:
            cn = g.nodes[c]
            far = cn.get("path") not in changed_files
            outside += far
            lines = _lines(root, cn["path"])
            for ln in _call_sites(g, c, i)[:2]:
                part.append("- %s:%d%s  `%s`" % (cn["path"], ln, " (file not in the diff)" if far else "",
                                                 lines[ln - 1].strip()[:160] if ln <= len(lines) else ""))
        if len(callers) > 12:
            part.append("- … and %d more callers" % (len(callers) - 12))
        text = "\n".join(part) + "\n"
        cost = len(text) // 4
        if used + cost > budget and shown:
            rest = len(changed) - shown
            out.append("(%d more changed functions left out to stay within %d tokens: %s)" % (
                rest, budget, ", ".join(g.nodes[j]["name"] for j in changed[shown:shown + 30])))
            break
        out.append(text)
        used += cost
        shown += 1
    text = "\n".join(out)
    return text, {"tokens": len(text) // 4, "functions": len(changed), "shown": shown,
                  "callersOutsideDiff": outside}


def rebinds(lines, name, moved=False):
    """Whether these lines give the name a meaning of their own: a function, a value, or a parameter."""
    n = re.escape(name)
    own = re.compile(r"\b(def|function|class|const|let|var)\s+%s\b|^\s*%s\s*(:[^=]+)?=(?!=)|\blambda\b[^:]*\b%s\b[^:]*:|"
                     r"\([^()]*\b%s\b[^()]*\)\s*=>|\b%s\s*=>" % ((n,) * 5))
    # `total=total(x),` in a call and `total = lib.total(x)` use the name: they don't give the file another one
    uses = re.compile(r"^\s*((const|let|var)\s+)?%s\s*=(?!=)(?!.*\bfunction\s+%s\b)(.*\b%s\b|.*,\s*$)" % (n, n, n))
    return any(name in x and own.search(x) and (moved or not uses.search(x)) for x in lines)


def impact(g, target, hops=3):
    """What depends on a file or function: callers up to `hops` away (with call lines) and the tests that reach it."""
    path, _, qual = target.partition(":")
    qual = qual.lstrip(":")
    hits = [n["id"] for n in g.nodes if n["kind"] in ("fn", "class", "file") and
            ((n.get("path") == path and (not qual or n.get("qual") == qual or (n["kind"] == "file" and not qual)))
             or (not qual and n.get("qual") == path))]
    if not hits:
        return None
    callers = {}
    for (a, b) in g.edges:
        callers.setdefault(b, set()).add(a)
    kids = {}
    for n in g.nodes:
        if n.get("parent") is not None:
            kids.setdefault(n["parent"], []).append(n["id"])
    start = set()
    for h in hits:  # a file means everything defined in it
        stack = [h]
        while stack:
            x = stack.pop()
            start.add(x)
            stack += kids.get(x, [])
    seen, frontier, levels = set(start), set(start), []
    tests = set()
    for depth in range(1, 7):
        nxt = set()
        for x in frontier:
            for c in callers.get(x, ()):
                if c not in seen:
                    seen.add(c)
                    nxt.add(c)
        if depth <= hops:
            levels.append(sorted(nxt, key=lambda i: _where(g, i)))
        tests |= {c for c in nxt if g.nodes[c].get("test")}
        frontier = nxt
    outside = sorted({(g.nodes[f]["path"], ln) for t in start for f, ln in g.outside.get(t, ()) if f not in start})
    return {"targets": hits, "levels": levels, "tests": sorted(tests, key=lambda i: _where(g, i)), "start": start, "outside": outside}


def render_impact(g, r, target):
    lines = ["What depends on %s" % target]
    for d, lvl in enumerate(r["levels"], 1):
        code = [i for i in lvl if not g.nodes[i].get("test")]
        more = [x for x in r["outside"] if d == 1 and not L.is_test_path(x[0])]
        lines.append("\n%s (%d):" % ("Direct callers" if d == 1 else "%d calls away" % d, len(code) + len(more)))
        lines += ["  %s:%d (outside any function in the map)" % x for x in more[:40]]
        for i in code[:40]:
            sites = [ln for t in r["start"] for ln in _call_sites(g, i, t)][:1] if d == 1 else []
            lines.append("  %s%s" % (_where(g, i), ":%d" % sites[0] if sites else ""))
        if max(len(code), len(more)) > 40:
            lines.append("  … and %d more" % (max(0, len(code) - 40) + max(0, len(more) - 40)))
    loose = [x for x in r["outside"] if L.is_test_path(x[0])]
    lines.append("\nTests that reach it (%d):" % (len(r["tests"]) + len(loose)))
    lines += ["  " + _where(g, i) for i in r["tests"][:30]] + ["  %s:%d (outside any test function)" % x for x in loose[:10]]
    if not r["tests"] and not loose:
        lines.append("  none found (a call made through a table of cases, a fixture or a string can be missed)")
    return "\n".join(lines) + "\n"


def _ref_label(root, base):
    if base == "HEAD":
        return "your uncommitted changes vs the last commit"
    if not re.fullmatch(r"[0-9a-f]{7,40}", base):
        return "this branch vs %s" % base
    for ref in ("main", "master", "origin/main", "origin/master"):
        if git(root, "merge-base", "HEAD", ref, may_fail=True).strip() == base:
            return "this branch vs %s" % ref
    return "the working copy vs %s" % git(root, "rev-parse", "--short", base).strip()


def attach_findings(g, base):
    """Witness review findings on the changed code, placed on the function (or file) they are in."""
    from . import __main__ as M
    import contextlib
    import io
    import tempfile
    buf = io.StringIO()
    try:
        with tempfile.TemporaryDirectory(prefix="witness-codemap-") as tmp, contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            r = M.main(["--repo", g.root, "--base", base, "--session", "none", "--out", os.path.join(tmp, "review.json"), "--fail-on", "none",
                        "--no-run"])  # the static findings only: the behaviour check is the caller's job
    except SystemExit as e:  # never "no findings": the caller says this part of the review is missing
        raise RuntimeError("the exact checks stopped: %s" % e)
    n, g.unmapped = 0, []  # unmapped: findings in files the map has no node for (YAML, a .env)
    for f in r.get("findings", []):
        path, line = f.get("file") or f.get("path"), f.get("line") or 1
        found = {"severity": f.get("severity"), "text": B.short(f.get("text") or "", 400), "line": line,
                 "detector": f.get("detector"), "allowed": f.get("allowed")}
        fid = g.by_key.get(("file", path, ""))
        if fid is None:
            if path:
                g.unmapped.append((path, found))
            continue
        target = fid
        best = None
        for nd in g.nodes:
            if nd.get("path") == path and nd["kind"] == "fn" and nd.get("line", 0) <= line <= nd.get("end", 0):
                if best is None or nd["loc"] < best["loc"]:
                    best = nd
        if best is not None:
            target = best["id"]
        g.nodes[target].setdefault("findings", []).append(found)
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
    h.update(git(root, "rev-parse", "HEAD", may_fail=True).encode())
    try:
        h.update(str(os.stat(os.path.join(os.path.dirname(os.path.abspath(__file__)), "codemap.html")).st_mtime_ns).encode())
    except OSError:
        pass
    return h.hexdigest()


def make(root, base=None, review_mode=True, findings=True, embed=True, design=True):
    g = build(root)
    rv = None
    des = None
    if design:
        from . import design as DZ
        try:
            des = DZ.analyze(g)
        except Exception as ex:  # noqa: BLE001 - the design view is optional and the error is printed
            print("design view skipped: %s" % ex, file=sys.stderr)
    if review_mode:
        b = base or pick_base(root)
        if b:
            rv = review(g, b)
            if findings and rv["files"]:
                rv["findings"] = attach_findings(g, b)
    data = to_json(g, rv, embed)
    if des:
        data["design"] = des
    return data


KIND_CODE = {"dir": "d", "file": "f", "class": "c", "fn": "m"}


def compact(data, live):
    """The page's copy of the map: no repeated paths (children inherit their file's), no qual when it equals the
    name, kinds as one letter, no ids (the index is the id). In live mode, code is fetched when it is opened,
    so only changed files' code is embedded."""
    nodes = data["nodes"]
    out = []
    for n in nodes:
        d = {k: v for k, v in n.items() if k not in ("id", "sig")}
        d["kind"] = KIND_CODE[n["kind"]]
        p = n.get("parent")
        if n["kind"] in ("fn", "class") and p is not None and nodes[p].get("path") == n.get("path"):
            d.pop("path", None)
        if d.get("qual") == n.get("name"):
            d.pop("qual")
        out.append(d)
    page = dict(data, nodes=out)
    if live and data.get("sources"):
        changed = {n.get("path") for n in nodes if n.get("status")}
        page["sources"] = {p: t for p, t in data["sources"].items() if p in changed}
    return page


def render_html(data, live=False):
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "codemap.html")) as fh:
        page = fh.read()
    # escape every "<" (and the JS line separators) so code like "<!--" or "<script" in the data cannot
    # change how the browser parses the page
    blob = json.dumps(compact(data, live), separators=(",", ":")).replace("<", "\\u003c") \
        .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return page.replace("/*__DATA__*/null", blob).replace("/*__LIVE__*/false", "true" if live else "false")


def serve(root, port, base, review_mode=True):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    cache = {}

    def page():
        s = stamp(root)
        if cache.get("stamp") != s:
            d = make(root, base, review_mode)
            d["stamp"] = s
            cache.update(stamp=s, data=d, html=render_html(d, live=True),
                         files={n["path"] for n in d["nodes"] if n["kind"] == "file"})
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
        n = cache["data"]["nodes"][nid]
        srcs = cache["data"].setdefault("sources", {})
        if n.get("path") and n["path"] not in srcs and n["path"] in cache.get("files", ()):  # not embedded: read it
            srcs[n["path"]] = read_text(os.path.join(root, n["path"])) or ""
        if q.get("mode", [""])[0] == "lines":
            return X.explain_lines(root, cache["data"], nid, refresh)
        prompt = X.prompt_for(cache["data"], nid, q.get("mode", ["auto"])[0])
        return X.ask(root, prompt, refresh=refresh, saved_only=q.get("saved", ["0"])[0] == "1")

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            # another site can point its own name at 127.0.0.1 and read the code from a browser: only our own names
            if re.sub(r":\d+$", "", self.headers.get("Host") or "") not in ("localhost", "127.0.0.1", "[::1]"):
                self.send_error(403)
                return
            if self.path.startswith("/stamp"):
                body, ctype = stamp(root).encode(), "text/plain"
            elif self.path.startswith("/src?"):
                from urllib.parse import parse_qs
                p = parse_qs(self.path.split("?", 1)[1]).get("p", [""])[0]
                if "data" not in cache:
                    page()
                src = cache["data"].get("sources", {}).get(p)
                if src is None and p in cache.get("files", ()):  # only files the map lists, never arbitrary paths
                    src = read_text(os.path.join(root, p))
                if src is None:
                    self.send_error(404)
                    return
                body, ctype = src.encode(), "text/plain; charset=utf-8"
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
    r = git(start, "rev-parse", "--show-toplevel", may_fail=True).strip()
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
    ap.add_argument("--context", action="store_true",
                    help="print the context an AI reviewer needs for the change (diffs, call sites, tests)")
    ap.add_argument("--budget", type=int, default=8000, help="token budget for --context (default 8000)")
    ap.add_argument("--impact", metavar="FILE[:FUNCTION]", help="print what depends on a file or function")
    a = ap.parse_args(argv)
    root = os.path.abspath(a.repo or repo_root(os.getcwd()))
    if a.impact:
        g = build(root)
        r = impact(g, a.impact)
        if r is None:
            sys.exit("No file or function matches %s (use path/to/file.py or path/to/file.py:Class.method)" % a.impact)
        sys.stdout.write(render_impact(g, r, a.impact))
        return
    if a.base and not git(root, "rev-parse", "--verify", "-q", a.base + "^{commit}", may_fail=True).strip():
        sys.exit("witness: --base %s is not a commit in %s" % (a.base, root))
    if a.context:
        g = build(root)
        b = a.base or pick_base(root)
        rv = review(g, b) if b else None
        if not rv or not rv["files"]:
            print("No change to review.")
            return
        rv["findings"] = attach_findings(g, b)
        text, st = context_pack(g, rv, a.budget)
        print(text)
        print("\n(%d tokens; %d call sites outside the changed files)" % (st["tokens"], st["callersOutsideDiff"]),
              file=sys.stderr)
        return
    if a.serve is not None or (a.html is None and a.json is None):
        serve(root, a.serve or 8771, a.base, not a.no_review)
        return
    from .detectors import hide_all
    d = hide_all(make(root, a.base, not a.no_review, not a.no_findings, embed=a.html is not None))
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

def call_lines(root, path, ln):
    """The lines a call starting at ln spans, up to its closing parenthesis: an argument added on the call's third line
    updates the call as much as one added on its first."""
    lines = _lines(root, path)
    out, depth = set(), 0
    for k in range(ln - 1, min(len(lines), ln + 40)):
        out.add(k + 1)
        t = re.sub(r"(\"(\\.|[^\"\\])*\"|'(\\.|[^'\\])*')", "", lines[k])
        depth += t.count("(") - t.count(")")
        if depth <= 0 and k >= ln - 1 and "(" in "".join(lines[ln - 1:k + 1]):
            break
    return out


def added_lines(root, base, path):
    """Line numbers of the working copy that this change added or rewrote, against base."""
    out, new = set(), 0
    for ln in file_diff(root, base, path, 0).splitlines():
        m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", ln)
        if m:
            new = int(m.group(1))
            continue
        if ln.startswith("+") and not ln.startswith("+++"):
            out.add(new)
            new += 1
    return out


def stale_calls(g, root, base, i, changed_files, added=None):
    """Calls to function i the change left as they were: [(caller id, line)]. One rule for every command: a call is
    stale unless its own lines were edited, even in a file the change touched (an agent often fixes some calls in a
    file and misses others)."""
    added = added or (lambda p: added_lines(root, base, p))
    return [(c, ln) for c, ln in [(c, ln) for c in g.nodes[i].get("callers") or [] if c != i
                                  for ln in _call_sites(g, c, i)[:2]] + g.outside.get(i, [])
            if g.nodes[c]["path"] not in changed_files or not call_lines(root, g.nodes[c]["path"], ln) & added(
                g.nodes[c]["path"])]


C_COMMENTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".go", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs",
              ".kt", ".kts", ".swift", ".rs", ".scala", ".php", ".dart"}


# What ends a line for the language but not for a plain reader, or makes a comment more than a comment: a pull request can hide code
# behind one, so with any of these in a file nothing in it counts as "only a comment".
NOT_PLAIN = re.compile(r"\r(?!\n)|[\v\x85\u2028\u2029]|\\u+000[aAdD]")
PYTHON_COOKIE = re.compile(r"(?m)\A(?:.*\n)?[ \t\f]*#.*?coding[:=][ \t]*(?!utf-?8\b)[-\w.]+", re.I)
ACTIVE_COMMENT = re.compile(r"^//(go:|export |\s*\+build)|@jsx|\?>|<!--|-->|\\$")


def same_code(a, b, path):
    """Whether two versions differ only in comments and in space that means nothing, as the language's own parser reads
    them. A line break counts outside Python (`return` on a line of its own in JavaScript). In doubt they differ."""
    if a == b:
        return True
    if NOT_PLAIN.search(a) or NOT_PLAIN.search(b):
        return False
    if path.endswith(".py"):
        if PYTHON_COOKIE.search(a) or PYTHON_COOKIE.search(b):
            return False
        try:
            return ast.dump(ast.parse(textwrap.dedent(a))) == ast.dump(ast.parse(textwrap.dedent(b)))
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return False
    a, b = _code_lines(a, path), _code_lines(b, path)
    return a is not None and a == b


def _code_lines(text, path):
    """text's lines without its comments, or None when it can't be told which parts are comments."""
    lang = L.language_of(path)
    parser = L.parser_for(lang) if lang else None
    if parser is None or os.path.splitext(path)[1].lower() not in C_COMMENTS or lang == "go" and re.search(r'import\s+"C"', text):  # there a comment is C code
        return None
    for before, after in (("", ""), ("class A {\n", "\n}")):  # a method by itself parses only inside a class
        raw = (before + text + after).encode("utf-8", "replace")
        root = parser.parse(raw).root_node
        if not root.has_error:
            break
    else:
        return None
    out, at, todo = [], 0, [root]
    while todo:
        n = todo.pop()
        if "comment" in n.type:
            said = raw[n.start_byte:n.end_byte].decode("utf-8", "replace").rstrip("\r\n")
            if ACTIVE_COMMENT.search(said):
                return None
            out.append(raw[at:n.start_byte])
            at = n.end_byte
            if raw[n.end_byte - 1:n.end_byte] == b"\n" or "\n" in said:  # a comment over two lines ends the line too
                out.append(b"\n")
        else:
            todo += reversed(n.children)
    return [x for x in (ln.strip() for ln in b"".join(out + [raw[at:]]).split(b"\n")) if x]


def _sans_comments(text, path):
    """Code without its comments, so an edit to a comment alone doesn't make a function "changed" (it used to: every
    comment fix raised cards and stopped the agent). Python keeps docstrings: doctests can run them."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".py":
        try:
            toks = tokenize.generate_tokens(io.StringIO(textwrap.dedent(text)).readline)
            return " ".join(t.string for t in toks if t.type not in (tokenize.COMMENT, tokenize.NL))
        except (tokenize.TokenError, IndentationError, SyntaxError):
            return text
    if ext not in C_COMMENTS:
        return text
    out, i, n, quote = [], 0, len(text), None
    while i < n:
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
            out.append(ch)
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)

