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
import functools
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PASS = ("PATH", "LANG", "LANGUAGE", "TZ", "TERM", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "VIRTUAL_ENV",
        "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8",
        "DJANGO_SETTINGS_MODULE", "WITNESS_PROBE_PROGRAMS", "WITNESS_IMPORTS",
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
    return d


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

    def run(self, cmd, cwd, timeout, read=(), extra=None, node=False):
        """(exit code, or None when it was stopped after `timeout` seconds; stdout; stderr)."""
        e = env(extra, self.out)
        name = "witness-" + os.path.basename(self.top)
        logs = [open(os.path.join(self.top, x), "w+", encoding="utf-8", errors="replace") for x in ("stdout", "stderr")]
        p = None
        try:
            # its own session (no terminal to read keys from or write to), output to files (a child left running can't
            # hold a pipe open, and the file-size limit applies)
            p = subprocess.Popen(wrap(cmd, [cwd, self.inp] + ALSO.get(cwd, []) + list(read), cwd, node, self.out, name), cwd=cwd, env=e,
                                 stdin=subprocess.DEVNULL, stdout=logs[0], stderr=logs[1], start_new_session=True)
            try:
                code = p.wait(timeout)
            except subprocess.TimeoutExpired:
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


def kind():
    if os.environ.get("WITNESS_SANDBOX", "").lower() in ("off", "0", "no"):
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
         "WITNESS_PROBE_PROGRAMS", "WITNESS_REPLAY_TESTS_FROM", "WITNESS_IMPORTS",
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


def _folders(top):
    """os.walk without what is in .git, and of a folder of installed packages only its own files (`.venv/pip.conf`,
    `node_modules/.npmrc`): a package's files came from a registry, and code needs some of them (certifi's cacert.pem)."""
    for d, dirs, names in os.walk(top):
        yield d, dirs, names
        own, name = ".git" in dirs + names, os.path.basename(d)
        # a real environment (conda's has no pyvenv.cfg), not the project's own code in a folder called venv
        env = name in (".venv", "venv") and ("pyvenv.cfg" in names or "conda-meta" in dirs) and not own
        dirs[:] = [] if name in ("node_modules", "site-packages") and not own else [x for x in dirs if x != ".git" and (not env or x.startswith("lib"))]


@functools.lru_cache(maxsize=None)
def local_secrets(top):
    """Credential files (.env, .npmrc, a private key) below top that git doesn't have as they are: someone's own, or written
    by an earlier CI step. A committed one stays: a project can need its .env.test, and anyone who sees the code sees it."""
    from . import codemap as C
    found, repo, out = {}, {}, []  # found: the files of each repository below top (a submodule knows its own)
    for d, dirs, names in _folders(top):
        repo[d] = d if ".git" in dirs or ".git" in names or d == top else repo[os.path.dirname(d)]
        found.setdefault(repo[d], []).extend(os.path.relpath(p, repo[d]) for p in (os.path.join(d, n) for n in names)
                                             if C.CREDENTIALS.search(p) or LEFT_BEHIND.search(p[len(top):]))
    for at, files in found.items():
        for part in (files[k:k + 500] for k in range(0, len(files), 500)):
            git = lambda *a: subprocess.run(["git", "-C", at, "--literal-pathspecs", *a, "-z", "--", *part], capture_output=True, env=C.git_env())
            tracked, edited = git("ls-files", "-v"), git("diff", "--name-only", "--relative", "HEAD")
            if tracked.returncode and at == top and not os.path.isfile(os.path.join(top, "pyvenv.cfg")):
                break  # one of Witness's copies: these were left out when it was made (tree.copy)
            names = lambda r: {os.fsdecode(x) for x in r.stdout.split(b"\0") if x}
            # "H name" is tracked; another letter says git was told not to look at what is there (skip-worktree, assume-unchanged)
            same = {x[2:] for x in names(tracked) if x.startswith("H ")} - names(edited) if not edited.returncode else set()
            out += [os.path.join(at, f) for f in part if f not in same]
    return out


@functools.lru_cache(maxsize=None)
def _secrets(top):
    """([files below top that can hold tokens], [the .git folders]): every git config (submodules and nested clones too),
    a worktree's .git file and the credential files."""
    files, folders = [], []
    for d, dirs, names in _folders(top):
        files += [os.path.join(d, n) for n in names if n in (".git",) + CREDENTIALS]
        if ".git" in dirs:
            folders.append(os.path.join(d, ".git"))
            files += [os.path.join(x, n) for x, _, ns in os.walk(folders[-1]) for n in ns if n in GIT_CONFIG]
    files += [f for f in local_secrets(top) if f not in files]
    return [f for f in files if os.path.isfile(f) and not os.path.islink(f)], folders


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
                mounts += _mount("/dev/null", q + c[len(at[q]):])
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
    out.update(extra or {})
    return out


def unrun(text, env):
    """text with the run's own temp folder (and HOME inside it) written as <tmp>: each run gets a fresh folder, so a
    path to it differs between the old and the new version's run without the code having changed anything."""
    run = (env or {}).get("TMPDIR")
    for p in sorted({run, os.path.realpath(run)} if run else (), key=len, reverse=True):
        text = text.replace(p, "<tmp>")
    return text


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


def _hidden_in(cmd, read):
    """The folders whose credential files the code can't read: `read`, and a virtual environment that runs it (`.venv/pip.conf`)."""
    return [*read, *(p for p in sorted(_prefixes(cmd)) if os.path.isfile(os.path.join(p, "pyvenv.cfg")))]


def _readable(cmd, read):
    out = []
    for d in sorted({x for p in [*read, HERE] if p for x in (os.path.realpath(p), os.path.abspath(p))} | _prefixes(cmd)):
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
            + "".join("(deny file-read* file-read-data file-read-metadata (literal %s))" % _quote(f) for d in _hidden_in(cmd, read) if d and os.path.isdir(d)
                      for f in local_secrets(os.path.realpath(d))))


