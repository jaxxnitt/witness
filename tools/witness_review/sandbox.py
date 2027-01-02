"""Operating-system isolation for running changed code (the behaviour check runs code an agent just wrote).

What the code gets:
- no network;
- file writes only in the temporary folder;
- reads: on Linux only the system folders Python needs, the repository being reviewed, Witness itself and the Python
  installation running the code, with its own process namespace and /proc (other processes' environments are out of
  reach); on macOS nothing under your home folder except those (a virtualenv and the interpreter it was made from,
  which pyenv, conda or pipx keep under your home folder), but files outside home stay readable there;
- an environment built from an allowlist (`env()`): PATH, locale, temporary-folder and Python settings, with HOME
  pointed at an empty temporary folder. Tokens and keys in your shell or CI job are not passed on; WITNESS_PASS_ENV
  (comma-separated names) passes extra variables a test suite needs.

With WITNESS_CONTAINER_IMAGE set (and docker or podman installed), code runs in a container instead: no network,
your user rather than root, no added privileges, the repository read-only and its .git folder hidden. Otherwise macOS
uses sandbox-exec, which can't hide other programs' environments from the code, so on macOS Witness doesn't run code
from other people's commits or in CI unless told to (see SECURITY.md); Linux uses bubblewrap (bwrap) when it is
installed and allowed to create namespaces (default Ubuntu 24.04 and GitHub runners usually refuse, so expect the
fallback there), hiding git and other credential files. The fallback, or WITNESS_SANDBOX=off, is an in-process guard
that replaces open, os and socket functions, which code can get around; `kind()` says which.
"""
import errno
import functools
import glob
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PASS = ("PATH", "LANG", "LANGUAGE", "TZ", "TERM", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "VIRTUAL_ENV",
        "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8",
        "DJANGO_SETTINGS_MODULE", "WITNESS_IMPORTS",
        "WITNESS_REPLAY_TESTS_FROM")


@functools.lru_cache(maxsize=1)
def scratch():
    """This run's private folder: the only place executed code may write (its TMPDIR and HOME live here). Shared
    temporary folders (/tmp, other programs' files in the user's temp folder) are not writable."""
    import atexit
    d = os.path.realpath(tempfile.mkdtemp(prefix="tmp"))
    for sub in ("tmp", "home"):
        os.makedirs(os.path.join(d, sub))
    atexit.register(shutil.rmtree, d, True)
    atexit.register(sweep, d)
    return d


def sweep(folder):
    """End every process whose command names this private folder: code under review can leave its run's group and stay."""
    import signal
    try:
        said = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, errors="replace", timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return
    for pid, _, args in (x.strip().partition(" ") for x in said.splitlines()):
        if folder in args and int(pid) != os.getpid():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError:
                pass


def imports(root, base):
    """From here on, each run imports the repository's own packages from the copy it runs in, not the ones installed in
    the environment: with `pip install ./libs/price` or -e, the old version's run would import this change's code."""
    from . import codemap as C
    files = [p for p in C.names(root, "ls-files", "--cached", "--others", "--exclude-standard", "*.py") if not C.INSTALLED.search(p)]
    here = [p for p in dict.fromkeys(x for row in C.changed(root, base) for x in row[1:]) if p.endswith(".py") and not C.INSTALLED.search(p)]
    first = {C.import_root(root, os.path.dirname(p)) for p in here}
    # a package's folder only (scripts/json.py must not hide json); unchanged ones last, for those that are not installed
    last = {C.import_root(root, os.path.dirname(p)) for p in files if p.endswith("/__init__.py")} - first
    os.environ["WITNESS_IMPORTS"] = json.dumps({"first": sorted(first - {""}), "last": sorted(last - {""}),
                                                "changed": sorted({C.module_name(root, p) for p in here})})


# the start of every script that runs the repository's Python: its folders on the path, and outside(): the changed modules
# that were loaded from somewhere else all the same, so the run says nothing about the version it was meant to run
IMPORTS = r'''
import sys as _sys
if _sys.platform == "darwin":  # code that crashes Python itself ends its run, without a "Python quit unexpectedly" window
    try:
        import ctypes as _ct
        _c = _ct.CDLL(None)
        _c.signal.argtypes = [_ct.c_int, _ct.c_void_p]
        _c.signal(6, _ct.cast(_c._exit, _ct.c_void_p))
    except Exception:
        pass
_had = set(_sys.modules)
import json as _json, os as _os
_at = _os.path.realpath(_os.getcwd())
_imp = _json.loads(_os.environ.pop("WITNESS_IMPORTS", "") or "{}")
_sys.path[:0] = [_os.getcwd()] + [_os.path.join(_os.getcwd(), p) for p in ["src"] + _imp.get("first", [])]
_sys.path += [_os.path.join(_os.getcwd(), p) for p in _imp.get("last", [])]
def outside(names=None):
    for n in set(names or _imp.get("changed", [])) - _had:  # a pytest.py here never replaces the pytest that runs
        f = _os.path.realpath(getattr(_sys.modules.get(n), "__file__", None) or _os.path.join(_at, "x"))
        if not f.startswith(_at + _os.sep):
            return "ImportError: witness: this version can't be run apart: %s is loaded from %s" % (n, f)
'''
APART = "witness: this version can't be run apart"

ALSO = {}  # a copy's folder -> what a run there may read besides it (see replay.head_copy)


