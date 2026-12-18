"""Gate and CI output: decide pass/fail from a review, print GitHub annotations, write the job summary,
and install the git pre-commit hook.

The decision is made here, by code, from the deterministic findings. An agent cannot change it: the
pre-commit hook is run by git, and the CI check is run again from scratch on the CI machine.
"""
import os
import stat
import subprocess
import sys

from .detectors import SEV

LEVELS = ("critical", "high", "medium", "low")


def gate(review, fail_on):
    """fail_on: none, or a severity; findings at that severity or worse fail the gate."""
    if not fail_on or fail_on == "none":
        return dict(failOn="none", failed=False, blocking=0)
    limit = SEV[fail_on]
    blocking = [f for f in review["findings"] if SEV[f["severity"]] <= limit and not f.get("allowed")]
    return dict(failOn=fail_on, failed=bool(blocking), blocking=len(blocking),
                allowed=sum(1 for f in review["findings"] if f.get("allowed")))


def _esc(s, prop=False):
    s = str(s).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return s.replace(":", "%3A").replace(",", "%2C") if prop else s


def github_annotations(review, out=sys.stdout):
    """One workflow command per finding; GitHub shows them on the PR's changed lines."""
    kind = {"critical": "error", "high": "error", "medium": "warning", "low": "notice"}
    for f in review["findings"]:
        props = "title=%s" % _esc("Witness %s (%s)" % (f["detector"], f["severity"]), True)
        if f.get("file"):
            props = "file=%s,line=%d,%s" % (_esc(f["file"], True), max(1, int(f.get("line") or 1)), props)
        out.write("::%s %s::%s\n" % (kind[f["severity"]], props, _esc(f["text"])))


def _n(k, word):
    return "%d %s%s" % (k, word, "" if k == 1 else "s")


def summary_markdown(review, note=None):
    g = review.get("gate") or {}
    s = review["summary"]
    by = s["bySeverity"]
    head = "### Witness: " + ("❌ blocked" if g.get("failed") else "✅ passed")
    lines = [head, "",
             "%s, %s, %s%s. %s Took %.1f s." % (
                 _n(s["files"], "file"), _n(s["changedLines"], "changed line"), _n(s["findings"], "finding"),
                 " (%s)" % ", ".join("%d %s" % (by[k], k) for k in LEVELS if by.get(k)) if s["findings"] else "",
                 "Gate: fail on **%s** or worse." % g["failOn"] if g.get("failOn", "none") != "none" else "Gate: off.",
                 review["timings"]["total"] / 1000)]
    if note:
        lines += ["", note]
    if review["findings"]:
        lines += ["", "| Severity | Check | Where | Question |", "|---|---|---|---|"]
        for f in review["findings"][:50]:
            where = "`%s:%s`" % (f["file"], f["line"]) if f.get("file") else "session"
            lines.append("| %s | %s | %s | %s |" % (f["severity"], f["detector"], where,
                                                    f["text"].replace("|", "\\|").replace("\n", " ")))
        if len(review["findings"]) > 50:
            lines.append("\n…and %d more in the review.json artifact." % (len(review["findings"]) - 50))
    lines += ["", "<sub>Findings come from deterministic checks, not a language model. "
                  "A reviewer can accept them by adding the PR label set in the workflow (default `witness-accepted`).</sub>"]
    return "\n".join(lines) + "\n"


HOOK_MARK = "# installed by witness-review --install-hook"


def install_hook(repo, fail_on="none", force=False):
    """Write <hooks dir>/pre-commit. Respects core.hooksPath. Refuses to replace a hook it did not write."""
    def git(where, *a):
        return subprocess.run(["git", "-C", where] + list(a), capture_output=True, text=True, check=True).stdout.strip()

    root = git(repo, "rev-parse", "--show-toplevel")

    def git_path(name):  # relative results are relative to the directory git ran in, here the top level
        p = git(root, "rev-parse", "--git-path", name)
        return p if os.path.isabs(p) else os.path.join(root, p)

    hooks = git_path("hooks")
    path = os.path.join(hooks, "pre-commit")
    if os.path.exists(path) and not force:
        with open(path, errors="replace") as fh:
            if HOOK_MARK not in fh.read():
                raise SystemExit("A pre-commit hook already exists at %s and was not written by Witness.\n"
                                 "Add this line to it instead, or re-run with --force to replace it:\n  %s"
                                 % (path, hook_command(fail_on)))
    os.makedirs(hooks, exist_ok=True)
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n%s\n# Checks the staged change for agent mistakes before each commit.\n"
                 "# Skip once with: git commit --no-verify (the CI check still runs).\n%s\n" % (HOOK_MARK, hook_command(fail_on)))
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    # keep review.json out of `git status` without touching the team's .gitignore
    exclude = git_path("info/exclude")
    os.makedirs(os.path.dirname(exclude), exist_ok=True)
    existing = ""
    if os.path.exists(exclude):
        with open(exclude) as fh:
            existing = fh.read()
    if ".witness/" not in existing.split():
        with open(exclude, "a") as fh:
            fh.write(("" if existing.endswith("\n") or not existing else "\n") + ".witness/\n")
    return path


def hook_command(fail_on):
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return ('PYTHONPATH="%s${PYTHONPATH:+:$PYTHONPATH}" exec "%s" -m witness_review --staged --session none --run-budget 20 --fail-on %s'
            % (pkg_parent, sys.executable, fail_on))
