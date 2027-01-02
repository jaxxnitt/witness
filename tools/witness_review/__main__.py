"""witness-review: review a change with evidence the diff does not show: callers it breaks, tests that reach it,
old versus new results (Python), and advisory checks for AI-agent shortcuts.

  witness-review --repo .                      working copy vs HEAD (or vs the branch point if nothing is uncommitted)
  witness-review --repo . --base main          working copy vs main
  witness-review --base-dir A --head-dir B     two directories
  witness-review --staged                      what is staged for the next commit vs HEAD (used by the pre-commit hook)
  witness-review --install-hook                install the git pre-commit hook in this repository
  witness-review demo                          a small example project, reviewed in a temporary folder (no AI)
  witness-review agent-check [--install]       what an agent's uncommitted edits touch elsewhere (Claude Code Stop hook)
  witness-review pr-comments --base REF        review comments for a pull request's changed lines (--post to post)
  witness-review answer-queue CACHE            answer the model questions a split run queued (WITNESS_EXPLAIN=queue)
  witness-review learned --slug OWNER/REPO     how often developers acted on each kind of Witness comment
  options: --session auto|PATH|none   --registry (check new dependencies exist; uses the network)   --out review.json
           --fail-on critical|high|medium|low|none   exit with status 2 if a finding is that severe or worse
           --github                                  print GitHub annotations and write the job summary (CI)

Writes review.json (schema witness-review/2).
"""
import argparse
import ast
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

from . import command, safe_path
from . import blocks, ci, configs, detectors, langs as L, runenv as RE, sandbox as SB, session as S
from . import codemap as C
from .codemap import _show as show, read_text, stay_inside

SEVINT = detectors.SEV


class FileChange:
    def __init__(self, path, base, head, status, old=None):
        self.old = old or path  # its name before
        self.path, self.base, self.head, self.status = path, base, head, status
        self.lang = L.language_of(path)
        self.is_test = L.is_test_path(path)
        self.is_migration = bool(detectors.MIGRATION.search(path))
        bl, hl = C.rows(base), C.rows(head)
        self.added, self.removed, self._map = [], [], []
        self.deleted_after = set()  # gaps in the head, counted in lines before a pure deletion
        for op, i1, i2, j1, j2 in C.matcher(bl, hl).get_opcodes():
            self._map.append((i1, j1))
            if op == "delete":
                self.deleted_after.add(j1)
            if op in ("replace", "insert"):
                self.added += [(j + 1, hl[j]) for j in range(j1, j2)]
            if op in ("replace", "delete"):
                self.removed += [(i + 1, bl[i]) for i in range(i1, i2)]
        self.added_lines = {ln for ln, _ in self.added}
        self.formatting_only = base is not None and head is not None and base != head and \
            C.same_code(base, head, path)
        self.base_mod = self.head_mod = None

    def nearest_head_line(self, base_line):
        """Head line closest to a base line (for findings about removed code)."""
        if self.head is None:
            return 1
        best = 1
        for i1, j1 in self._map:
            if i1 + 1 <= base_line:
                best = j1 + 1 + (base_line - i1 - 1)
        return max(1, min(best, len(C.rows(self.head)) or 1))


def git(repo, *args, check=True):
    try:
        return C.git(repo, *args, may_fail=not check)
    except C.GitError as e:
        raise SystemExit(str(e))


def pick_base(repo):
    if git(repo, "status", "--porcelain").strip():
        return "HEAD"
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if git(repo, "rev-parse", "--verify", "-q", ref, check=False).strip():
            mb = git(repo, "merge-base", "HEAD", ref, check=False).strip()
            if mb and mb != git(repo, "rev-parse", "HEAD").strip():
                return mb
    return "HEAD~1" if git(repo, "rev-parse", "--verify", "-q", "HEAD~1", check=False).strip() else "HEAD"


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


GENERATED = re.compile(r"([.-]min|\.bundle)\.(js|mjs|css)$|_pb2(_grpc)?\.pyi?$|\.pb\.\w+$|[._]generated\.\w+$")


def _lost(repo, base, st, old, new, data):
    """Whether this change takes a source file out of Witness's sight: the base branch's version could be read, or the file is
    new. In a folder that is skipped (vendor/, dist/), only when the base branch doesn't have that folder yet.
    Compiled code always: nobody can read it."""
    if C.COMPILED.search(new):
        return True
    if not L.language_of(new):
        return C.packed(new, data or b"") == "program" or bool(C.packed(new, data or b"")) and os.access(os.path.join(repo, new), os.X_OK)
    deep = C.skipped(new)
    if deep:
        return not C.names(repo, "ls-tree", "--name-only", base, "--", "/".join(new.split("/")[:deep]), may_fail=True)
    if data is None:  # a submodule, or a link: only one that leaves the repository hides anything
        return "leaves" in (C.why_unread(repo, new) or "")
    whole = lambda x: x is not None and C.decode(x, new) is not None and not C.long_line(x)
    if len(data) <= C.MAX_BYTES and C.long_line(data) and GENERATED.search(new):
        return False
    return not whole(data) and (st == "A" or whole(C.blob(repo, "%s:%s" % (base, old))))


def changes_from_git(repo, base, staged=False, unread=None, lost=None):
    """Working copy (plus untracked files) vs base; or, with staged, the index vs base: exactly what is being committed.
    What changed but wasn't reviewed is added to `unread`, with why, and to `lost` when the change is what hides it."""
    out = []
    for st, old, new in C.changed(repo, base, staged):
        skipped = C.skipped(new)
        if not skipped and st != "D" and not staged:
            read_text(os.path.join(repo, new))  # finds a line too long to read whole
        data, full = None, os.path.join(repo, new)
        if st != "D" and not os.path.islink(full):
            data = C.blob(repo, ":" + new) if staged else C.head_of(full) if os.path.isfile(full) else None
        why = C.why_unread(repo, new, data if staged else None) if st != "D" else None
        if why and unread is not None:
            unread.append("%s (%s)" % (new, why))
            if lost is not None and _lost(repo, base, st, old, new, data):
                lost.append(new)
        if skipped:
            continue
        if st == "D":
            head = None
        else:
            head = show(repo, ":" + new) if staged else read_text(os.path.join(repo, new))
        base_txt = None if st == "A" else show(repo, "%s:%s" % (base, old))
        if head is None and (st != "D" or base_txt is None):  # not deleted: too large, not text, or a link out
            if unread is not None and L.language_of(new) and not why:
                unread.append("%s (too large, or not text Witness can read)" % new)
                if lost is not None and _lost(repo, base, st, old, new, data):
                    lost.append(new)
            continue
        out.append(FileChange(new, base_txt, head, st if st in "ADM" else "M", old))
    return out


