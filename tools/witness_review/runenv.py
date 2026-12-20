"""Which Python runs the project's code in the behaviour check, and the per-function ledger of what it compared.

The project's code has to run with the project's own dependencies, which Witness's interpreter (installed with pipx,
or by the GitHub Action) usually lacks. Order: --python / WITNESS_PYTHON, then $VIRTUAL_ENV, then a .venv or venv
folder in the repository that git does not track (a pull request can commit a `.venv/bin/python`; that one is never
used), then Witness's own interpreter. The choice is checked once, inside the sandbox: can it import pytest?
"""
import os
import re
import subprocess
import sys

from . import sandbox as SB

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


def _tracked(root, path):
    rel = os.path.relpath(path, root)
    if rel.startswith(".."):
        return False
    r = subprocess.run(["git", "-C", root, "ls-files", "--error-unmatch", rel], capture_output=True)
    return r.returncode == 0


def resolve(root, flag=None):
    """(python, source) for running the project's code."""
    cands = [(flag, "--python"), (os.environ.get("WITNESS_PYTHON"), "WITNESS_PYTHON")]
    venv = os.environ.get("VIRTUAL_ENV")
    if venv:
        cands.append((os.path.join(venv, "bin", "python"), "$VIRTUAL_ENV"))
    for d in (".venv", "venv", "env"):
        cands.append((os.path.join(root, d, "bin", "python"), "the repository's %s folder" % d))
    for p, source in cands:
        if not p or not os.path.exists(p):
            continue
        if source.startswith("the repository") and _tracked(root, p):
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
        r = subprocess.run([python, "-c", "import sys; print(*sys.version_info[:2])"], capture_output=True,
                           text=True, timeout=30)
        a, b = r.stdout.split()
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
        r = subprocess.run(SB.wrap([python, "-c", "import pytest"], read=[root]), cwd=root, capture_output=True,
                           text=True, timeout=60, env=SB.env())
    except (OSError, subprocess.SubprocessError) as e:
        return False, "could not start %s: %s" % (python, e)
    if r.returncode:
        last = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["exit %d" % r.returncode]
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
    line = "Behaviour check: compared %d of %d changed Python function%s" % (len(compared), n, "" if n == 1 else "s")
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


def missing_module(reason):
    m = re.search(r"No module named '([\w.]+)'", reason or "")
    return m.group(1) if m else None