class OutOfTime(BaseException):
    """The review's time is up. Not an Exception: only who can go on without the run catches it."""


UNTIL = [0]  # when the runs that go on now must be over (time.time()), 0 for no limit


OWN = threading.local()  # .until: the same for the runs of one thread that goes on beside the others


def left(seconds):
    """What a run or a question may take of `seconds`, with the time this review has left."""
    until = getattr(OWN, "until", 0) or UNTIL[0]
    now = until and until - time.time()
    if until and now < 1:
        raise OutOfTime()
    return min(seconds, now) if until else seconds


class Box:
    """One run of code under review. `inp` holds Witness's own files for it (the code can read, not write, them), `out`
    is the only folder it can write (its HOME and temporary folder too), and no other run sees either."""

    def __init__(self, files=None):
        self.top = tempfile.mkdtemp(prefix="run", dir=scratch())
        self.inp, self.out = os.path.join(self.top, "in"), os.path.join(self.top, "out")
        os.makedirs(self.inp)
        os.makedirs(self.out)
        for name, text in (files or {}).items():
            with open(os.path.join(self.inp, name), "w") as fh:
                fh.write(text)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        shutil.rmtree(self.top, ignore_errors=True)

    def run(self, cmd, cwd, timeout, read=(), extra=None, node=False, over=()):
        """(exit code, or None when it was stopped after `timeout` seconds; stdout; stderr). `over`: [(folder, where it stands, writable)]
        for runners.py: the run's own copy of the project, in its place (bubblewrap only)."""
        if WINDOWS:
            raise RuntimeError(WINDOWS)
        limit = left(timeout)
        e = env(extra, self.out)
        name = "witness-" + os.path.basename(self.top)
        logs = [open(os.path.join(self.top, x), "w+", encoding="utf-8", errors="replace") for x in ("stdout", "stderr")]
        p = None
        try:
            # its own session (no terminal to read keys from or write to), output to files (a child left running can't
            # hold a pipe open, and the file-size limit applies)
            p = subprocess.Popen(wrap(cmd, [cwd, self.inp] + ALSO.get(cwd, []) + list(read), cwd, node, self.out, name, over), cwd=cwd, env=e,
                                 stdin=subprocess.DEVNULL, stdout=logs[0], stderr=logs[1], start_new_session=True)
            try:
                code = p.wait(limit)
            except subprocess.TimeoutExpired:
                if limit < timeout:  # it says nothing about the code: Witness's own time was up
                    raise OutOfTime()
                code = None
            text = []
            for fh in logs:
                fh.seek(0)
                text.append(self.said(fh.read(MAX_OUTPUT)))
            return code, text[0], text[1]
        finally:
            if p:
                _stop(p, name)
            for fh in logs:
                fh.close()

    def took(self, name):
        """What the run wrote to out/name, or None (see tree.take)."""
        from .tree import take
        text = take(self.out, name)
        return text if text is None else self.said(text)

    def said(self, text):
        return unrun(text, {"TMPDIR": self.out})


MAX_OUTPUT = 32 << 20


def _stop(p, name):
    """End the run and whatever it started (killing `docker run` alone leaves its container running)."""
    import signal
    if p.poll() is None and kind() == "container":
        subprocess.run([_container_cli(), "rm", "-f", name], capture_output=True)
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    p.wait()


# there is no sandbox for Windows, so no code runs there, whatever is set
WINDOWS = "Witness runs no code on Windows: review in GitHub's Linux workflow or in WSL to have bugs shown by running them" if os.name == "nt" else ""


def kind():
    if WINDOWS or os.environ.get("WITNESS_SANDBOX", "").lower() in ("off", "0", "no"):
        return "guard"
    if os.environ.get("WITNESS_CONTAINER_IMAGE") and _container_cli():
        return "container"  # a Linux container with no network: other processes' environments are out of reach
    k = _detect()
    if k == "sandbox-exec" and not os.environ.get("GITHUB_ACTIONS"):
        _mac_notice()
    if k == "sandbox-exec" and os.environ.get("GITHUB_ACTIONS") and not os.environ.get("WITNESS_ALLOW_MACOS_RUN"):
        # macOS's sandbox can't hide other processes' environments (the CI step holds the API key): on a macOS
        # runner the pull request's code isn't run unless WITNESS_ALLOW_MACOS_RUN is set. Linux runners are safe.
        k = "guard"
    if k == "guard" and os.environ.get("WITNESS_REQUIRE_OS_SANDBOX"):
        raise RuntimeError("witness: WITNESS_REQUIRE_OS_SANDBOX is set but no OS sandbox works here")
    return k


@functools.lru_cache(maxsize=1)
def _mac_notice():
    """Said once per machine (a marker in Witness's cache folder): repeated on every run it becomes noise."""
    from .codemap import _cache_dir
    mark = os.path.join(os.path.dirname(_cache_dir()), "macos-notice-shown")
    if os.path.exists(mark):
        return
    try:
        os.makedirs(os.path.dirname(mark), exist_ok=True)
        open(mark, "w").close()
    except OSError:
        pass
    print("witness: running this change's code on macOS: sandboxed from the network and your files, but like running "
          "its tests it can see other programs' environments. For pull requests from people you don't know, run "
          "Witness in CI on Linux, or set WITNESS_CONTAINER_IMAGE to run it in a container.", file=sys.stderr)


