

import os as _os


def _safe_git():
    """Every git command Witness runs (and every git its children run) ignores the parts of a repository's own
    config that start programs: a folder Witness reads may be hostile (a sibling checkout, or a bare repository
    committed inside a pull request). Command-line config, passed this way, beats the repository's."""
    # no hooks at all: a hooks folder can be one the pull request edits (husky's `.husky/`), and even `git status`
    # can fire one (post-index-change). Witness never commits, so it never needs a hook of its own to run.
    keys = [("core.fsmonitor", "false"), ("safe.bareRepository", "explicit"), ("core.hooksPath", _os.devnull),
            ("core.quotePath", "false")]  # app/café.py by its name: quoted, it matched no file and went unreviewed
    n = int(_os.environ.get("GIT_CONFIG_COUNT") or 0)
    have = {_os.environ.get("GIT_CONFIG_KEY_%d" % i) for i in range(n)}
    for k, v in keys:
        if k not in have:
            _os.environ["GIT_CONFIG_KEY_%d" % n], _os.environ["GIT_CONFIG_VALUE_%d" % n] = k, v
            n += 1
    _os.environ["GIT_CONFIG_COUNT"] = str(n)


_safe_git()


def safe_path(*folders):
    """Take the repositories holding these folders off PATH: a pull request can commit bin/git or bin/claude, and
    Witness must not start it. Code run inside the sandbox still gets the PATH as it was (sandbox.env)."""
    tops = set()
    for top in map(_os.path.realpath, folders):
        while not _os.path.lexists(_os.path.join(top, ".git")) and _os.path.dirname(top) != top:
            top = _os.path.dirname(top)
        if _os.path.dirname(top) != top:
            tops.add(top)
    _os.environ.setdefault("WITNESS_RUN_PATH", _os.environ.get("PATH", _os.defpath))
    now = _os.environ.get("PATH", _os.defpath)
    inside = lambda p: any((_os.path.realpath(p) + _os.sep).startswith(t + _os.sep) for t in tops)
    _os.environ["PATH"] = _os.pathsep.join(p for p in now.split(_os.pathsep) if _os.path.isabs(p) and not inside(p))


def hook_line(*args):
    """The same for a hook, which has to find this Witness next month too: not one that uvx or `pipx run` keeps in a cache."""
    import re
    import shlex
    import sys
    if re.search(r"[/\\]archive-v\d+[/\\]|[/\\]pipx[/\\]\.?cache[/\\]|caches?[/\\]pipx[/\\]", _os.path.abspath(__file__), re.I):
        sys.exit("This Witness runs from a cache that is emptied now and then, and the hook would stop working. "
                 "Install it first (pipx install git+https://github.com/jaxxnitt/witness, or uv tool install), then run this again.")
    return " ".join(map(shlex.quote, command(*args)))


def command(*args):
    """The command that starts Witness again, in a hook or a child process. -I: the folder it starts in is not on the
    import path, so a file there named witness_review/ or json.py can't stand in for the real one."""
    import sys
    here = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    return [sys.executable, "-I", "-c", "import runpy, site, sys; sys.path.insert(0, %r); "
            "sys.path.append(site.getusersitepackages()); "  # -I leaves it out; Witness's packages may be there
            "runpy.run_module('witness_review', run_name='__main__', alter_sys=True)" % here] + list(args)
