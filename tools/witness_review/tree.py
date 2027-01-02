"""The only way Witness copies, writes or reads files a pull request, or code it ran, could have arranged. A link is
never followed, neither the last name in a path nor a folder on the way to it."""
import os
import shutil
import stat

from . import sandbox as SB

GIT = (".git",)  # for a copy of a git worktree: what git tracks, whatever its name, is on both sides
SKIP = GIT + ("node_modules", ".venv", "venv") + SB.CREDENTIALS
# Windows has none of these. O_EXCL alone never writes through a link; whatever needs more says no there (_can)
_NOFOLLOW, _FOLDER = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
_DIR = os.O_RDONLY | _FOLDER | _NOFOLLOW


def _can():
    if not (_NOFOLLOW and _FOLDER and os.open in os.supports_dir_fd):
        raise RuntimeError("witness: this system can't open files without following links, so Witness makes no copy of the code here")


def copy(src, dst, skip=SKIP, leave=()):
    """src's folders, regular files and links at dst (a new folder), without the links that lead out of it, and
    without pipes, sockets and devices (reading one hangs or fails). `leave`: files, by their path in src, that aren't copied."""
    _can()
    from . import codemap as C
    own = skip is SKIP and os.path.realpath(src)
    mine, top, leave = set(SB.local_secrets(own)) if own else (), os.path.join(src, ""), {*leave, *(os.path.relpath(p, own) for p in (SB.left_out(own) if own else ()))}
    odd = lambda p: os.path.realpath(p) in mine or p[len(top):] in leave or not any(f(os.lstat(p).st_mode) for f in (stat.S_ISREG, stat.S_ISDIR, stat.S_ISLNK))
    shutil.copytree(src, dst, symlinks=True,
                    ignore=lambda d, names: [n for n in names if n in skip or odd(os.path.join(d, n))])
    cut(dst)
    for p in mine:  # one you edited here: the project gets the version git has, as the base branch's checkout does
        rel = os.path.relpath(p, os.path.realpath(src))
        if set(os.path.dirname(rel).split(os.sep)) & set(skip):  # its folder isn't copied
            continue
        data = C.blob(src, "HEAD:./" + rel)
        if data is not None:
            put(dst, rel, data)
    return dst


def cut(top):
    """Remove every link below top that leads out of it. The old side (a git worktree) and the new side (a copy) both go
    through this: a link missing on one side only would read as something the change broke."""
    real = os.path.realpath(top)
    links = [p for d, dirs, files in os.walk(top) for p in [os.path.join(d, n) for n in dirs + files] if os.path.islink(p)]
    for p in [p for p in links if not _within(p, real)]:  # found first: with one gone, a link to it looks harmless
        os.unlink(p)
    return top


def _within(p, top):
    try:
        to = os.path.realpath(p)
        return not os.path.isabs(os.readlink(p)) and (to == top or to.startswith(top + os.sep)) and len(to) < 1000
    except (OSError, ValueError):
        return False


def put(top, rel, data, mode=0o644):
    """Write data (bytes or text) to rel below top, one of Witness's own copies, or delete it (None). A link or file
    where a folder has to be is replaced by a real folder; whatever is at rel itself is removed first."""
    _can()
    if not os.path.realpath(top).startswith(SB.scratch() + os.sep):
        raise ValueError("not one of Witness's own folders: %r" % top)
    parts = os.path.normpath(rel).split(os.sep)
    if os.path.isabs(rel) or ".." in parts or parts == ["."]:
        raise ValueError("not a path below the folder: %r" % rel)
    at = os.open(top, os.O_RDONLY | _FOLDER)
    try:
        for n in parts[:-1]:
            try:
                down = os.open(n, _DIR, dir_fd=at)
            except OSError:  # missing, a link, or a file
                if data is None:
                    return
                _drop(n, at)
                os.mkdir(n, dir_fd=at)
                down = os.open(n, _DIR, dir_fd=at)
            os.close(at)
            at = down
        _drop(parts[-1], at)
        if data is not None:
            fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, mode, dir_fd=at)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data.encode() if isinstance(data, str) else data)
    finally:
        os.close(at)


def share(folder, name, text):
    """Write a file in a folder another machine writes to as well: whole, or not at all, and never through a link."""
    tmp = os.path.join(folder, ".%s.%s" % (name, os.urandom(6).hex()))
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600), "wb") as fh:
        fh.write(text if isinstance(text, bytes) else text.encode("utf-8", "surrogatepass"))
    os.replace(tmp, os.path.join(folder, name))


def _drop(name, at):
    try:
        if not stat.S_ISDIR(os.lstat(name, dir_fd=at).st_mode):
            return os.unlink(name, dir_fd=at)
    except FileNotFoundError:
        return
    d = os.open(name, _DIR, dir_fd=at)
    try:
        for n in os.listdir(d):
            _drop(n, d)
    finally:
        os.close(d)
    os.rmdir(name, dir_fd=at)


def take(folder, name, cap=64 << 20):
    """The text of a file code under review wrote, or None unless it is a regular file of at most cap bytes."""
    _can()
    try:
        at = os.open(folder, _DIR)
        try:
            fd = os.open(name, os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK, dir_fd=at)  # a pipe would block forever
        finally:
            os.close(at)
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fd)
            return fh.read().decode("utf-8", "replace") if stat.S_ISREG(st.st_mode) and st.st_size <= cap else None
    except OSError:
        return None