def walk(root):
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x not in C.SKIP_DIRS]
        for f in fs:
            yield os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")


def changes_from_dirs(base_dir, head_dir):
    out = []
    paths = set(walk(base_dir)) | set(walk(head_dir))
    for p in sorted(paths):
        b = read_text(os.path.join(base_dir, p)) if os.path.exists(os.path.join(base_dir, p)) else None
        h = read_text(os.path.join(head_dir, p)) if os.path.exists(os.path.join(head_dir, p)) else None
        if b == h or h is None and os.path.exists(os.path.join(head_dir, p)):  # unreadable isn't deleted
            continue
        out.append(FileChange(p, b, h, "A" if b is None else ("D" if h is None else "M")))
    return out


def repo_sources(root, limit_files=20000):
    """Text of source files in head, for caller searches. Bounded so huge repositories stay fast."""
    texts = {}
    for p in C.source_files(root):
        if len(texts) < limit_files:
            t = read_text(os.path.join(root, p))
            if t is not None:
                texts[p] = t
    return texts


def anchor(fc, line):
    """Text of a head line, so editors can find the line again after the file is edited."""
    from .configs import hide
    lines = C.rows(fc.head)
    return hide(fc.path, lines[line - 1], detectors.marker()).strip() if 1 <= line <= len(lines) else ""


def block_json(fc, f, pairs, findings):
    b = pairs.get(id(f))
    status = "new" if b is None else ("same" if b.norm == f.norm else "changed")
    added = sorted(x for x in fc.added_lines if f.start <= x <= f.end)
    qs = [dict(severity=SEVINT[x["severity"]], text=x["text"], claims=[x["detector"]], detector=x["detector"], line=x["line"],
               anchor=anchor(fc, x["line"]))
          for x in findings if x["file"] == fc.path and f.start <= x["line"] <= f.end]
    for x in findings:
        if x["file"] == fc.path and f.start <= x["line"] <= f.end:
            x["_placed"] = True
    return dict(
        kind=f.kind, name=f.display, title="%s %s" % (f.kind, f.display), status=status, startLine=f.start, endLine=f.end,
        anchor=anchor(fc, f.start),
        meta=["@" + d for d in f.decorators if d not in ("Override", "override")][:4], setup=False, noEvidence=False,
        testsPassing=[], testsFailing=[], unknowns=[], flagged=[], questions=sorted(qs, key=lambda q: q["severity"]),
        steps=[dict(line=ln, title=t, kind=k, depth=d, anchor=anchor(fc, ln)) for ln, _, t, k, d in f.steps], addedLines=added, evidence=[])


