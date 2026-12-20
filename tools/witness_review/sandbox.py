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

macOS uses sandbox-exec; Linux uses bubblewrap (bwrap) when it is installed and allowed to create namespaces (default
Ubuntu 24.04 and GitHub runners usually refuse, so expect the fallback there). The fallback, or WITNESS_SANDBOX=off,
is an in-process guard that replaces open, os and socket functions, which code can get around; `kind()` says which.
"""
import functools
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PASS = ("PATH", "LANG", "LANGUAGE", "TZ", "TERM", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "VIRTUAL_ENV",
        "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8",
        "DJANGO_SETTINGS_MODULE", "WITNESS_PROBE_PROGRAMS", "WITNESS_ROOT", "WITNESS_OUT", "WITNESS_TRACE",
        "WITNESS_REPLAY_TESTS_FROM")


@functools.lru_cache(maxsize=1)
def scratch():
    """This run's private folder: the only place executed code may write (its TMPDIR and HOME live here). Shared
    temporary folders (/tmp, other programs' files in the user's temp folder) are not writable."""
    import atexit
    d = os.path.realpath(tempfile.mkdtemp(prefix="witness-run-"))
    for sub in ("tmp", "home"):
        os.makedirs(os.path.join(d, sub))
    atexit.register(shutil.rmtree, d, True)
    return d


def _tmp_dirs():
    return [scratch()]


def kind():
    if os.environ.get("WITNESS_SANDBOX", "").lower() in ("off", "0", "no"):
        return "guard"
    k = _detect()
    if k == "guard" and os.environ.get("WITNESS_REQUIRE_OS_SANDBOX"):
        raise RuntimeError("witness: WITNESS_REQUIRE_OS_SANDBOX is set but no OS sandbox works here")
    return k


@functools.lru_cache(maxsize=1)
def _detect():
    # installed is not enough: some systems (Ubuntu 24.04, GitHub's runners) stop bwrap from creating namespaces,
    # so try it once and fall back to the guard rather than break the behaviour check
    for k, tool in (("sandbox-exec", "sandbox-exec"), ("bwrap", "bwrap")):
        if (k == "sandbox-exec") != (sys.platform == "darwin") or not shutil.which(tool):
            continue
        try:
            if subprocess.run(_wrap_as(k, ["true"], ()), capture_output=True, timeout=20).returncode == 0:
                return k
        except (OSError, subprocess.SubprocessError):
            pass
    return "guard"


def env(extra=None):
    """The environment for executed code: allowlisted variables only, HOME pointed at a fresh empty folder."""
    names = set(PASS) | {n.strip() for n in os.environ.get("WITNESS_PASS_ENV", "").split(",") if n.strip()}
    out = {k: v for k, v in os.environ.items() if k in names or k.startswith("LC_")}
    out["HOME"] = _home()
    for k in ("TMPDIR", "TEMP", "TMP"):
        out[k] = os.path.join(scratch(), "tmp")
    out.update(extra or {})
    return out


def _home():
    return os.path.join(scratch(), "home")


def _prefixes(cmd):
    """The Python installation running cmd: its virtualenv and the interpreter that venv was made from."""
    out = set()
    exe = (shutil.which(cmd[0]) or cmd[0]) if cmd else ""
    for p in (exe, os.path.realpath(exe) if exe else ""):
        if p:
            out.add(os.path.dirname(os.path.dirname(p)))  # .../bin/python -> the installation's prefix
    cfg = os.path.join(os.path.dirname(os.path.dirname(exe)), "pyvenv.cfg") if exe else ""
    if cfg and os.path.exists(cfg):
        with open(cfg, errors="replace") as fh:
            for line in fh:
                k, _, v = line.partition("=")
                if k.strip() == "home" and v.strip():
                    out.add(os.path.dirname(os.path.realpath(v.strip())))
    out.add(os.path.realpath(sys.prefix))
    out.add(os.path.realpath(getattr(sys, "base_prefix", sys.prefix)))
    return out


# what executed code may read on Linux besides the repository, Witness and the Python installation
SYSTEM_DIRS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc")


def _readable(cmd, read):
    return sorted({os.path.realpath(p) for p in list(read) + [HERE] if p} | _prefixes(cmd))


def _quote(p):
    return '"%s"' % p.replace("\\", "\\\\").replace('"', '\\"')


def profile(cmd=(), read=()):
    home = os.path.realpath(os.path.expanduser("~"))
    writable = " ".join("(subpath %s)" % _quote(d) for d in _tmp_dirs())
    readable = " ".join("(subpath %s)" % _quote(d) for d in _readable(cmd, read))
    # deny by default (no network of any kind: IP, unix sockets, DNS through mDNSResponder), then allow only what
    # running Python and its tests needs. Later rules win: file contents under home are denied, then the repository,
    # Witness and the interpreter are allowed back.
    return ("(version 1)(deny default)(import \"system.sb\")"
            "(allow process-fork)(allow process-exec*)(allow signal (target same-sandbox))"
            "(allow sysctl-read)(allow file-read*)(allow file-ioctl)"
            "(allow file-write* %s (literal \"/dev/null\") (literal \"/dev/tty\") (regex #\"^/dev/fd/\"))"
            "(deny file-read-data (subpath %s))"
            "(allow file-read-data %s %s)"
            # git config holds CI job tokens (actions/checkout persists them there); credential files likewise
            "(deny file-read-data (regex #\"/\\.git/(.*/)?config$\") (regex #\"/\\.git-credentials$\") "
            "(regex #\"/\\.netrc$\"))" % (writable, _quote(home), readable, writable))


def wrap(cmd, read=()):
    """The command to run instead of cmd: no network, writes only to temporary folders, and under the home folder
    reads only `read` (the repository), Witness and the Python installation running it."""
    return _wrap_as(kind(), cmd, read)


# limits for code under review: address space, size of files it writes, CPU seconds (memory or disk bombs, spins)
LIMITS = 'ulimit -v 4194304 2>/dev/null; ulimit -f 1048576 2>/dev/null; ulimit -t 600 2>/dev/null; exec "$@"'


def _limited(cmd):
    return ["/bin/sh", "-c", LIMITS, "witness-limits"] + list(cmd)


def _wrap_as(k, cmd, read):
    if k == "sandbox-exec":
        return ["sandbox-exec", "-p", profile(cmd, read)] + _limited(cmd)
    if k == "bwrap":
        # an allowlist: a new, empty root with only the system folders Python needs, the Python installation, the
        # repository and Witness (read-only) and this run's folder (writable). Its own process namespace and /proc, so
        # other processes' environments (a CI job's tokens) are out of reach; no network
        out = ["bwrap", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-net", "--die-with-parent",
               "--dev", "/dev", "--proc", "/proc"]
        for d in SYSTEM_DIRS:
            if os.path.islink(d):  # /bin -> usr/bin on merged-/usr systems
                out += ["--symlink", os.readlink(d), d]
            elif os.path.isdir(d):
                out += ["--ro-bind", d, d]
        for d in _readable(cmd, read):
            if not any(d == s or d.startswith(s + os.sep) for s in SYSTEM_DIRS):
                out += ["--ro-bind", d, d]
        for d in _tmp_dirs():
            out += ["--bind", d, d]
        for d in read:  # hide git config (CI job tokens live there) from the code
            for c in (os.path.join(d, ".git", "config"),):
                if os.path.isfile(c):
                    out += ["--ro-bind", "/dev/null", c]
        return out + ["--remount-ro", "/", "--"] + _limited(cmd)
    return list(cmd)
