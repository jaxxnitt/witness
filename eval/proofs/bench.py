"""Proof-carrying review on real bugs: BugsInPy (https://github.com/soarsmu/BugsInPy).

Each bug gives two pull requests:
  bug   - the fixed code changed into the buggy code. Witness should catch it.
  clean - the buggy code changed into the fixed code: a correct change. A "proven bug" here is a false alarm.

The truth is the set of functions the real fix changed. A finding counts as a catch when it is on one of them.

  python eval/proofs/bench.py --bugsinpy DIR --work DIR --cases youtube-dl:1-20 tqdm:1-9 [--ai]

Writes eval/proofs/runs/<case>.json; eval/proofs/report.py turns them into results.md.
"""
import argparse
import getpass
import glob
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.environ.get("WITNESS_TOOLS") or os.path.join(HERE, "..", "..", "tools")  # a frozen copy keeps edits out of a running eval


def code_id(tools=TOOLS):
    """A short fingerprint of the reviewer code a run used, so a score never mixes results from different code."""
    import hashlib
    h = hashlib.sha256()
    for f in sorted(glob.glob(os.path.join(tools, "witness_review", "*.py"))):
        h.update(os.path.basename(f).encode() + b"\0" + open(f, "rb").read())
    return h.hexdigest()[:10]