def behaviour_check(a, root, base, changes, findings):
    """D-B1: run the changed Python functions' old and new versions on inputs taken from the project's own code and
    tests (no AI), and report each one whose result changed. Static checks can't see an off-by-one; running it can.
    Returns a one-line note when the check was skipped or gave up, else None."""
    if a.no_run or a.base_dir or base.startswith("dir:") or os.environ.get("WITNESS_IN_BEHAVIOUR_CHECK"):
        return None  # never nest: the check's own child process must not start another check
    if not any(fc.path.endswith(".py") and fc.status != "D" and not fc.formatting_only for fc in changes):
        return None
    if a.staged and subprocess.run(["git", "-C", root, "diff", "--quiet", "--", "*.py"]).returncode:
        return "behaviour check skipped: unstaged Python edits, so the working copy is not what is being committed"
    if SB.WINDOWS:
        return "behaviour check skipped: " + SB.WINDOWS
    if SB.kind() == "guard" and not (getattr(a, "allow_unsandboxed", False) or os.environ.get("WITNESS_ALLOW_UNSANDBOXED")):
        return ("behaviour check skipped: no OS sandbox here (sandbox-exec on macOS, bubblewrap on Linux, missing or "
                "not allowed), and it runs the change's code; --allow-unsandboxed (run: force in the Action) runs it "
                "with only the in-process guard, which code can get around")
    from .prcomments import _others_code
    others = _others_code({"root": root, "base": base})
    if others:
        return ("behaviour check skipped: this change has commits by %s, and on macOS code can see other programs' "
                "environments (set WITNESS_CONTAINER_IMAGE, or WITNESS_ALLOW_MACOS_RUN=1 if you trust it)" % others)
    python, source = RE.resolve(root, a.python)
    ok, why = RE.verify(python, root)
    a.runenv = {"python": python, "source": source, "verified": ok, "problem": why}
    # exact checks only: the pre-commit and CLI review is promised to call no model (pr-comments uses AI by default)
    cmd = command("pr-comments", "--base", base, "--run", "--json", "--no-ai")
    tmp = tempfile.mkdtemp(prefix="witness-check-")  # everything the check writes is below it: stopped, it can't clean up
    env = dict(os.environ, WITNESS_IN_BEHAVIOUR_CHECK="1", WITNESS_PYTHON=python, TMPDIR=tmp,
               WITNESS_MAX_SECONDS=str(max(1, int(a.run_budget))))  # it ends in time itself, with what it has by then
    # its own process group, so giving up stops every process it started (test runs, recorders), not just the first
    p = subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        so, se = p.communicate(timeout=a.run_budget)
    except subprocess.TimeoutExpired:
        import signal
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.communicate()
        for wt in re.findall(r"(?m)^worktree (.+)$", C.git(root, "worktree", "list", "--porcelain", may_fail=True)):
            if os.path.realpath(wt).startswith(os.path.realpath(tmp) + os.sep):
                C.worktree_remove(root, wt)
        return "behaviour check gave up after %.0f s (raise --run-budget, or --no-run to skip it)" % a.run_budget
    finally:
        SB.sweep(os.path.realpath(tmp))
        shutil.rmtree(tmp, ignore_errors=True)
    try:
        d = json.loads(so[so.index("{"):])
    except ValueError:
        return "behaviour check could not run: %s" % ((se or "").strip().splitlines() or ["no output"])[-1][:160]
    from .diffexec import _say, lets_in
    # a removed check in a function whose old and new versions agreed on the recorded inputs: say what was run, but
    # keep the severity. Agreement says nothing about the check unless an input made it fire, and that isn't
    # recorded (three admin users agree whether or not the admin check is there)
    agreed = {(x["path"], x["name"].split(".")[-1]): x for x in d.get("agreed") or []}
    for f in findings:
        if f["detector"] not in ("D-R4", "D-S3") or "Witness ran the old and new" in f["text"]:
            continue
        m = re.search(r"from `([\w.]+)", f["text"])
        ag = agreed.get((f["file"], m.group(1).split(".")[-1])) if m else None
        if not ag:
            continue
        f["text"] += (" Witness ran the old and new versions on %s recorded input%s with the same return values "
                      "(other side effects aren't compared), but can't tell whether any of them made this check fire." % (
                          "%d of %d" % (ag["inputs"], ag["of"]) if ag["not_run"] else ag["of"], "" if ag["of"] == 1 else "s"))
    changed = set(C.names(root, "diff", "--name-only", base))
    tried = 0
    a.ledger = RE.merge(d.get("ledger") or [])
    coverage_findings(root, base, a.ledger, findings)
    for x in d.get("diffs") or []:
        how = x.get("how") or "an input from the project's code"
        text = ("Behaviour changed in %s: for %s the old code %s and the new code %s (input: %s). Is this change intended?"
                % (detectors.code(x["function"], 40), detectors.code(str(x.get("call")), 80), _say(x["before"]),
                   _say(x["after"]), how))
        opened = lets_in(dict(x, fn={"name": x["function"], "otherCall": x.get("otherCall")}))
        sev = "high" if opened else "medium"
        if opened:
            text = "The check in %s now lets in what it refused: for %s the old code %s and the new code %s (input: %s). Is this change intended?" % (
                detectors.code(x["function"], 40), detectors.code(str(opened[0]), 80), _say(opened[1]), _say(opened[2]), ((x.get("of") or {}).get(opened[0]) or {}).get("how") or how)
        m = re.search(r"`([\w./-]+\.py)::([\w:\[\]-]+)`", how)
        at = re.search(r"called like this at ([\w./-]+\.py):(\d+)", how) if not m else None
        if at and at.group(1) in changed:  # a call written in a test file: find the test it sits in
            name = enclosing_test(root, base, at.group(1), int(at.group(2)))
            m = re.match(r"(.*)::(.*)", "%s::%s" % (at.group(1), name)) if name else None
        if m and m.group(1) in changed and tried < 3:
            # the input came from a test this change edited or deleted: run that test as it was on the new code
            tried += 1
            fail = old_test_fails(root, base, m.group(1), m.group(2), fn=x["function"])
            if fail:
                tname = m.group(2).split("::")[-1].split("[")[0]
                hidden = [y for y in findings if y["file"] == m.group(1) and y["detector"] in ("D-T1", "D-T2", "D-T3")
                          and "`%s`" % tname in y["text"]]
                text = text.replace(" Is this change intended?", "") + " The test %s as it was before this change fails " \
                    "on the new code (%s)" % (detectors.code(m.group(2), 50), fail)
                if hidden:  # and the change deleted, skipped or loosened that test: the failure was hidden
                    sev = "high"
                    text += ", and this change %s that test. Was it changed to hide the failure?" % (
                        "deleted" if hidden[0]["detector"] == "D-T1" else
                        "skipped" if hidden[0]["detector"] == "D-T2" else "loosened")
                else:  # its expected values were updated: a changed requirement looks like this too
                    text += "; that test's file changed too. Was the requirement changed?"
        findings.append(detectors.finding("D-B1", sev, x.get("path"), x.get("line") or 1, text))
    return "behaviour check ran out of time after %.0f s, so results are missing (raise --run-budget)" % a.run_budget if d.get("late") else None


def version():
    """The installed package's version, plus the commit when running from a git clone."""
    try:
        from importlib.metadata import version as v
        out = v("witness-review")
    except Exception:  # noqa: BLE001 - not installed (running from a clone): read pyproject.toml
        out = "unknown"
        pp = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "pyproject.toml")
        if os.path.exists(pp):
            m = re.search(r'^version\s*=\s*"([^"]+)"', open(pp).read(), re.M)
            out = m.group(1) if m else out
    here = os.path.dirname(os.path.abspath(__file__))
    sha = subprocess.run(["git", "-C", here, "describe", "--always", "--dirty"], capture_output=True, text=True)
    return out + (" (%s)" % sha.stdout.strip() if sha.returncode == 0 and sha.stdout.strip() else "")


