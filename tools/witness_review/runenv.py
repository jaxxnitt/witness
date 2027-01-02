"""Which Python runs the project's code in the behaviour check, and the per-function ledger of what it compared.

The project's code has to run with the project's own dependencies, which Witness's interpreter (installed with pipx,
or by the GitHub Action) usually lacks. Order: --python / WITNESS_PYTHON, then $VIRTUAL_ENV, then a .venv or venv
folder in the repository that git tracks no file of (a pull request can commit a `.venv/bin/python`, or a .pth file
that every Python there runs; such a folder is never used), then the job's python3 (WITNESS_PATH_PYTHON, set by the
Action), then Witness's own interpreter. The choice is checked once, inside the sandbox: can it import pytest?
"""
import os
import re
import subprocess
import sys

from . import ci, codemap as C, sandbox as SB
from .diffexec import IN_PART

ORDER = ("same", "differs")  # compared
RANK = {"regressed": 0, "differs": 1, "same": 2, "not run": 3, "no inputs": 4, "not reached": 5}

# import name -> distribution name, for the common cases where they differ
ALIASES = {"yaml": "pyyaml", "cv2": "opencv-python", "PIL": "pillow", "sklearn": "scikit-learn",
           "bs4": "beautifulsoup4", "dateutil": "python-dateutil", "dotenv": "python-dotenv", "jwt": "pyjwt",
           "magic": "python-magic", "serial": "pyserial", "Crypto": "pycryptodome", "OpenSSL": "pyopenssl",
           "google": "google-api-python-client", "attr": "attrs", "pkg_resources": "setuptools",
           "multipart": "python-multipart", "jose": "python-jose", "slugify": "python-slugify", "git": "gitpython",
           "docx": "python-docx", "pptx": "python-pptx", "telegram": "python-telegram-bot", "usb": "pyusb",
           "skimage": "scikit-image", "Levenshtein": "python-levenshtein", "zmq": "pyzmq", "lxml": "lxml"}
