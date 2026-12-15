"""A fresh bug set, newer than the models' training data: bug fixes merged into public Python projects after a date.

A commit counts when its message says it fixes something, it changes at most 2 source files (at most 40 lines) and
it adds or changes a test. Its source change is the bug's patch, as in BugsInPy, and the test it changed must run
on the fixed commit. Writes the same layout as BugsInPy, so bench.py and baseline.py score it unchanged:

  python eval/proofs/mine.py --out DIR --since 2026-07-01 --repos https://github.com/pallets/click ...
"""
import argparse
import os
import re
import subprocess
import sys

from bench import sh

FIX = re.compile(r"\b(fix(es|ed)?|bug|regression|crash|incorrect|wrong)\b", re.I)
SKIP = re.compile(r"\b(typo|docs?|readme|changelog|ci|lint|typing|type hints?|deps?|bump|release|revert)\b", re.I)
TEST = re.compile(r"(^|/)(tests?|testing)/|(^|/)test_[^/]*\.py$|_test\.py$")


def files(repo, sha):
    out = sh(["git", "show", "--numstat", "--format=", sha], cwd=repo)
    rows = []
    for ln in out.splitlines():
        a, d, p = ln.split("\t", 2)
        rows.append((p, int(a) if a.isdigit() else 999, int(d) if d.isdigit() else 999))
    return rows


def runs(repo, sha, tests):
    """Does the changed test file run on the fixed commit (deps present, imports work)?"""
    sh(["git", "checkout", "-q", "-f", sha], cwd=repo)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([repo, os.path.join(repo, "src")]))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "--co"] + tests,
                       cwd=repo, env=env, capture_output=True, text=True, timeout=300)
    return r.returncode == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--since", required=True)
    ap.add_argument("--repos", nargs="+", required=True)
    ap.add_argument("--per-repo", type=int, default=6)
    a = ap.parse_args()
    for url in a.repos:
        name = url.rstrip("/").split("/")[-1]
        repo = os.path.join(a.work, name)
        if not os.path.isdir(repo):
            try:
                sh(["git", "clone", "-q", "--shallow-since", "2026-05-01", url, repo])
            except RuntimeError as e:
                print("%s: clone failed %s" % (name, str(e)[:100]))
                continue
        shas = sh(["git", "log", "--no-merges", "--since", a.since, "--format=%H\t%s", "HEAD"], cwd=repo).splitlines()
        pdir = os.path.join(a.out, "projects", name)
        n = 0
        for row in shas:
            sha, subject = row.split("\t", 1)
            if not FIX.search(subject) or SKIP.search(subject):
                continue
            try:
                fs = files(repo, sha)
            except RuntimeError:
                continue
            src = [(p, ad, dl) for p, ad, dl in fs if p.endswith(".py") and not TEST.search(p)]
            tests = [p for p, _, _ in fs if p.endswith(".py") and TEST.search(p)]
            other = [p for p, _, _ in fs if not p.endswith(".py") and not re.search(r"\.(md|rst|txt)$|^docs?/|changelog|news", p, re.I)]
            if not (1 <= len(src) <= 2 and tests and not other and sum(ad + dl for _, ad, dl in src) <= 40):
                continue
            try:
                if not runs(repo, sha, tests):
                    continue
                patch = sh(["git", "diff", sha + "^", sha, "--"] + [p for p, _, _ in src], cwd=repo)
            except (RuntimeError, subprocess.TimeoutExpired):
                continue
            n += 1
            bdir = os.path.join(pdir, "bugs", str(n))
            os.makedirs(bdir, exist_ok=True)
            open(os.path.join(bdir, "bug.info"), "w").write(
                'buggy_commit_id="%s^"\nfixed_commit_id="%s"\ntest_file="%s"\nsubject="%s"\n'
                % (sha, sha, ";".join(tests), subject.replace('"', "'")))
            open(os.path.join(bdir, "bug_patch.txt"), "w").write(patch)
            print("%s-%d %s %s" % (name, n, sha[:9], subject[:70]), flush=True)
            if n >= a.per_repo:
                break
        if n:
            open(os.path.join(pdir, "project.info"), "w").write('github_url="%s"\n' % url)
        print("%s: %d bugs" % (name, n), flush=True)


if __name__ == "__main__":
    main()