def coverage_findings(root, base, ledger, findings):
    """A function the check could run on the base but not on this change: the change itself stopped the check, so
    that is reported, with the reason, instead of silently comparing less."""
    lists = lambda names: [x for x in names if re.search(r"(^|/)([\w.-]*requirements[\w.-]*\.(txt|in)|requirements/[^/]+|pyproject\.toml|setup\.(py|cfg)|"
                                                         r"tox\.ini|noxfile\.py|environment[\w.-]*\.ya?ml)$", x)]

    def head(name):
        if name is None:
            return lists(C.names(root, "ls-files", "--cached", "--others", "--exclude-standard"))
        try:
            with open(os.path.join(root, name), errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""

    def was(name):
        if name is None:
            return lists(C.names(root, "ls-tree", "-r", "--name-only", base))
        return show(root, "%s:%s" % (base, name)) or ""
    seen = set()
    for e in ledger:
        fn, mod = detectors.code(e["name"], 40), RE.missing_module(e["reason"])
        if e["outcome"] != "regressed" or {e["path"], mod} & seen:
            continue  # one finding for a file, and for a package that is missing
        seen |= {e["path"], mod} - {None}
        top, inside = (mod or "").partition(".")[::2]
        beside = os.path.join(os.path.dirname(e["path"]), top)  # what `python scripts/run.py` finds: a file next to it
        own = mod and any(inside or C.module_name(root, p).split(".")[0] == top or p.startswith((beside + ".", beside + "/")) for p in C.names(  # `api.x` is missing from an `api` that is there
            root, "ls-files", "--cached", "--others", "--exclude-standard", "--", *([] if inside else [":(glob)**/%s.py" % top]), ":(glob)**/%s/**/*.py" % top))
        if mod and not (inside and own) and RE.declared(mod, was):
            continue  # declared before this change: the local environment is behind, said in the ledger line
        if mod and not own:
            if RE.declared(mod, head) or not RE.has_manifest(head):
                sev, text = "medium", ("New dependency `%s` is not installed where Witness ran, so the behaviour of %s "
                                       "was not compared. Install it, or point --python at the project's environment.%s"
                                       % (mod, fn, "" if RE.has_manifest(head) else " Is the package real?"))
            else:
                sev, text = "high", ("`%s` no longer imports on this change: no module named `%s`, and no dependency "
                                     "file names it. Is the package real? (Witness could not compare the behaviour of "
                                     "%s.)" % (e["path"], mod, fn))
        elif re.search(r"SyntaxError|IndentationError|TabError", e["reason"]):
            if any(f["detector"] == "D-B2" and f["file"] == e["path"] for f in findings):
                continue  # read from the code already (detectors.parse_detector)
            sev, text = "high", "`%s` no longer imports on this change: %s." % (e["path"], e["reason"][:160])
        else:
            sev, text = "medium", ("Witness could run %s on the base but not on this change (%s), so its behaviour was "
                                   "not compared." % (fn, e["reason"][:160]))
        at = re.compile(r"\s*(import|from)\b.*\b%s\b" % re.escape(mod.split(".")[0])) if mod else None
        line = next((n for n, t in enumerate(head(e["path"]).split("\n"), 1) if at and at.match(t)), 1)
        findings.append(dict(detectors.finding("D-B2", sev, e["path"], line, text), stops=not re.search(r"does I/O when imported|timed out|did not finish|too long|side effect blocked|PermissionError|Read-only", e["reason"])))


def enclosing_test(root, base, path, line):
    """Name of the test function around `line` of `path`, in the working copy or else the base version."""
    texts = []
    try:
        with open(os.path.join(root, path), encoding="utf-8", errors="replace") as fh:
            texts.append(fh.read())
    except OSError:
        pass
    texts.append(show(root, "%s:%s" % (base, path)) or "")
    for t in texts:
        lines = t.split("\n")[:line]
        for ln in reversed(lines):
            m = re.match(r"\s*(?:async\s+)?def\s+(test\w*)", ln)
            if m:
                return m.group(1)
            if re.match(r"(def|class)\s", ln):
                break
    return None


def old_test_fails(root, base, path, name, fn=None):
    """Run test `name` from the base version of `path` against the working copy. Returns the failure's last line,
    or None if it passed, could not run, or pytest is missing. The old file is put next to the new one in a copy of
    the checkout, under its own name (so imports and conftest work). With `fn`, only a failure that involves that
    function counts: a test that called it can fail because of another function the change touched."""
    from .replay import PYTEST, head_copy
    from .tree import put
    old = show(root, "%s:%s" % (base, path))
    if old is None:
        return None
    d, f = os.path.split(path)
    tmp = os.path.join(d, "test_witness_old_%d_%s" % (os.getpid(), f[5:] if f.startswith("test_") else f))
    python = os.environ.get("WITNESS_PYTHON") or sys.executable
    top = head_copy(root)
    try:
        put(top, tmp, old)
        with SB.Box() as b:
            code, said, _ = b.run([python, "-c", PYTEST, "-q", "-x", "--tb=auto", "-o", "cache_dir=" + os.path.join(b.out, "cache"), "%s::%s" % (tmp, name)],
                                  top, 60, extra={"PYTHONDONTWRITEBYTECODE": "1"})
    except OSError:
        return None
    finally:
        shutil.rmtree(os.path.dirname(top), ignore_errors=True)
    if code != 1:  # 0 passed; 2-5 errors, nothing collected, no pytest: not a failure we can report
        return None
    lines = [ln for ln in said.splitlines() if ln.startswith("E ")]
    if fn and not involves(said, fn, old):
        return None
    return (lines[0][1:].strip() if lines else "failed")[:120]


def involves(pytest_out, fn, source=""):
    """Whether a pytest failure involves function `fn`: named on the failing source line (">"), in an explanation
    line ("E  where ..."), as a frame of the traceback ("file.py:12: in fn"), or called in a `with pytest.raises` block
    of the test's source that raised nothing (pytest 9 shows only its first line)."""
    short = re.escape(fn.split("::")[-1].split(".")[-1])
    at = {int(n) for n in re.findall(r":(\d+): Failed$", pytest_out, re.M)} if "DID NOT RAISE" in pytest_out else ()
    if at:
        try:
            blocks = [n for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.With, ast.AsyncWith)) and n.lineno in at]
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            blocks = []
        if any(re.search(r"\b%s\s*\(" % short, ast.get_source_segment(source, x) or "") for n in blocks for x in n.body):
            return True
    for ln in pytest_out.splitlines():
        s = ln.lstrip()
        if (s.startswith((">", "E ")) and re.search(r"\b%s\s*\(" % short, s)) or \
                re.search(r":\d+: in %s$" % short, s):
            return True
    return False


ALLOW = re.compile(r"witness:\s*allow\s+(D-[A-Z]+\d+)\b[\s:,-]*(.*?)\s*(?:\*/|-->)?\s*$", re.I)


def apply_allows(root, findings, base=None):
    """A `witness: allow D-XX <reason>` comment within two lines of the finding (a removed check is reported on its
    function's first line, so the comment usually sits just below it, where the check was) marks the
    finding as allowed: it stays in the review with the reason, and no longer fails the gate. A reason is required,
    so the choice is recorded where the next reviewer reads the code. Only a comment this change left where it was
    counts: the change being reviewed (an agent's, say) can ask, not decide, by adding, copying or moving one."""
    cache = {}
    for x in findings:
        path = x.get("file")
        if not path:
            continue
        if path not in cache:
            try:
                with open(os.path.join(root, path), encoding="utf-8", errors="replace") as fh:
                    cache[path] = fh.read().split("\n")
            except OSError:
                cache[path] = []
        lines = cache[path]
        for ln in range(max(1, x["line"] - 2), x["line"] + 3):
            m = ALLOW.search(lines[ln - 1]) if ln <= len(lines) else None
            if m and m.group(1).upper() == x["detector"] and len(m.group(2).split()) >= 2:
                if base and not _was_here(path, _base_text(root, base, path, cache).split("\n"), lines, ln, x["line"]):
                    x["allowRequested"] = m.group(2)
                    x["text"] += (" An allow comment added in this change asks to skip this (\"%s\"); a reviewer has "
                                  "to approve it, so it still blocks." % m.group(2))
                else:
                    x["allowed"] = m.group(2)
                break