MANIFESTS = ("pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "environment.yml")


def _tracked(root, venv):
    """True if git tracks anything in this virtualenv of the repository (in any upper or lower case: a Mac opens
    `.VENV` as `.venv`), or if a folder on the way to its Python is a link: a pull request can commit those."""
    top = os.path.realpath(C.repo_root(root))
    for v in (os.path.abspath(venv), os.path.realpath(venv)):
        rel = os.path.relpath(v, top)
        if rel.split(os.sep)[0] == os.pardir:
            rel = os.path.relpath(v, os.path.abspath(root))  # the same place by another name (/tmp on a Mac)
            if rel.split(os.sep)[0] == os.pardir:
                continue
        parts = (rel + "/bin").split(os.sep)
        if any(os.path.islink(os.path.join(top, *parts[:i])) for i in range(1, len(parts) + 1)) or \
                C.names(top, "ls-files", "--", ":(icase,literal)" + rel, may_fail=True):
            return True
    return False


def named(p, what):
    """The path of a Python someone named, as a path or a command (`python3.12`), or None after saying it isn't there."""
    import shutil
    at = p if os.sep in p else shutil.which(p)
    if at and os.path.exists(at):  # absolute, for the runs in other folders, and without the ".." the sandbox refuses
        d = os.path.dirname(at)  # the last name stays as it is: a virtual environment's is a link
        return os.path.join(os.path.realpath(d) if ".." in d.split(os.sep) else os.path.abspath(d), os.path.basename(at))
    ci.tell("%sWitness: there is no `%s` (%s), so it looks for the project's Python itself" % (
        "::warning::" if os.environ.get("GITHUB_ACTIONS") else "", p.replace("%", "%25").replace("\n", " "), what), sys.stderr)
    return None


def resolve(root, flag=None):
    """(python, source) for running the project's code."""
    cands = [(flag and named(flag, "--python"), "--python"),
             (os.environ.get("WITNESS_PYTHON") and named(os.environ["WITNESS_PYTHON"], "WITNESS_PYTHON"), "WITNESS_PYTHON")]
    venv = os.environ.get("VIRTUAL_ENV")
    if venv:
        cands.append((os.path.join(venv, "bin", "python"), "$VIRTUAL_ENV"))
    for d in (".venv", "venv", "env"):
        cands.append((os.path.join(root, d, "bin", "python"), "the repository's %s folder" % d))
    cands.append((os.environ.get("WITNESS_PATH_PYTHON"), "the job's python3"))
    for p, source in cands:
        if not p or not os.path.exists(p):
            continue
        if source[0] != "-" and source != "WITNESS_PYTHON" and _tracked(root, os.path.dirname(os.path.dirname(p))):
            continue  # committed by the change under review, maybe: never run it
        return p, source
    need = required(root)
    if need and sys.version_info[:2] < need:  # Witness's own Python is too old for this project: find one that isn't
        p = newer_python(need)
        if p:
            return p, "%s (the project needs Python %d.%d or newer)" % (os.path.basename(p), need[0], need[1])
    return sys.executable, "Witness's own Python"


def required(root):
    """The lowest Python version the project says it needs, as (major, minor), or None: requires-python in
    pyproject.toml, python_requires in setup.cfg or setup.py, or a .python-version file."""
    texts = []
    for f in ("pyproject.toml", "setup.cfg", "setup.py", ".python-version"):
        try:
            texts.append((f, open(os.path.join(root, f), encoding="utf-8", errors="replace").read()))
        except OSError:
            pass
    for f, t in texts:
        if f == ".python-version":
            m = re.match(r"\s*(?:python-|cpython-)?(3)\.(\d+)", t)
        else:
            m = re.search(r"""(?:requires-python|python_requires)\s*[=:]\s*["']?\s*(?:>=|~=|==)\s*(3)\.(\d+)""", t)
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def version(python):
    try:
        with SB.Box() as box:
            _, said, _ = box.run([python, "-c", "import sys; print(*sys.version_info[:2])"], box.inp, 30)
        a, b = said.split()
        return int(a), int(b)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def newer_python(need):
    """A python3.X on PATH (or in ~/.local/bin, where uv puts them) that meets the project's minimum version."""
    import shutil
    path = os.environ.get("PATH", "") + os.pathsep + os.path.expanduser("~/.local/bin")
    for minor in range(14, need[1] - 1, -1):
        p = shutil.which("python3.%d" % minor, path=path)
        if p:
            return p
    return None


def verify(python, root):
    """(ok, reason): can this interpreter run the project's tests? Checked inside the sandbox."""
    need, have = required(root), version(python)
    if need and have and have < need:
        return False, "the project needs Python %d.%d or newer; this one is %d.%d" % (need + have)
    try:
        with SB.Box() as b:
            code, out, err = b.run([python, "-c", "import os, sys; sys.path.append(os.environ.get('WITNESS_PYTEST') or '/nowhere'); import pytest"], root, 60)
    except (OSError, subprocess.SubprocessError) as e:
        return False, "could not start %s: %s" % (python, e)
    if code != 0:
        last = (err or out).strip().splitlines()[-1:] or ["exit %s" % code]
        return False, "pytest is not installed in this Python (%s)" % last[0][:80]
    return True, ""


def merge(ledger):
    """One entry per function: the most informative outcome of the two checks."""
    out = {}
    for e in ledger:
        k = (e["path"], e["name"].split(".")[-1])
        if k not in out or RANK.get(e["outcome"], 9) < RANK.get(out[k]["outcome"], 9):
            out[k] = e
    return list(out.values())


def summary(entries, python=None, source=None, verified=True, problem=""):
    if not verified:  # one clear reason instead of each test run's traceback
        entries = [dict(e, reason="this Python can't run the tests") if e["outcome"] == "not run" and
                   re.search(r"recording|tests could not run|No module named '?pytest", e["reason"]) else e
                   for e in entries]
    n = len(entries)
    compared = [e for e in entries if e["outcome"] in ORDER]
    other = [e for e in entries if e["outcome"] not in ORDER]
    line = "Behaviour check: compared %d of %d changed Python function%s%s" % (len(compared), n, "" if n == 1 else "s", " on the inputs the code and its tests use (results, errors, arguments and public state; not files, timing, private state or what it changes in other modules)" if compared else "")
    part = ["%s (not %s)" % (e["name"].split(".")[-1], e["reason"].split(IN_PART)[1]) for e in compared if IN_PART in e["reason"]]
    line += "; in part: " + "; ".join(part[:4]) if part else ""
    if other:
        why = {}
        for e in other:
            why.setdefault("%s (%s)" % (e["outcome"], e["reason"][:90]) if e["reason"] else e["outcome"], []).append(
                e["name"].split(".")[-1])
        line += "; " + "; ".join("%s: %s" % (", ".join(v[:4]) + (" and %d more" % (len(v) - 4) if len(v) > 4 else ""), k)
                                 for k, v in why.items())
    if python:
        line += ". Python: %s (%s)" % (python, source)
    if not verified:
        line += ". %s: install pytest and the project's packages there, or point --python (or WITNESS_PYTHON) at " \
                "the project's environment; with pipx: pipx inject witness-review pytest" % (problem or "it can't run the tests")
    return line + "."


def _manifest_text(get):
    parts = []
    for name in MANIFESTS:
        parts.append(get(name) or "")
    for name in get(None) or []:  # requirements*.txt files
        parts.append(get(name) or "")
    return "\n".join(parts).lower()


def declared(module, get):
    """Is `module`'s distribution named in the repository's dependency files? get(name) returns a file's text;
    get(None) lists requirements*.txt paths."""
    top = module.split(".")[0]
    names = {top.lower(), top.lower().replace("_", "-"), ALIASES.get(top, "").lower()} - {""}
    text = _manifest_text(get)
    return any(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(n), text) for n in names)


def has_manifest(get):
    return bool(_manifest_text(get).strip())


def generated(root, said):
    """What to tell the reader when code could not run (`said`: the errors) for want of a file that git ignores (runs of the base have none)."""
    for a, b, c in re.findall(r"No module named '([\w.]+)'|cannot import name '(\w+)' from (?:partially initialized module )?'([\w.]+)'", said):
        at = ":(glob)**/%s.py" % (a or "%s.%s" % (c, b)).replace(".", "/")
        for p in C.names(root, "ls-files", "--others", "--ignored", "--exclude-standard", "--", at):
            if not C.INSTALLED.search(p):
                return "Some code could not run: it imports `%s`, which git ignores, so Witness's copy of the base branch doesn't have it. " \
                       "Witness can run this code once that file is committed on the base branch too." % p
    return ""


def missing_module(reason):
    m = re.search(r"No module named '([\w.]+)'", reason or "")
    return m.group(1) if m else None