def _tool(name):
    """The sandbox program by its full path, or None. The child's own PATH may name the repository's folders."""
    p = "/usr/bin/sandbox-exec" if name == "sandbox-exec" else shutil.which(name)
    return p if p and os.path.isabs(p) and os.path.exists(p) else None


def _container_cli():
    return _tool("docker") or _tool("podman")


# what code in the container may see from the (already filtered) environment the caller passes
_PASS = ("PYTHONDONTWRITEBYTECODE", "NODE_OPTIONS", "PYTHONHASHSEED", "PYTHONPATH", "COLUMNS", "LANG", "LC_ALL", "TZ", "CI",
         "TMPDIR", "TEMP", "TMP", "COVERAGE_FILE", "PYTHONNOUSERSITE",
         "WITNESS_REPLAY_TESTS_FROM", "WITNESS_IMPORTS",
         "WITNESS_REC_HASHES", "WITNESS_IN_BEHAVIOUR_CHECK")


# files that hold tokens, whatever sandbox runs the code: these names anywhere, and these in any .git folder (CI keeps its
# job token in one)
CREDENTIALS = (".git-credentials", ".netrc", ".pypirc")
GIT_CONFIG = ("config", "config.worktree", "credentials")
# and what sign-in steps and package tools leave in a checkout. Only where git doesn't have the file as it is (local_secrets): a
# committed settings.xml is the project's, and its changes are reviewed
LEFT_BEHIND = re.compile(
    r"(?i)/(gha-creds-[^/]*\.json|application_default_credentials\.json|client_secret[^/]*\.json|\.docker/[^/]+|\.aws/.+|\.azure/.+|"
    r"\.config/(gcloud|gh)/.+|\.yarnrc(\.yml)?|auth\.(json|toml)|nuget\.config|settings(-security)?\.xml|pip\.(conf|ini)|_netrc|"
    r"credentials\.toml|\.bundle/config|\.terraformrc|[^/]+\.tfrc(\.json)?|\.vault-token|\.s3cfg|\.boto|\.my\.cnf|\.databrickscfg|"
    r"[^/]+\.keytab|config/local\.(ya?ml|json|toml))$")


LOGINS = re.compile(r"(conf/)?settings(-security)?\.xml|credentials(\.toml|\.json)?|auth\.json|\.env|\.npmrc|\.netrc|gradle\.properties|NuGet\.Config", re.I)


def _folders(top):
    """os.walk without what is in .git, and of a folder of installed packages only its own files (`.venv/pip.conf`,
    `node_modules/.npmrc`, Bundler's and Composer's folders too): a package's files came from a registry, and code needs some of them (certifi's cacert.pem)."""
    for d, dirs, names in os.walk(top):
        yield d, dirs, names
        own, name = ".git" in dirs + names, os.path.basename(d)
        # a real environment (conda's has no pyvenv.cfg), not the project's own code in a folder called venv
        env = name in (".venv", "venv") and ("pyvenv.cfg" in names or "conda-meta" in dirs) and not own
        packages = name in ("node_modules", "site-packages") or name == "vendor" and "autoload.php" in names and "composer" in dirs and not _in_git(d, "autoload.php")
        gems = ("gems", "specifications", "extensions", "cache") if re.search(r"/ruby/[\d.]+$", d) else ()  # Bundler's own folder: a change can't put one round files that are there
        for x in [x for x in dirs if (packages and name == "vendor" or x in gems) and not os.path.islink(os.path.join(d, x))]:  # of these only what never belongs to a package
            for at, ds, ns in os.walk(os.path.join(d, x)):
                yield at, ds, [n for n in ns if n in (".git", ".env", ".npmrc") + CREDENTIALS]
                ds[:] = [x for x in ds if x != ".git"]
        dirs[:] = [] if packages and not own else [x for x in dirs if x != ".git" and x not in gems and (not env or x.startswith("lib"))]


