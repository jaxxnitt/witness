"""Operating-system isolation for running changed code (the behaviour check runs code an agent just wrote).

macOS: sandbox-exec with a profile that denies network access and every file write outside the temporary folder.
Linux: bubblewrap (bwrap), when installed: the whole file system read-only except the temporary folder, and no
network. Elsewhere, or with WITNESS_SANDBOX=off, nothing is wrapped and only the in-process guard applies (it
replaces open, os and socket functions, which code can get around); `kind()` says which one is in use.
"""
import os
import functools
import shutil
import subprocess
import sys
import tempfile


def _tmp_dirs():
    dirs = {os.path.realpath(tempfile.gettempdir()), "/private/tmp" if sys.platform == "darwin" else "/tmp"}
    return sorted(d for d in dirs if os.path.isdir(d))


def kind():
    if os.environ.get("WITNESS_SANDBOX", "").lower() in ("off", "0", "no"):
        return "guard"
    return _detect()


@functools.lru_cache(maxsize=1)
def _detect():
    # installed is not enough: some systems (Ubuntu 24.04, GitHub's runners) stop bwrap from creating namespaces,
    # so try it once and fall back to the guard rather than break the behaviour check
    for k, tool in (("sandbox-exec", "sandbox-exec"), ("bwrap", "bwrap")):
        if (k == "sandbox-exec") != (sys.platform == "darwin") or not shutil.which(tool):
            continue
        try:
            if subprocess.run(_wrap_as(k, ["true"]), capture_output=True, timeout=20).returncode == 0:
                return k
        except (OSError, subprocess.SubprocessError):
            pass
    return "guard"


def _quote(p):
    return '"%s"' % p.replace("\\", "\\\\").replace('"', '\\"')


def profile():
    allow = " ".join("(subpath %s)" % _quote(d) for d in _tmp_dirs())
    return ("(version 1)(allow default)"
            "(deny network-outbound (remote ip))(deny network-bind (local ip))"
            "(deny file-write*)"
            "(allow file-write* %s (literal \"/dev/null\") (literal \"/dev/tty\") (regex #\"^/dev/fd/\"))" % allow)


def wrap(cmd):
    """The command to run instead of cmd so that it can write only to temporary folders and has no network."""
    return _wrap_as(kind(), cmd)


def _wrap_as(k, cmd):
    if k == "sandbox-exec":
        return ["sandbox-exec", "-p", profile()] + list(cmd)
    if k == "bwrap":
        out = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-net", "--die-with-parent"]
        for d in _tmp_dirs():
            out += ["--bind", d, d]
        return out + ["--"] + list(cmd)
    return list(cmd)