def wrap(cmd, read=(), cwd=None, node=False, out=None, name=""):
    """The command to run instead of cmd: no network, writes only to temporary folders, and under the home folder
    reads only `read` (the repository), Witness and the Python installation running it."""
    return _wrap_as(kind(), cmd, read, cwd, node, out, name)


# limits for code under review: address space, size of files it writes, CPU seconds (memory or disk bombs, spins)
LIMITS = 'ulimit -v 4194304 2>/dev/null; ulimit -f 1048576 2>/dev/null; ulimit -t 600 2>/dev/null; exec "$@"'


def _limited(cmd, node=False):
    # node reserves many times the address space it uses and doesn't start under a limit on it (no test of a TypeScript
    # project ran on Linux): its heap is limited instead, by NODE_OPTIONS (proofs._run)
    return ["/bin/sh", "-c", LIMITS.split("; ", 1)[1] if node else LIMITS, "witness-limits"] + list(cmd)


def _wrap_as(k, cmd, read, cwd=None, node=False, out=None, name=""):
    if k == "container":
        return _container(cmd, read, cwd, out or scratch(), name or "witness-%s" % os.urandom(6).hex())
    if k == "sandbox-exec":
        return [_tool(k), "-p", profile(cmd, read, out)] + _limited(cmd, node)
    if k == "bwrap":
        # an allowlist: a new, empty root with only the system folders Python needs, the Python installation, the
        # repository and Witness (read-only) and this run's folder (writable). Its own process namespace and /proc, so
        # other processes' environments (a CI job's tokens) are out of reach; no network. No capabilities: run by root,
        # the code would keep root's and could mount the repository writable
        args = [_tool(k), "--new-session", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-net",
               "--die-with-parent", "--cap-drop", "ALL",
               "--dev", "/dev", "--proc", "/proc"]
        for d in SYSTEM_DIRS:
            if os.path.islink(d):  # /bin -> usr/bin on merged-/usr systems
                args += ["--symlink", os.readlink(d), d]
            elif os.path.isdir(d):
                args += ["--ro-bind", d, d]
        for d in _readable(cmd, read):
            if not any(d == s or d.startswith(s + os.sep) for s in SYSTEM_DIRS):
                args += ["--ro-bind", d, d]
        args += ["--bind", out or scratch(), out or scratch()]
        for d in _hidden_in(cmd, read):  # hide git config (CI job tokens live there) and credential files from the code
            for c in _secrets(os.path.realpath(d))[0]:
                args += ["--ro-bind", "/dev/null", c]
        return args + ["--remount-ro", "/", "--"] + _limited(cmd, node)
    return list(cmd)