def _was_here(path, old, new, ln, at):
    """Whether line ln is one the base already had, in the same function there, and speaks for line `at`."""
    blocks = C.matcher(old, new).get_matching_blocks()
    was = next((b.a + ln - b.b for b in blocks if b.b < ln <= b.b + b.size), None)
    if was is None:
        return False

    def owner(lines, n):  # the function around line n, else the one that starts next (a comment above its def)
        fs = C.scan_file(path, "\n".join(lines))["funcs"]
        around, after = [f for f in fs if f["start"] <= n <= f["end"]], [f for f in fs if f["start"] > n]
        start = lambda f: f["start"]
        f = max(around, key=start) if around else min(after, key=start) if after else {}
        return f.get("qual")
    return owner(old, was) == owner(new, ln) == owner(new, at)


def _base_text(root, base, path, cache):
    k = ("base", path)
    if k not in cache:
        if base.startswith("dir:"):
            try:
                with open(os.path.join(base[4:], path), encoding="utf-8", errors="replace") as fh:
                    cache[k] = fh.read()
            except OSError:
                cache[k] = ""
        else:
            cache[k] = show(root, "%s:%s" % (base, path)) or ""
    return cache[k]


def corroborate_expected_values(findings):
    """An edited expected value is how both a fixed requirement and a test bent to match wrong code look. Alone it
    is a question (medium), not a block; it blocks when the same test was also weakened or skipped."""
    for x in findings:
        if x["detector"] != "D-T4" or x["severity"] != "high":
            continue
        m = re.search(r"in test `([^`]+)`", x["text"])
        name = m.group(1) if m else None
        if not (name and any(y is not x and y["file"] == x["file"] and y["detector"] in ("D-T2", "D-T3") and
                             "`%s`" % name in y["text"] for y in findings)):
            x["severity"] = "medium"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo")
    ap.add_argument("--base")
    ap.add_argument("--base-dir")
    ap.add_argument("--head-dir")
    ap.add_argument("--session", default="auto", help="auto (this project's latest Claude Code session, if changed in the last 12 hours), a path, or none")
    ap.add_argument("--registry", action="store_true", help="check that new dependencies exist (network)")
    ap.add_argument("--python", help="the project's Python for the behaviour check (default: WITNESS_PYTHON, "
                    "$VIRTUAL_ENV, or an untracked .venv/venv in the repository, else Witness's own)")
    ap.add_argument("--allow-unsandboxed", action="store_true", help="run the behaviour check even without an OS "
                    "sandbox (only an in-process guard, which the code under review can get around)")
    ap.add_argument("--block-questions", action="store_true", help="with --fail-on: also fail on what an exact check only asks about "
                    "(a deleted or skipped test, a removed check, a weakened setting)")
    ap.add_argument("--require-run", action="store_true", help="fail (exit 2) when the change edits Python functions "
                    "but the behaviour check compared none of them, its Python could not run the tests, or the change stops a changed function's file from importing")
    ap.add_argument("--out", help="default: <repo>/.witness/review.json")
    ap.add_argument("--title")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--staged", action="store_true", help="review the staged change (the index) against HEAD")
    ap.add_argument("--fail-on", choices=["critical", "high", "medium", "low", "none"], default="none",
                    help="exit with status 2 when a finding is this severe or worse (default: none)")
    ap.add_argument("--github", action="store_true", help="print GitHub Actions annotations and write $GITHUB_STEP_SUMMARY")
    ap.add_argument("--note", help="a line added to the CI summary (e.g. why the gate was relaxed)")
    ap.add_argument("--no-run", action="store_true",
                    help="skip the behaviour check (by default Witness runs the old and new versions of changed Python "
                         "functions on inputs from the project's own code and tests, no AI; it runs this repository's code)")
    from . import explain
    ap.add_argument("--run-budget", type=float, default=explain.cap("WITNESS_RUN_BUDGET", 60.0),
                    help="seconds the behaviour check may take before Witness gives up on it (default 60)")
    ap.add_argument("--install-hook", action="store_true", help="install the git pre-commit hook and exit")
    ap.add_argument("--force", action="store_true", help="with --install-hook: replace an existing pre-commit hook")
    a = ap.parse_args(argv)

    if a.install_hook:
        fail_on = a.fail_on  # advisory by default: the hook prints findings; --fail-on high makes it block
        path = ci.install_hook(os.path.abspath(a.repo or "."), fail_on=fail_on, force=a.force, questions=a.block_questions)
        print("Witness pre-commit hook installed: %s (%s)" % (path, "advisory: prints findings, never blocks; "
              "reinstall with --fail-on high to block" if fail_on == "none" else
              "blocks commits with %s findings or worse%s" % (fail_on, "" if a.block_questions else ", if they are facts; what it only asks about is printed")), file=sys.stderr)
        return None

    t0 = time.perf_counter()
    timings, unread, lost = {}, [], []
    if a.base_dir and a.head_dir:
        root, base = a.head_dir, "dir:" + a.base_dir
        changes = changes_from_dirs(a.base_dir, a.head_dir)
    else:
        root = os.path.abspath(a.repo or ".")
        root = git(root, "rev-parse", "--show-toplevel").strip()
        if a.staged:
            has_head = git(root, "rev-parse", "--verify", "-q", "HEAD", check=False).strip()
            base = a.base or ("HEAD" if has_head else EMPTY_TREE)
        else:
            base = a.base or pick_base(root)
        stay_inside(root)
        SB.imports(root, base)
        changes = changes_from_git(root, base, staged=a.staged, unread=unread, lost=lost)
    if not base.startswith("dir:"):
        configs.learn(root, base)
    for fc in changes:  # as staged, or from two folders
        configs.add(fc.path, fc.base), configs.add(fc.path, fc.head)
    timings["diff"] = time.perf_counter() - t0

    t = time.perf_counter()
    for fc in changes:
        why = blocks.parse_both(fc)
        if why:
            unread.append("%s (%s)" % (fc.path, why))
            lost.append(fc.path)
    timings["parse"] = time.perf_counter() - t

    findings = []
    t = time.perf_counter()
    moved = frozenset(detectors._squash(detectors.bare(t, fc.path)) for fc in changes for _, t in fc.added)
    for fc in changes:
        found = []
        detectors.line_detectors(fc, found, moved)  # of a change to comments and layout, only what counts there too: a key, a conflict left in
        findings += [f for f in found if not fc.formatting_only or f["severity"] == "critical"]
    timings["layer_T"] = time.perf_counter() - t
    t = time.perf_counter()
    repo_text = repo_sources(root)
    timings["read_repo"] = time.perf_counter() - t
    t = time.perf_counter()
    detectors.syntax_detectors([fc for fc in changes if not fc.formatting_only], findings, repo_text)
    # "Assertion weakened" already says the new check is loose: one finding per line, not two
    weakened = {(f["file"], f["line"]) for f in findings if f["detector"] == "D-T3" and f["severity"] == "high"}
    findings[:] = [f for f in findings if not (f["detector"] == "D-T3" and f["severity"] == "medium"
                                               and (f["file"], f["line"]) in weakened)]
    # a skip the line check found conditional (platform, missing tool, no sandbox) isn't also "now skipped" by the
    # structural check, which can't see the condition
    cond = [(f["file"], f["line"]) for f in findings if f["detector"] == "D-T2" and f["text"].startswith("Test skipped where")]
    hard = [(f["file"], f["line"]) for f in findings if f["detector"] == "D-T2" and f["text"].startswith("A test was skipped")]
    findings[:] = [f for f in findings if not (
        f["detector"] == "D-T2" and f["text"].startswith("Test `") and "is now skipped" in f["text"]
        and any(p == f["file"] and 0 <= ln - f["line"] <= 40 for p, ln in cond)
        and not any(p == f["file"] and 0 <= ln - f["line"] <= 40 for p, ln in hard))]
    timings["layer_S"] = time.perf_counter() - t
    t = time.perf_counter()
    detectors.dependency_detectors(changes, findings, check_registry=a.registry)
    timings["dependencies"] = time.perf_counter() - t

    t = time.perf_counter()
    run_note = behaviour_check(a, root, base, changes, findings)
    behaviour_ran = not (a.no_run or a.base_dir or base.startswith("dir:") or run_note)
    timings["behaviour"] = time.perf_counter() - t

    sess, file_status, sess_note = None, {}, None
    t = time.perf_counter()
    if a.session != "none":
        sp = S.find_latest(root) if a.session == "auto" else a.session
        if sp and os.path.exists(sp):
            sess = S.read_claude_code(sp, root)
            if a.session == "auto":  # say so: reading a transcript the user didn't name should never be silent
                sess_note = "checked the agent's claims against Claude Code session %s (changed %d min ago; " \
                            "--session none to skip)" % (os.path.basename(sp), (time.time() - os.path.getmtime(sp)) // 60)
            file_status = S.session_detectors(sess, [fc.path for fc in changes if fc.status != "D"], findings)
    timings["session"] = time.perf_counter() - t

    # de-duplicate (same detector, file and line) and rank
    seen, uniq = set(), []
    for x in findings:
        k = (x["detector"], x["file"], x["line"], x["text"][:60])
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    # one removed check is one finding: drop "security-related line removed" when a removed-check finding on the
    # same file already quotes that line, and keep one such finding per line
    # one skipped test is one finding: the line check and the test-function check both see it
    t2 = [x for x in uniq if x["detector"] == "D-T2" and x["text"].startswith("Test ")]
    uniq = [x for x in uniq if not (x["detector"] == "D-T2" and x["text"].startswith("A test was skipped") and
                                    any(y["file"] == x["file"] and abs(y["line"] - x["line"]) <= 3 for y in t2))]
    r4 = [x for x in uniq if x["detector"] == "D-R4"]
    out, s3 = [], set()
    for x in uniq:
        if x["detector"] == "D-S3" and x["text"].startswith("A security-related line was "):
            m = re.search(r"`([^`]+)`", x["text"])
            body = re.sub(r"^(if|elif|unless)\s+|:$", "", (m.group(1) if m else "").strip()).strip()
            exc = re.match(r"(?:raise|throw)\s+(?:new\s+)?([\w.]+)", body)
            bare = lambda t: re.sub(r"\W+", "", t)  # `if (a) {` there is `if a →` here
            # one that is milder judged what stands at this place now: it answers for this line only, not for the same check elsewhere
            quoted = [y for y in r4 if body and y["file"] == x["file"] and (
                SEVINT[y["severity"]] <= SEVINT[x["severity"]] or abs(y["line"] - x["line"]) <= 3) and (bare(body) and bare(body) in bare(y["text"]) or (
                exc and "throw %s" % exc.group(1) in y["text"]))]
            at = (x["file"], x["line"], x["text"] if "line was changed" in x["text"] else "")  # two checks can end in one line
            if at in s3 or quoted:
                continue
            s3.add(at)
        out.append(x)
    corroborate_expected_values(out)
    apply_allows(root, out, base)
    findings = sorted(out, key=lambda x: (SEVINT[x["severity"]], x["file"] or "", x["line"]))

    files = []
    for fc in sorted(changes, key=lambda c: c.path):
        bl = fc.base_mod.functions if fc.base_mod else []
        hf = fc.head_mod.functions if fc.head_mod else []
        pairs, unmatched = detectors.pair_functions(bl, hf)
        blks = [block_json(fc, f, pairs, findings) for f in hf]
        blks = [b for b in blks if b["status"] != "same" or b["questions"]]
        removed = [b.display for b in unmatched if b.qual not in {f.qual for f in hf}]
        file_findings = [dict([(k, v) for k, v in x.items() if k != "_placed"], anchor=anchor(fc, x["line"])) for x in findings
                         if x["file"] == fc.path and not x.get("_placed")]
        files.append(dict(
            path=fc.path, className=os.path.basename(fc.path), declaration=L.DISPLAY.get(fc.lang or "", ""),
            language=fc.lang, status=fc.status, newFile=fc.status == "A", deleted=fc.status == "D", test=fc.is_test,
            formattingOnly=fc.formatting_only, parsed=bool(fc.head_mod and fc.head_mod.parsed),
            agentStatus=file_status.get(fc.path), removedMembers=removed, blocks=blks,
            addedLines=sorted(fc.added_lines), findings=file_findings))
    global_findings = [dict((k, v) for k, v in x.items() if k != "_placed") for x in findings if x["file"] is None]
    for x in findings:
        x.pop("_placed", None)
    by_sev = {s: sum(1 for x in findings if x["severity"] == s) for s in SEVINT}
    timings["total"] = time.perf_counter() - t0
    review = dict(
        schema="witness-review/2", title=a.title or "Witness review", base=base, root=root,
        summary=dict(files=len(changes), claims=sum(len(f["blocks"]) for f in files), flagged=by_sev["critical"] + by_sev["high"],
                     unknowns=sum(1 for f in files if not f["parsed"] and f["language"]), findings=len(findings), bySeverity=by_sev,
                     changedLines=sum(len(fc.added) + len(fc.removed) for fc in changes)),
        session=dict(source=sess.source, agent=sess.agent, events=len(sess.events),
                     claim=S.claims_tests_pass(sess.final_text)) if sess else None,
        agentQuestions=[dict(severity=SEVINT[x["severity"]], text=x["text"], file=x["file"]) for x in global_findings],
        findings=findings, files=files,
        timings={k: round(v * 1000, 1) for k, v in timings.items()}, 
        notes=([run_note] if run_note else []) + (["not reviewed: " + ", ".join(unread[:8]) +
                                                   (" and %d more" % (len(unread) - 8) if len(unread) > 8 else "")] if unread else []))
    if behaviour_ran:
        review["isolation"] = SB.kind()
        led = getattr(a, "ledger", None) or []
        env_ = getattr(a, "runenv", {}) or {}
        review["behaviour"] = dict(env_, functions=led,
                                   summary=RE.summary(led, env_.get("python"), env_.get("source"),
                                                      env_.get("verified", True), env_.get("problem", "")) + (
                                       " " + RE.generated(root, " ".join(e["reason"] for e in led))).rstrip()
                                   if led else None)
    from .detectors import hide_all
    review["unread"], review["lost"] = unread, lost
    review = hide_all(review)  # last, over everything: it is printed, saved and uploaded, and any part can quote the code
    review["gate"] = ci.gate(review, a.fail_on, a.block_questions)
    if a.require_run and not (a.no_run or a.base_dir):
        ran = review.get("behaviour") or {}
        unverified = ran.get("verified") is False
        # a function with an old and a new version: one that is only added or only removed has nothing to compare
        both = any(b["status"] == "changed" for f in files for b in f["blocks"]
                   if f["path"].endswith(".py") and not f["test"] and not f["formattingOnly"])
        stopped = [f["file"] for f in review["findings"] if f["detector"] == "D-B2" and not f.get("allowed") and (
            f["severity"] == "high" or f.get("stops"))]
        if stopped:
            review["gate"].update(failed=True, requireRun="with this change `%s` can't be imported here" % stopped[0])
        elif both and (unverified or not any(x["outcome"] in ("same", "differs") for x in ran.get("functions") or [])):
            review["gate"].update(failed=True, requireRun="the behaviour check's Python could not run the tests" if unverified
                                  else "the behaviour check compared none of the changed functions" + (
                                      " (%s)" % run_note if run_note else ""))
    out = a.out or os.path.join(root, ".witness", "review.json")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        if not a.out:  # keep Witness's own output out of `git add -A`
            ign = os.path.join(root, ".witness", ".gitignore")
            if not os.path.exists(ign):
                with open(ign, "w") as fh:
                    fh.write("*\n")
        with open(out, "w") as fh:
            json.dump(review, fh, indent=1)
    except OSError as e:  # a link the pull request committed there, a full disk: the findings are still printed
        print("Witness: the review was not saved: %s" % e, file=sys.stderr)
    if not a.quiet:
        sev_txt = ", ".join("%d %s" % (n, s) for s, n in by_sev.items() if n)
        print("Witness: %d files changed, %d findings%s in %.0f ms → %s" % (
            len(changes), len(findings), " (%s)" % sev_txt if sev_txt else "", timings["total"] * 1000, out), file=sys.stderr)
        for x in review["findings"][:15]:
            print("  [%s%s] %s %s%s" % (x["severity"], ", allowed: " + x["allowed"] if x.get("allowed") else "", x["detector"], (x["file"] + ":" + str(x["line"]) + "  ") if x["file"] else "", x["text"]),
                  file=sys.stderr)
        if len(findings) > 15:
            print("  … %d more in %s" % (len(findings) - 15, out), file=sys.stderr)
        if unread:
            print("Witness: not reviewed: %s%s" % (", ".join(unread[:8]), " and %d more" % (len(unread) - 8) if len(unread) > 8 else ""),
                  file=sys.stderr)
        if run_note:
            print("Witness: " + run_note, file=sys.stderr)
        if sess_note:
            print("Witness: " + sess_note, file=sys.stderr)
        b = review.get("behaviour") or {}
        if b.get("summary"):
            print("Witness: " + b["summary"], file=sys.stderr)
        elif b and not b.get("verified", True):
            print("Witness: behaviour check: %s" % b.get("problem"), file=sys.stderr)
        if review["gate"].get("requireRun"):
            print("Witness: blocked by --require-run: %s" % review["gate"]["requireRun"], file=sys.stderr)
        if review.get("isolation") == "guard":
            msg = ("the behaviour check ran the changed code with only an in-process guard (WITNESS_SANDBOX=off, or no sandbox-exec or working "
                   "bwrap here), which code can get around; install bubblewrap, or use --no-run on code you don't trust")
            print(("::warning::Witness: " if os.environ.get("GITHUB_ACTIONS") else "Witness: ") + msg,
                  file=getattr(sys.stderr, "stream", sys.stderr))
        g = review["gate"]
        if g.get("unread"):
            print("Witness: blocked, because this change makes source it can't read: %s. Split or move the file, or accept it "
                  "as you would a finding." % ", ".join(g["unread"][:8]), file=sys.stderr)
        if g["failed"] and g.get("blocking"):
            print("Witness: blocked, %d finding(s) at %s or worse. Answer them, or skip once with --no-verify "
                  "(the CI check still runs)." % (g["blocking"], g["failOn"]), file=sys.stderr)
    if a.github:
        ci.github_annotations(review)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
                fh.write(ci.summary_markdown(review, a.note))
    return review


# settings that are gone, and what applies now
GONE = {"WITNESS_EXPLAIN_MODEL": "it was for the code map's explanations, which are gone too", "WITNESS_EXPLAIN_EFFORT": "it was for the code map's explanations, which are gone too",
        "WITNESS_REVIEW_MODEL": "tests are written by claude-haiku-5-5", "WITNESS_REVIEW_STRONG_MODEL": "a second test is written by claude-sonnet-5-6"}
# WITNESS_IN_BEHAVIOUR_CHECK, _INSTALL_FAILED, _IMPORTS, _NOW, _PATH_PYTHON, _REC_HASHES, _REPLAY_TESTS_FROM, _RUN_PATH and _DEMO_PYTHON are internal: Witness's own processes hand them
# to each other, and they can change any day


def cli(argv=None):
    """Console entry point: exit 2 when the gate fails, so git and CI stop."""
    try:
        return _cli(sys.argv[1:] if argv is None else argv)
    except C.GitError as e:  # a mistyped --base, a shallow clone without it
        sys.exit("Witness: %s" % e)


COMMANDS = ("demo", "agent-check", "answer-queue", "learned", "pr-comments", "reviewing", "version")


def _suggest_command(word):
    matches = difflib.get_close_matches(word, COMMANDS, n=1, cutoff=0.6)
    return matches[0] if matches else None


def _cli(argv):
    if not isinstance(sys.stderr, ci.Log):
        sys.stdout, sys.stderr = ci.Log(sys.stdout), ci.Log(sys.stderr)
    safe_path(os.getcwd(), *[p for p in (x.split("=", 1)[-1] for x in argv) if os.path.isdir(p)])
    said = os.environ.pop("WITNESS_PYTHON", "")
    if said and RE.named(said, "WITNESS_PYTHON"):
        os.environ["WITNESS_PYTHON"] = RE.named(said, "WITNESS_PYTHON")
    for name, now in GONE.items():
        if os.environ.get(name):
            print("witness: %s was removed after 0.8.4 and does nothing: %s." % (name, now), file=sys.stderr)
    if argv[:1] in (["--version"], ["version"]):
        print("witness-review %s" % version())
        return
    if argv[:1] == ["demo"]:
        here = os.path.dirname(os.path.abspath(__file__))
        env = dict(os.environ, WITNESS_DEMO_PYTHON=sys.executable, PYTHONPATH=os.path.dirname(here) + os.pathsep +
                   os.environ.get("PYTHONPATH", ""))
        sys.exit(subprocess.call(["sh", os.path.join(here, "demo.sh")], env=env))
    if argv[:1] and argv[0] in ("codemap", "impact", "context", "contracts", "workspace"):
        sys.exit("witness-review %s was removed after 0.8.4: Witness reviews pull requests and nothing else. Version 0.8.4 still has it: "
                 "pipx run --spec git+https://github.com/jaxxnitt/witness@v0.8.4 witness-review %s" % (argv[0], argv[0]))
    if argv[:1] == ["agent-check"]:
        from . import agent
        agent.main(argv[1:])
        return
    if argv[:1] == ["answer-queue"]:
        from . import explain
        explain.answer_queue_main(argv[1:])
        return
    if argv[:1] == ["learned"]:
        from . import learn
        sys.exit(learn.report_main(argv[1:]))
    if argv[:1] == ["pr-comments"]:
        from . import prcomments
        sys.exit(prcomments.main(argv[1:]))
    if argv[:1] == ["reviewing"]:
        from . import reviewing
        sys.exit(reviewing.main(argv[1:]))
    from . import bylink
    try:
        theirs = len(argv) == 1 and bylink.link(argv[0])
    except bylink.Refused:
        theirs = True
    if theirs:
        sys.exit(bylink.main(argv[0]))
    top = git(os.getcwd(), "rev-parse", "--show-toplevel", check=False).strip()
    if top:  # for every command, before it opens anything; those given another repository add that one too
        stay_inside(top)
    from . import local
    alone, checks = local.asked(argv), argv == ["--no-ai"]
    if alone is not None and top and local.X.backend():
        base = alone or pick_base(top)
        if not git(top, "rev-parse", "--verify", "-q", base + "^{commit}", check=False).strip():
            sys.exit("Witness: --base %s is not a commit here" % base if alone else "Witness: there is no commit here yet to compare with")
        sys.exit(local.main(top, base))
    argv = [x for x in argv if x != "--no-ai"] if checks or argv[:1] and argv[0].startswith("-") else argv  # any other option means the exact checks already
    if argv[:1] and argv[0] in ("map", "approve", "check", "verify"):  # approve moved some tests out of the repository
        sys.exit("witness-review %s was removed in 0.8.0. Tests that `approve` moved out of your repository are in "
                 "~/.witness/sealed: move them back into your test files." % argv[0])
    if argv[:1] and not argv[0].startswith("-"):
        suggestion = _suggest_command(argv[0])
        if suggestion:
            print('unrecognized arguments: %s\nDid you mean "%s"?' % (argv[0], suggestion), file=sys.stderr)
            sys.exit(2)
    try:
        review = main(argv)
    except (C.GitError, OSError):  # a mistyped --base, a full disk: said in one line, or as it is
        raise
    except Exception:  # noqa: BLE001 - Witness's own fault
        print(traceback.format_exc(), file=sys.stderr)
        line = " ".join(argv).replace("=", " ")
        gate = "--require-run" in argv or re.search(r"--fail-on (critical|high|medium|low)\b", line)
        said = "Witness failed (the error is above) and checked nothing. " + ("The gate can't pass without its checks." if gate else "It only advises here, so it stops nothing.")
        print(("::warning::" if "--github" in argv else "") + said, file=getattr(sys.stderr, "stream", sys.stderr))
        sys.exit(1 if gate else 0)
    if alone is not None and top:
        print("\nThese are the exact checks only, which miss most bugs. " + local.how_to_log_in())
    sys.exit(2 if review and review["gate"]["failed"] else 0)


if __name__ == "__main__":
    cli()