def _in_git(d, name):
    """Whether git tracks this file, or can't say: then what a change adds could make a folder look installed."""
    try:
        r = subprocess.run(["git", "-C", d, "-c", "core.fsmonitor=", "ls-files", "--", name], capture_output=True, text=True, timeout=30, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(r.returncode or r.stdout.strip())


@functools.lru_cache(maxsize=None)
def _holds_key(p):
    """Whether a file under any other name (`prod.env.old`, `notes.txt`) has a key or password written in it."""
    from . import detectors
    if BUILT.search(p) or os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > 65536:
        return False
    with open(p, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    return "\0" not in text and bool((KEY_IN_CODE if CODE.search(p) else SETS_KEY).search(text) or detectors.hide(text) != text)


CODE = re.compile(r"\.(py|pyi|[cm]?[jt]sx?|go|rb|php|rs|java|kt|cs)$")
# what a build writes and tests need, which holds no one's keys
BUILT = re.compile(r"\.(map|css|html|c|h|so|typed|po|mo|lock)$|(^|/)(__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache)/|\.egg-info/")
SETS_KEY = re.compile(r"""(?im)^\s*(?:export\s+)?["']?[\w.-]*(?:secret|token|passw|api_?key|private_?key|access_?key)[\w.-]*["']?\s*[=:]\s*["']?(?![<$])[^\s"',]{8,}""")
KEY_IN_CODE = re.compile(r"""(?im)^\s*(?:export\s+)?(?:const\s+|let\s+|var\s+)?["']?[\w.-]*(?:secret|token|passw|api_?key|private_?key|access_?key)[\w.-]*["']?\s*[=:]\s*["'](?=[^\s"']*\d)[^\s"',]{8,}["']""")


def local_secrets(top):
    """Credential files (.env, .npmrc, a private key) below top that git doesn't have as they are: someone's own, or written
    by an earlier CI step. A committed one stays: a project can need its .env.test, and anyone who sees the code sees it."""
    from . import codemap as C
    fresh = set()  # not tracked and not ignored either: code there is being written, and the change needs it
    found, repo, out, others = {}, {}, [], {}  # others: the files git doesn't track. found: the files of each repository below top (a submodule knows its own)
    for d, dirs, names in _folders(top):
        repo[d] = d if ".git" in dirs or ".git" in names or d == top else repo[os.path.dirname(d)]
        if repo[d] not in others:
            r = subprocess.run(["git", "-C", repo[d], "ls-files", "--others", "-z"], capture_output=True, env=C.git_env())
            others[repo[d]] = {os.path.join(repo[d], os.fsdecode(x)) for x in r.stdout.split(b"\0")}
            r = subprocess.run(["git", "-C", repo[d], "ls-files", "--others", "--exclude-standard", "-z"], capture_output=True, env=C.git_env())
            fresh |= {os.path.join(repo[d], os.fsdecode(x)) for x in r.stdout.split(b"\0")}
        found.setdefault(repo[d], []).extend(os.path.relpath(p, repo[d]) for p in (os.path.join(d, n) for n in names)
                                             if C.CREDENTIALS.search(p) or LEFT_BEHIND.search(p[len(top):]) or p in others[repo[d]] and not (p in fresh and CODE.search(p)) and _holds_key(p))
    for at, files in found.items():
        for part in (files[k:k + 500] for k in range(0, len(files), 500)):
            git = lambda *a: subprocess.run(["git", "-C", at, "--literal-pathspecs", *a, "-z", "--", *part], capture_output=True, env=C.git_env())
            tracked, edited = git("ls-files", "-v"), git("diff", "--name-only", "--relative", "HEAD")
            if tracked.returncode and at == top and not os.path.isfile(os.path.join(top, "pyvenv.cfg")):
                if not re.match(r"%s/(.*/)?witness-" % re.escape(os.path.realpath(tempfile.gettempdir())), top) and not top.startswith(os.path.realpath(scratch())):
                    out += [os.path.join(at, f) for f in part if LOGINS.fullmatch(f)]  # a program's own folder (~/.gem, Maven's)
                continue  # else one of Witness's copies: these were left out when it was made (tree.copy)
            names = lambda r: {os.fsdecode(x) for x in r.stdout.split(b"\0") if x}
            # "H name" is tracked; another letter says git was told not to look at what is there (skip-worktree, assume-unchanged)
            same = {x[2:] for x in names(tracked) if x.startswith("H ")} - names(edited) if not edited.returncode else set()
            out += [os.path.join(at, f) for f in part if f not in same]
    return out


# folders of installed packages, or of what a build made: tests need them
MADE = re.compile(r"(^|/)(node_modules|\.?v?env\d*|site-packages|vendor|\.bundle|dist|build|_build|libs?|out|esm?|cjs|target|bin|obj|"
                  r"_*gen(erated)?_*|packages|\.\w*cache\w*|\.[nt]ox|\.(yarn|next|nuxt|svelte-kit|output|astro))/|\.(pyd|node|wasm|jar|a|dylib|pb)$|(^|/)\.pnp\.")


@functools.lru_cache(maxsize=None)
def left_out(top):
    """What git ignores in the checkout at top: someone's notes, data, logs. The code under review may not read it, as the base branch's
    checkout never had it: a folder as a whole when it holds no code. What was installed, built or generated as code stays."""
    from . import codemap as C
    if not os.path.lexists(os.path.join(top, ".git")):
        return []
    keep, out = lambda p: MADE.search(p) or BUILT.search(p) or CODE.search(p), []
    for x in C.git(top, "ls-files", "--stage", may_fail=True).splitlines():
        if x.startswith("160000 "):  # a submodule has ignored files of its own
            out += left_out(os.path.join(top, x.split("\t", 1)[1]))
    said = subprocess.run(["git", "-C", top, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"], capture_output=True, env=C.git_env()).stdout
    for p in filter(None, map(os.fsdecode, said.split(b"\0"))):  # names as they are on the disk, odd ones too
        at, inside = os.path.join(top, p.rstrip("/")), []
        if keep(p) or os.path.islink(at):
            continue
        if p.endswith("/"):
            inside = [os.path.relpath(os.path.join(d, n), top) for d, _, names in os.walk(at) for n in names]
            for env in {m[1] for m in (re.match(r"(.*?)(pyvenv\.cfg|conda-meta/history)$", x) for x in inside) if m}:
                inside = [x for x in inside if not x.startswith(env)] + [env + "bin/"]  # an environment under a name of its own
        some = [x for x in inside if not keep(x)]
        out += [at] if len(some) == len(inside) else [os.path.join(top, x) for x in some if not os.path.islink(os.path.join(top, x))]
    return out


def _cover(at):
    """What stands in the place of the files and folders the code may not read, `at`: {where it is seen: where it is}. One that is gone by now needs nothing.
    Of a folder with many, what may be read is put back into an empty one: bwrap takes 9,000 words at most."""
    args, many = [], {}
    for to, own in at.items():
        many.setdefault(os.path.dirname(to), {})[to] = own
    for d, files in sorted(many.items()):
        own = os.path.dirname(next(iter(files.values())))
        if len(files) > 100:
            args += ["--tmpfs", d] + sum((["--ro-bind", os.path.join(own, n), os.path.join(d, n)] for n in sorted(os.listdir(own))
                                          if os.path.join(d, n) not in files and not os.path.islink(os.path.join(own, n))), []) + ["--remount-ro", d]
            continue
        for to, f in sorted(files.items()):
            args += ["--tmpfs", to] if os.path.isdir(f) else ["--ro-bind", "/dev/null", to] if os.path.lexists(f) else []
    return args


@functools.lru_cache(maxsize=None)
def _secrets(top):
    """([files below top that can hold tokens, and what git ignores there], [the .git folders]): every git config (submodules and nested clones too),
    a worktree's .git file and the credential files."""
    files, folders = [], []
    for d, dirs, names in _folders(top):
        files += [os.path.join(d, n) for n in names if n in (".git",) + CREDENTIALS]
        if ".git" in dirs:
            folders.append(os.path.join(d, ".git"))
            files += [os.path.join(x, n) for x, _, ns in os.walk(folders[-1]) for n in ns if n in GIT_CONFIG]
    files += [f for f in local_secrets(top) if f not in files]
    return list(dict.fromkeys([f for f in files if os.path.isfile(f) and not os.path.islink(f)] + left_out(top))), folders


def _mount(src, dst, write=False):
    """One --mount, as the CSV docker reads (-v splits a path at a colon)."""
    import csv
    import io
    if any(p != p.strip() or "\n" in p for p in (src, dst)):
        raise RuntimeError("witness: a container can't be given the folder %r (a space at an end, or a new line, in its "
                           "name)" % src)
    b = io.StringIO()
    csv.writer(b, lineterminator="").writerow(["type=bind", "src=" + src, "dst=" + dst] + ([] if write else ["readonly"]))
    return ["--mount", b.getvalue()]


def _container(cmd, read, cwd, out, name):
    """`docker run` with no network, no capabilities, read-only mounts of what may be read, the run's own folder
    writable, and the image's own python and node in place of this Mac's (whose binaries can't run in Linux). The
    image must hold the project's dependencies: WITNESS_CONTAINER_IMAGE, usually the team's dev or CI image.
    A list of arguments, never a line for a shell on this machine: they include names a pull request chose."""
    import shlex
    host = re.compile(r"(.*/)?((python|pypy)[\d.]*|node)")
    py = os.environ.get("WITNESS_CONTAINER_PYTHON") or "python3"  # the image's own, e.g. its virtualenv
    local = lambda a: a if not host.fullmatch(a) else "node" if a.endswith("node") else py
    if cmd[:2] == ["/bin/sh", "-c"]:  # a shell line for inside the container: swap its first word, keep the rest as it is
        first = re.match(r"\s*('[^']*'|\S+)", cmd[2])
        word = first.group(1).strip("'") if first else ""
        cmd = cmd[:2] + [shlex.quote(local(word)) + cmd[2][first.end():] if host.fullmatch(word) else cmd[2]] + list(cmd[3:])
    else:
        cmd = [local(cmd[0])] + list(cmd[1:])
    runtime = lambda p: any(os.path.exists(os.path.join(p, "bin", x)) for x in ("python3", "python", "node"))
    cwd = os.path.abspath(cwd or os.getcwd())
    ro = [p for p in safe_reads(set(read) | {os.path.dirname(os.path.abspath(__file__))})
          if not runtime(p)] + [cwd]  # this Mac's Python or node can't run in Linux: the image brings its own
    at = {}  # each folder at the path it is given by and at its real one (/tmp and /var are links on a Mac)
    for p in ro:
        for q in (os.path.abspath(p), os.path.realpath(p)):
            at[q] = os.path.realpath(p)
    empty = tempfile.mkdtemp(dir=scratch())  # mounted over every .git folder: its config can hold tokens
    mounts = sum((_mount(at[q], q) for q in sorted(at)), [])
    for q in sorted(at):
        files, folders = _secrets(at[q])
        for g in folders:
            mounts += _mount(empty, q + g[len(at[q]):])
        for c in files:
            if not c.startswith(tuple(g + os.sep for g in folders)):
                mounts += _mount(empty if os.path.isdir(c) else "/dev/null", q + c[len(at[q]):])
    args = [_container_cli(), "run", "--rm", "--init", "--name", name, "--cpus", "2", "--ulimit", "fsize=536870912",
            "--ulimit", "cpu=600", "--user", "%d:%d" % (os.getuid(), os.getgid()),
            "--network", "none", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges", "--pids-limit", "512", "--memory", "2g", "--tmpfs", "/tmp", "-e", "HOME=/tmp"]
    args += sum((["-e", k] for k in _PASS), [])
    return args + mounts + _mount(out, out, write=True) + ["-w", cwd, os.environ["WITNESS_CONTAINER_IMAGE"]] + cmd


@functools.lru_cache(maxsize=1)
def _detect():
    # installed is not enough: some systems (Ubuntu 24.04, GitHub's runners) stop bwrap from creating namespaces,
    # so try it once and fall back to the guard rather than break the behaviour check
    for k in ("sandbox-exec", "bwrap"):
        if (k == "sandbox-exec") != (sys.platform == "darwin") or not _tool(k):
            continue
        try:
            if subprocess.run(_wrap_as(k, ["true"], ()), capture_output=True, timeout=20).returncode == 0:
                return k
        except (OSError, subprocess.SubprocessError):
            pass
    return "guard"


def env(extra=None, run=None):
    """The environment for executed code: allowlisted variables only, HOME pointed at a fresh empty folder."""
    names = set(PASS) | {n.strip() for n in os.environ.get("WITNESS_PASS_ENV", "").split(",") if n.strip()}
    out = {k: v for k, v in os.environ.items() if k in names or k.startswith("LC_")}
    out["PATH"] = os.environ.get("WITNESS_RUN_PATH") or os.environ.get("PATH", os.defpath)  # see safe_path
    # each run gets its own empty HOME and temp folder: a file one run leaves (a usercustomize.py, a .pth, a config)
    # must not run in or change the next one, such as the old version's run that the new one is compared with
    run = run or tempfile.mkdtemp(prefix="run", dir=scratch())
    out["COVERAGE_FILE"] = os.path.join(run, ".coverage")  # a project's `--cov` default would write beside the code
    out["HOME"] = os.path.join(run, "home")
    os.makedirs(out["HOME"])
    out["PYTHONNOUSERSITE"] = "1"
    for k in ("TMPDIR", "TEMP", "TMP"):
        out[k] = run
    out["WITNESS_PYTEST"] = lent()
    out.update(extra or {})
    return out


def unrun(text, env):
    """text with the run's own temp folder (and HOME inside it) written as <tmp>: each run gets a fresh folder, so a
    path to it differs between the old and the new version's run without the code having changed anything."""
    run = (env or {}).get("TMPDIR")
    for p in sorted({run, os.path.realpath(run)} if run else (), key=len, reverse=True):
        text = text.replace(p, "<tmp>")
    return text


@functools.lru_cache(maxsize=1)
def _lent():
    """A folder with only the pytest Witness is installed with (it is plain Python, for any version), or "" ."""
    import importlib.util
    top = os.path.join(scratch(), "pytest")
    for name in ("pytest", "_pytest", "pluggy", "iniconfig", "packaging", "py", "pygments", "exceptiongroup", "tomli", "typing_extensions"):
        spec = importlib.util.find_spec(name)
        at = spec and (spec.submodule_search_locations or [spec.origin])[0]
        if not at and name in ("pytest", "_pytest", "pluggy", "iniconfig", "packaging"):
            return ""
        if at and os.path.isdir(at):
            shutil.copytree(at, os.path.join(top, name), ignore=shutil.ignore_patterns("__pycache__"))
        elif at:
            shutil.copy(at, top)
    return top


_LEND = threading.Lock()


def lent():
    with _LEND:  # several checks start at once
        return _lent()


def _install(p):
    """The folders to open for a program (or a link to one) at p: its installation. In the home folder a `bin` can stand beside
    much more (~/.local: keyrings, histories): then only the program's own folders, not all of what holds them."""
    home, top = os.path.realpath(os.path.expanduser("~")), os.path.dirname(os.path.dirname(p))
    whole = os.path.isfile(os.path.join(top, "pyvenv.cfg")) or glob.glob(os.path.join(glob.escape(top), "lib*", "p*", "os.py"))
    real, shared = os.path.realpath(top), os.path.realpath(os.path.join(home, ".local"))
    if real != shared and (whole or not os.path.islink(p) or not real.startswith(home + os.sep)):
        return {top}
    return {d for d in (os.path.join(top, x) for x in ("bin", "lib", "include")) if os.path.isdir(d)}


def _prefixes(cmd):
    """The Python installation running cmd: its virtualenv and the interpreter that venv was made from."""
    out = set()
    exe = (shutil.which(cmd[0]) or cmd[0]) if cmd else ""
    if not os.path.basename(exe).startswith(("python", "pypy")):
        exe = ""  # a shell or a test runner isn't a Python installation: /bin/sh's "prefix" would be / itself
    p = exe  # every step of the link, not only its end: uv's .venv/bin/python goes through a folder that is a link itself
    for _ in range(9 if exe else 0):
        out |= _install(p)
        real = os.path.realpath(p)
        p = os.path.normpath(os.path.join(os.path.dirname(p), os.readlink(p))) if os.path.islink(p) else real
        p = p if os.path.realpath(p) == real else real  # a `..` after a link: as text it names another folder, which stays closed
    cfg = os.path.join(os.path.dirname(os.path.dirname(exe)), "pyvenv.cfg") if exe else ""
    if cfg and os.path.exists(cfg):
        with open(cfg, errors="replace") as fh:
            for line in fh:
                k, _, v = line.partition("=")
                if k.strip() == "home" and v.strip():
                    out |= _install(os.path.join(os.path.realpath(v.strip()), os.path.basename(exe)))
    for d in (sys.prefix, getattr(sys, "base_prefix", sys.prefix)):
        out |= _install(os.path.join(os.path.realpath(d), "bin", "python3"))
    return safe_reads(out)


def safe_reads(paths):
    """The folders that may be opened for reading: never the home folder or one that holds it (/, /Users, ~): that
    would make every file there readable (a node at ~/bin/node has ~ as its install folder)."""
    home = os.path.realpath(os.path.expanduser("~"))
    return {p for p in paths if p and p != os.sep and not (home + os.sep).startswith(p.rstrip(os.sep) + os.sep)}


# what executed code may read on Linux besides the repository, Witness and the Python installation
SYSTEM_DIRS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc")


ROOTS_OWN = ("/etc/shadow*", "/etc/gshadow*", "/etc/sudoers", "/etc/ssh/ssh_host_*_key", "/etc/ssl/private/*", "/etc/krb5.keytab")


def _hidden_in(cmd, read):
    """The folders whose credential files the code can't read: `read`, and a virtual environment that runs it (`.venv/pip.conf`)."""
    return [*read, *(p for p in sorted(_prefixes(cmd)) if os.path.isfile(os.path.join(p, "pyvenv.cfg")))]


def _readable(cmd, read):
    out = []
    for d in sorted({x for p in [*read, HERE, lent()] if p for x in (os.path.realpath(p), os.path.abspath(p))} | _prefixes(cmd)):
        if not any(d.startswith(x + os.sep) for x in out):  # there already with the folder that holds it, and nothing can be put on a link in that
            out.append(d)
    return out


def _quote(p):
    return '"%s"' % p.replace("\\", "\\\\").replace('"', '\\"')


def profile(cmd=(), read=(), out=None):
    home = os.path.realpath(os.path.expanduser("~"))
    writable = " ".join("(subpath %s)" % _quote(d) for d in [out or scratch()])
    readable = " ".join("(subpath %s)" % _quote(d) for d in _readable(cmd, read))
    # deny by default (no network of any kind: IP, unix sockets, DNS through mDNSResponder), then allow only what
    # running Python and its tests needs. Later rules win: file contents under home are denied, then the repository,
    # Witness and the interpreter are allowed back.
    return ("(version 1)(deny default)(import \"system.sb\")"
            "(allow process-fork)(allow process-exec*)(allow signal (target same-sandbox))"
            "(allow sysctl-read)(allow file-read*)(allow file-ioctl)"
            "(allow file-write* %s (literal \"/dev/null\") (regex #\"^/dev/fd/\"))"
            "(deny file-read-data (subpath %s))"
            # other programs' temporary files and attached disks: not the code's to read (folders stay listable, or
            # finding the current directory fails)
            "(deny file-read-data (require-all (vnode-type REGULAR-FILE) (require-any (subpath \"/private/tmp\") "
            "(subpath \"/private/var/folders\") (subpath \"/Volumes\"))))"
            "(deny file-read-data (regex #\"^/dev/ttys\"))(allow file-read-data %s %s)"
            "(deny file-read-data (regex #\"/\\.git/(.*/)?(%s)$\") (regex #\"/(%s)$\"))" % (
                writable, _quote(home), readable, writable,
                *("|".join(n.replace(".", "\\.") for n in names) for names in (GIT_CONFIG, CREDENTIALS)))
            + "".join("(deny file-read* file-read-data file-read-metadata (%s %s))" % ("subpath" if os.path.isdir(f) else "literal", _quote(f)) for d in _hidden_in(cmd, read) if d and os.path.isdir(d)
                      for f in local_secrets(os.path.realpath(d)) + left_out(os.path.realpath(d))))


def wrap(cmd, read=(), cwd=None, node=False, out=None, name="", over=()):
    """The command to run instead of cmd: no network, writes only to temporary folders, and under the home folder
    reads only `read` (the repository), Witness and the Python installation running it."""
    return _wrap_as(kind(), cmd, read, cwd, node, out, name, over)


# limits for code under review: address space, size of files it writes, CPU seconds (memory or disk bombs, spins)
LIMITS = 'ulimit -v 4194304 2>/dev/null; ulimit -f 1048576 2>/dev/null; ulimit -t 600 2>/dev/null; exec "$@"'


def _limited(cmd, node=False):
    # node reserves many times the address space it uses and doesn't start under a limit on it (no test of a TypeScript
    # project ran on Linux): its heap is limited instead, by NODE_OPTIONS (proofs._run)
    return ["/bin/sh", "-c", LIMITS.split("; ", 1)[1] if node else LIMITS, "witness-limits"] + list(cmd)


def _room(cwd, out, cmd=()):
    """Mounts that let a run create files at the top of the project (a report, a cache its settings ask for) and beside the tests it
    runs (a key, a database): an empty folder in memory, everything the project has put back into it read-only. It is gone when
    the run ends, so nothing in it can wait for the next run or for Witness to read it."""
    top = os.path.realpath(cwd) if cwd else ""
    if not top or os.path.dirname(top) in ("/", os.path.dirname(os.path.realpath(out or "/"))) or any(d == top or d.startswith(top + os.sep) for d in [HERE, scratch(), *SYSTEM_DIRS]):
        return []  # a folder mounted on its own already, or one that holds what the run needs
    if not _can_size():
        return []
    args, dirs, room = [], {top}, 1000  # each file beside a test is a mount: thousands of them are slow, then more than bwrap takes
    line = " ".join(map(str, cmd))
    go = re.search(r"\bcd \./('[^']*'|\S+) && ", line)  # a package's folder: the names are seen from there
    start = os.path.join(top, go.group(1).strip("'")) if go else top
    for word in re.findall(r"'([^']+)'", line) + line.replace("::", " ").replace("'", " ").split():  # the folders of the test files it names, and those above them
        at = os.path.realpath(os.path.join(start, word))
        if at.startswith(top + os.sep) and os.path.isfile(at) and len(dirs) < 12:
            while at != top:
                at = os.path.dirname(at)
                dirs.add(at)
    for d in sorted(dirs):  # an outer one first
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        if len(names) > min(500, room):
            if d == top:
                return []
            continue
        room -= len(names)
        args += ["--size", str(256 << 20), "--tmpfs", d]
        for at in (os.path.join(d, x) for x in names):  # "try": in a folder someone works in, a file can be gone a moment later
            args += ["--symlink", os.readlink(at), at] if os.path.islink(at) else ["--ro-bind-try", at, at] if os.path.isdir(at) or os.path.isfile(at) else []
    return args


@functools.lru_cache(maxsize=1)
def _can_size():
    """Whether this bwrap can limit such a folder's size (0.7 and newer). Without a limit the project stays read-only as it is."""
    return bool(_tool("bwrap")) and "--size" in subprocess.run([_tool("bwrap"), "--help"], capture_output=True, text=True).stdout


# the numbers of add_key, request_key and keyctl: one after the other on each of these processors. A 64-bit program can use the 32-bit ones too
KEYS = ((0xC000003E, 248), (0x40000003, 286), (0xC00000B7, 217), (0x40000028, 309))  # x86-64, x86, ARM64, ARM


def _filter():
    """A filter for the kernel (seccomp): those three calls aren't there, as in Docker. No namespace of bubblewrap covers what they reach."""
    op = lambda code, k, yes=0, no=0: struct.pack("HBBI", code, yes, no, k)
    return b"".join(op(0x20, 4) + op(0x15, arch, 0, 5) + op(0x20, 0) + op(0x54, 0xBFFFFFFF) + op(0x35, n, 0, 2) + op(0x25, n + 2, 1, 0) + op(0x06, 0x00050000 | errno.ENOSYS)
                    for arch, n in KEYS) + op(0x06, 0x7FFF0000)


@functools.lru_cache(maxsize=1)
def _bwrap():
    """How bubblewrap is started: with that filter, where the kernel takes one."""
    with tempfile.TemporaryFile() as fh:  # it has no name: executed code can't change it and nothing cleans it away
        fh.write(_filter())
        fh.flush()
        start = ["/bin/sh", "-c", 'exec "$@" 9<"$0"', "/proc/%d/fd/%d" % (os.getpid(), os.dup(fh.fileno())), _tool("bwrap"), "--seccomp", "9"]
    works = lambda cmd: not subprocess.run(cmd + ["--ro-bind", "/", "/", "true"], capture_output=True, timeout=20).returncode
    known = re.match(r"x86|i\d86|aarch64|arm", os.uname().machine)
    if known and works(start) or not works(start[4:5]):
        return start
    print("witness: no seccomp filter for this processor or kernel, so code under review could read keys kept in the kernel (keyctl)", file=sys.stderr)
    return start[4:5]


def _wrap_as(k, cmd, read, cwd=None, node=False, out=None, name="", over=()):
    if k == "container":
        return _container(cmd, read, cwd, out or scratch(), name or "witness-%s" % os.urandom(6).hex())
    if k == "sandbox-exec":
        return [_tool(k), "-p", profile(cmd, read, out)] + _limited(cmd, node)
    if k == "bwrap":
        # an allowlist: a new, empty root with only the system folders Python needs, the Python installation, the
        # repository and Witness (read-only) and this run's folder (writable). Its own process namespace and /proc, so
        # other processes' environments (a CI job's tokens) are out of reach; no network. /proc is read-only: when Witness runs as root,
        # parts of it are the whole machine's settings. No capabilities: run by root, the code would keep root's and could mount the repository writable
        args = [*_bwrap(), "--new-session", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-net",
               "--die-with-parent", "--cap-drop", "ALL",
               "--dev", "/dev", *(["--size", str(256 << 20), "--tmpfs", "/dev/shm"] if _can_size() else []), "--remount-ro", "/dev", "--proc", "/proc", "--remount-ro", "/proc"]
        for d in SYSTEM_DIRS:
            if os.path.islink(d):  # /bin -> usr/bin on merged-/usr systems
                args += ["--symlink", os.readlink(d), d]
            elif os.path.isdir(d):
                args += ["--ro-bind", d, d]
        for p in ROOTS_OWN:  # what only root may read, when Witness runs as root (many containers do)
            args += sum((["--ro-bind", "/dev/null", x] for x in glob.glob(p) if os.path.isfile(x) and not os.path.islink(x)), [])
        for d in _readable(cmd, read):
            if not any(d == s or d.startswith(s + os.sep) for s in SYSTEM_DIRS):
                args += ["--ro-bind", d, d]
        for at, to, write in over:
            args += ["--bind" if write else "--ro-bind", at, to]
        read = [d for d in read if d not in [to for _, to, _ in over]]
        args += ([] if over else _room(cwd, out, cmd)) + ["--bind", out or scratch(), out or scratch()]
        for d in _hidden_in(cmd, read):  # hide git config (CI job tokens live there) and credential files from the code
            real = os.path.realpath(d)
            hide = _secrets(real)[0]  # by the path it was given too: a folder reached through a link is there under both names
            args += _cover({c: c for c in hide}) + (_cover({os.path.abspath(d) + c[len(real):]: c for c in hide}) if os.path.abspath(d) != real else [])
        for at, to, _ in over:
            real = os.path.realpath(at)
            args += _cover({to + c[len(real):]: c for c in _secrets(real)[0]})
        return args + ["--remount-ro", "/", "--"] + _limited(cmd, node)
    return list(cmd)
