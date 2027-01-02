"""Gate and CI output: decide pass/fail from a review, print GitHub annotations, write the job summary,
and install the git pre-commit hook.

The decision is made here, by code, from the deterministic findings. An agent cannot change it: the
pre-commit hook is run by git, and the CI check is run again from scratch on the CI machine.
"""
import os
import re
import stat
import subprocess
import sys

from . import hook_line
from .detectors import SEV, hide

LEVELS = ("critical", "high", "medium", "low")


def fact(f):
    """Whether an exact check's finding is a fact (a file that no longer parses, a committed key, a package that doesn't exist, an old test that
    fails and was turned off). The others show a line and ask: correct code does the same, so a person answers, not the gate."""
    return f["severity"] == "critical" or f["severity"] == "high" and f.get("detector") in ("D-B1", "D-B2")


def gate(review, fail_on, questions=False):
    """fail_on: none, or a severity; facts at that severity or worse fail the gate (with `questions`, all findings do), and so does source that this
    change puts out of Witness's sight: nobody knows what is in it."""
    if not fail_on or fail_on == "none":
        return dict(failOn="none", failed=False, blocking=0)
    limit = SEV[fail_on]
    bad = [f for f in review["findings"] if SEV[f["severity"]] <= limit and not f.get("allowed")]
    blocking = [f for f in bad if questions or fact(f)]
    lost = review.get("lost") or []
    return dict(failOn=fail_on, failed=bool(blocking or lost), blocking=len(blocking), asks=len(bad) - len(blocking), unread=lost,
                allowed=sum(1 for f in review["findings"] if f.get("allowed")))


def _esc(s, prop=False):
    s = str(s).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return s.replace(":", "%3A").replace(",", "%2C") if prop else s


def tell(text, stream=None):
    """A command of Witness's own to GitHub's runner, past the filter below; what the pull request wrote in it is escaped."""
    stream = stream or sys.stdout
    print(hide(text), file=getattr(stream, "stream", stream))


class Log:
    """stdout or stderr without the secrets Witness recognises. In GitHub Actions a line starting with "::" is a command
    to the runner: text from the pull request (a file name, an error message) can't give one. Witness's own go to the
    stream behind it."""
    def __init__(self, stream):
        self.stream = stream

    def write(self, s):
        s = hide(s)
        if not os.environ.get("GITHUB_ACTIONS"):
            return self.stream.write(s)
        return self.stream.write(re.sub(r"(^|[\r\n])(\s*)::", r"\1\2: :", s).replace("##[", "# #["))

    def __getattr__(self, name):
        return getattr(self.stream, name)


def github_annotations(review, out=None):
    """One workflow command per finding; GitHub shows them on the PR's changed lines."""
    out = out or getattr(sys.stdout, "stream", sys.stdout)
    kind = {"critical": "error", "high": "error", "medium": "warning", "low": "notice"}
    for f in review["findings"]:
        props = "title=%s" % _esc("Witness %s (%s)" % (f["detector"], f["severity"]), True)
        if f.get("file"):
            props = "file=%s,line=%d,%s" % (_esc(f["file"], True), max(1, int(f.get("line") or 1)), props)
        out.write("::%s %s::%s\n" % (kind[f["severity"]] if fact(f) else kind[f["severity"]].replace("error", "warning"), props, _esc(f["text"])))
    for p in (review.get("gate") or {}).get("unread") or []:
        out.write("::error file=%s::%s\n" % (_esc(p, True), "Witness could not read this file, so fail-on fails the check."))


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
                 "Gate: fail on **%s** or worse." % g["failOn"] if g.get("failOn", "none") != "none" else "" if g.get("requireRun") else "Gate: off.",
                 review["timings"]["total"] / 1000)]
    if not s["files"] and review.get("unread") and not g.get("failed"):
        lines[0] = "### Witness: nothing it could review"
    if g.get("requireRun"):
        lines += ["", "**Blocked by `require-run`:** %s." % g["requireRun"]]
    if g.get("asks"):
        lines += ["", "%s for a person to answer: %s not make the check fail (`block-questions: \"true\"` changes that)." % (
            _n(g["asks"], "question"), "it does" if g["asks"] == 1 else "they do")]
    if review.get("unread"):
        lines += ["", "**Not reviewed:** %s%s.%s" % (
            ", ".join("`%s`" % x.replace("`", "'") for x in review["unread"][:8]), " and %d more" % (len(review["unread"]) - 8) if len(review["unread"]) > 8 else "",
            " This change makes source Witness can't read, so with `fail-on` set the check fails." if g.get("unread") else "")]
    if note:
        lines += ["", note]
    if review["findings"]:
        lines += ["", "| Severity | Check | Where | Question |", "|---|---|---|---|"]
        for f in review["findings"][:50]:
            where = "`%s:%s`" % (f["file"].replace("`", "'").replace("|", "\\|"), f["line"]) if f.get("file") else "session"
            lines.append("| %s | %s | %s | %s |" % (f["severity"], f["detector"], where,
                                                    f["text"].replace("|", "\\|").replace("\n", " ")))
        if len(review["findings"]) > 50:
            lines.append("\n…and %d more in the review.json artifact." % (len(review["findings"]) - 50))
    lines += ["", "<sub>Findings come from deterministic checks, not a language model. "
                  "A reviewer can accept them by adding the PR label set in the workflow (default `witness-accepted`).</sub>"]
    return "\n".join(lines) + "\n"


HOOK_MARK = "# installed by witness-review --install-hook"


def install_hook(repo, fail_on="none", force=False, questions=False):
    """Write <hooks dir>/pre-commit. Respects core.hooksPath. Refuses to replace a hook it did not write."""
    def git(where, *a):  # the user's own settings: where *their* hooks live (Witness's own git runs without hooks)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
        return subprocess.run(["git", "-C", where] + list(a), capture_output=True, text=True, check=True,
                              env=env).stdout.strip()

    root = git(repo, "rev-parse", "--show-toplevel")

    def git_path(name):  # relative results are relative to the directory git ran in, here the top level
        p = git(root, "rev-parse", "--git-path", name)
        return p if os.path.isabs(p) else os.path.join(root, p)

    hooks = git_path("hooks")
    path, line = os.path.join(hooks, "pre-commit"), hook_command(fail_on, questions)
    if os.path.exists(path) and not force:
        with open(path, errors="replace") as fh:
            if HOOK_MARK not in fh.read():
                raise SystemExit("A pre-commit hook already exists at %s and was not written by Witness.\n"
                                 "Add this line to it instead, or re-run with --force to replace it:\n  %s"
                                 % (path, line))
    os.makedirs(hooks, exist_ok=True)
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n%s\n# Checks the staged change for agent mistakes before each commit.\n"
                 "# Skip once with: git commit --no-verify (the CI check still runs).\n%s\n" % (HOOK_MARK, line))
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


def hook_command(fail_on, questions=False):
    return "exec " + hook_line("--staged", "--session", "none", "--run-budget", "20", "--fail-on", fail_on, *["--block-questions"] * questions)