def sh(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError("%s: %s" % (cmd, (r.stderr or r.stdout)[-400:]))
    return r.stdout


def info(path):
    return dict(re.findall(r'^(\w+)\s*="?([^"\n]*)"?', open(path).read(), re.M))


def truth(patch):
    """{(file, line)} on the fixed side, from the bug's patch (buggy -> fixed)."""
    out, f, new = set(), None, 0
    for ln in patch.splitlines():
        if ln.startswith("+++ b/"):
            f = ln[6:]
        m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", ln)
        if m:
            new = int(m.group(1))
            continue
        if f is None or ln.startswith(("---", "+++")):
            continue
        if ln.startswith("+"):
            out.add((f, new))
            new += 1
        elif ln.startswith("-"):
            out.add((f, new))  # a removed line sits next to this one
        else:
            new += 1
    return out


def functions_at(repo, lines):
    """Names of the functions (at the checked-out commit) that contain any of the lines."""
    sys.path.insert(0, TOOLS)
    from witness_review import codemap as C
    names = set()
    for f in {p for p, _ in lines}:
        text = open(os.path.join(repo, f)).read() if os.path.exists(os.path.join(repo, f)) else ""
        for fn in C.scan_file(f, text)["funcs"]:
            if any(p == f and fn["start"] <= ln <= fn["end"] for p, ln in lines):
                names.add((f, fn["qual"]))
        # A changed module-level constant (a regex, a table) is a change to every function in the file that uses it.
        funcs = C.scan_file(f, text)["funcs"]
        rows = text.splitlines()
        for p, ln in lines:
            if p != f or ln < 1 or ln > len(rows) or any(fn["start"] <= ln <= fn["end"] for fn in funcs):
                continue
            m = re.match(r"([A-Za-z_]\w*)\s*=", rows[ln - 1])
            if not m:
                continue
            for fn in funcs:
                if re.search(r"\b%s\b" % m.group(1), "\n".join(rows[fn["start"] - 1:fn["end"]])):
                    names.add((f, fn["qual"]))
    return names


def drop_disputed(repo, f, fixed):
    """Remove from the (pre-fix) test file f every test function the fix changed or removed. Those encode the behaviour
    the fix disputes: kept, they assert the buggy behaviour, so the correct code would fail its own tests (no real
    repository is like that); taken from after the fix, they would give the answer away. Tests the fix left alone stay."""
    sys.path.insert(0, TOOLS)
    from witness_review import codemap as C
    if not f.endswith(".py"):
        return
    path = os.path.join(repo, f)
    old = open(path).read()
    new = sh(["git", "show", "%s:%s" % (fixed, f)], cwd=repo, check=False)
    rows, nrows = old.splitlines(), new.splitlines()
    nf = {x["qual"]: "\n".join(nrows[x["start"] - 1:x["end"]]) for x in C.scan_file(f, new)["funcs"]}
    cut = []
    for x in C.scan_file(f, old)["funcs"]:
        if not x["name"].startswith("test"):
            continue
        body = "\n".join(rows[x["start"] - 1:x["end"]])
        if nf.get(x["qual"]) != body:
            start = x["start"]
            while start > 1 and rows[start - 2].lstrip().startswith("@"):  # its decorators go with it
                start -= 1
            cut.append((start, x["end"]))
    for a, b in sorted(cut, reverse=True):
        del rows[a - 1:b]
    if cut:
        open(path, "w").write("\n".join(rows) + "\n")


def review(repo, base, ai, tests_from=None, judge=False):
    env = dict(os.environ, PYTHONPATH=TOOLS, WITNESS_REVIEW_PATHSPEC="*.py",
               WITNESS_REPLAY_TESTS_FROM=tests_from or "",  # tests from before the fix: its own test can't help
               WITNESS_TEST_CMD="PYTHONPATH=.:src %s -m pytest -q -x -p no:cacheprovider {file}" % (
                   os.environ.get("WITNESS_PYTHON") or sys.executable))
    t0 = time.time()
    out = subprocess.run([sys.executable, "-m", "witness_review", "pr-comments", "--base", base, "--run", "--json"] +
                       (["--ai"] if ai else []) + (["--judge"] if judge else []), cwd=repo, env=env,
                       capture_output=True, text=True)
    try:
        d = json.loads(out.stdout[out.stdout.index("{"):])
    except ValueError:
        return {"error": (out.stderr or out.stdout)[-600:], "seconds": round(time.time() - t0, 1)}
    d["seconds"] = round(time.time() - t0, 1)
    d["log"] = out.stderr[-2000:]
    return d


def found(d):
    """[(kind, path, function)] of the findings that claim a bug or a changed behaviour."""
    out = [("diff", None, x["function"]) for x in d.get("diffs") or []]
    ai = d.get("ai") or {}
    out += [("proven", None, x["function"]) for x in ai.get("proven") or []]
    out += [("edge", None, x["function"]) for x in ai.get("edges") or []]
    return out


def scrub(text, work):
    """No local paths in published results."""
    text = text.replace(os.path.abspath(work), "<work>").replace(os.path.expanduser("~"), "<home>")
    text = re.sub(r"(/private)?/var/folders/[^'\"\s]*?/T/", "<tmp>/", text)
    return text.replace(getpass.getuser(), "<user>")


def parallel(a, runs):
    """Split the cases over a.jobs worker processes. Each worker has its own clone of every project (a local clone
    of the shared one, so no network), because a case checks out commits and edits files in its repo."""
    todo = []
    for spec in a.cases:
        proj, rng = spec.split(":")
        lo, hi = map(int, rng.split("-"))
        todo += [(proj, n) for n in range(lo, hi + 1)
                 if not os.path.exists(os.path.join(runs, "%s-%d.json" % (proj, n)))]
    for proj in {p for p, _ in todo}:
        shared = os.path.join(a.work, proj)
        if not os.path.isdir(shared):
            url = info(os.path.join(a.bugsinpy, "projects", proj, "project.info"))["github_url"]
            sh(["git", "clone", "-q", url, shared])
    jobs = min(a.jobs, len(todo))
    procs = []
    for i in range(jobs):
        mine = todo[i::jobs]
        if not mine:
            continue
        wdir = os.path.join(a.work, "w%d" % i)
        os.makedirs(wdir, exist_ok=True)
        for proj in {p for p, _ in mine}:
            if not os.path.isdir(os.path.join(wdir, proj)):
                sh(["git", "clone", "-q", os.path.join(a.work, proj), os.path.join(wdir, proj)])
        cmd = [sys.executable, os.path.abspath(__file__), "--bugsinpy", a.bugsinpy, "--work", wdir,
               "--cases"] + ["%s:%d-%d" % (p, n, n) for p, n in mine] + ["--out", os.path.basename(runs)] + \
              (["--ai"] if a.ai else []) + (["--judge"] if a.judge else [])
        procs.append(subprocess.Popen(cmd))
    return max([p.wait() for p in procs] or [0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bugsinpy", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--cases", nargs="+", required=True, help="project:first-last")
    ap.add_argument("--ai", action="store_true")
    ap.add_argument("--judge", action="store_true", help="judge behaviour changes found by running code")
    ap.add_argument("--out", help="folder name under eval/proofs (default runs or runs-ai)")
    ap.add_argument("--jobs", type=int, default=1, help="review this many cases at once, each in its own clone")
    a = ap.parse_args()
    runs = os.path.join(HERE, a.out or "runs" + ("-ai" if a.ai else ""))
    os.makedirs(runs, exist_ok=True)
    if a.jobs > 1:
        return parallel(a, runs)
    for spec in a.cases:
        proj, rng = spec.split(":")
        lo, hi = map(int, rng.split("-"))
        pdir = os.path.join(a.bugsinpy, "projects", proj)
        url = info(os.path.join(pdir, "project.info"))["github_url"]
        repo = os.path.join(a.work, proj)
        if not os.path.isdir(repo):
            sh(["git", "clone", "-q", url, repo])
        for n in range(lo, hi + 1):
            out = os.path.join(runs, "%s-%d.json" % (proj, n))
            if os.path.exists(out):
                continue
            bdir = os.path.join(pdir, "bugs", str(n))
            if not os.path.isdir(bdir):
                continue
            bi = info(os.path.join(bdir, "bug.info"))
            fixed = bi.get("fixed_commit_id", "").strip()
            patch = open(os.path.join(bdir, "bug_patch.txt")).read()
            rec = {"case": "%s-%d" % (proj, n), "fixed": fixed, "code": code_id(),
                   "models": {k: os.environ[k] for k in ("WITNESS_JUDGE_MODEL", "WITNESS_LEAD_MODEL") if k in os.environ}}
            try:
                sh(["git", "checkout", "-q", "-f", fixed], cwd=repo)
                sh(["git", "clean", "-qfdx", "-e", ".witness"], cwd=repo)
                rec["truth"] = sorted("%s::%s" % x for x in functions_at(repo, truth(patch)))
                p = os.path.join(a.work, "patch-%s-%d.txt" % (proj, n))
                open(p, "w").write(patch)
                # The fix commit's own tests (written after the bug was found) must not be visible to any step:
                # put every test file the fix touched back to how it was before the fix.
                git = ["git", "-c", "user.email=e@e", "-c", "user.name=e"]
                rolled = []
                for f in sh(["git", "diff", "--name-only", fixed + "^", fixed], cwd=repo).split():
                    if "test" not in f.lower():
                        continue
                    rolled.append(f)
                    if sh(["git", "cat-file", "-t", "%s^:%s" % (fixed, f)], cwd=repo, check=False).strip():
                        sh(["git", "checkout", "-q", fixed + "^", "--", f], cwd=repo)
                        drop_disputed(repo, f, fixed)
                    else:
                        sh(["git", "rm", "-q", "-f", "--", f], cwd=repo)
                sh(git + ["commit", "-q", "--allow-empty", "-am", "fixed, tests from before the fix"], cwd=repo)
                fixed_ot = sh(["git", "rev-parse", "HEAD"], cwd=repo).strip()
                # test files are already as they were before the fix, so leave the patch's test hunks out
                sh(["git", "apply", "-R"] + ["--exclude=" + f for f in rolled] + [p], cwd=repo)
                sh(git + ["commit", "-qam", "buggy", "--allow-empty"], cwd=repo)
                buggy = sh(["git", "rev-parse", "HEAD"], cwd=repo).strip()
                rec["bug"] = review(repo, fixed_ot, a.ai, fixed_ot, a.judge)     # head = buggy, base = fixed
                sh(["git", "checkout", "-q", "-f", fixed_ot], cwd=repo)
                rec["clean"] = review(repo, buggy, a.ai, fixed_ot, a.judge)      # head = fixed, base = buggy
            except Exception as e:  # noqa: BLE001 - recorded, the run goes on
                rec["error"] = str(e)[:600]
            open(out, "w").write(scrub(json.dumps(rec, indent=1), a.work))
            tn = {t.split("::")[-1] for t in rec.get("truth", [])}
            hit = [f for f in found(rec.get("bug") or {}) if f[2] in tn or f[2].split(".")[-1] in tn]
            fa = [f for f in found(rec.get("clean") or {}) if f[0] == "proven"]
            print("%-16s truth=%s bug:%s clean:%s %s" % (rec["case"], sorted(tn)[:3], [f[0] for f in hit],
                                                         [f[0] for f in fa], rec.get("error", "")[:120]), flush=True)


if __name__ == "__main__":
    main()
