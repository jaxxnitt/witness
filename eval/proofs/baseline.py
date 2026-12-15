"""The comparison: a plain AI review of the same pull requests, the way AI review bots work at heart.

A strong model reads each diff (with 30 lines of context) and lists the bugs it sees. It is scored by the
same rules as Witness: on a bug PR, a catch is a finding inside a function the real fix changed; on a clean PR
(a correct change), every bug it reports is a false alarm.

  python eval/proofs/baseline.py --bugsinpy DIR --work DIR --cases youtube-dl:1-20 tqdm:1-9 PySnooper:1-3

Writes eval/proofs/runs-baseline/<case>.json.
"""
import argparse
import json
import os
import sys

from bench import HERE, TOOLS, functions_at, info, sh, truth, scrub

sys.path.insert(0, TOOLS)
from witness_review import codemap as C  # noqa: E402
from witness_review import explain as X  # noqa: E402

MODEL = os.environ.get("BASELINE_MODEL", "claude-sonnet-5-5")
SYSTEM = """You are an expert code reviewer. Review the pull request diff for bugs: logic errors, wrong behaviour,
crashes, regressions. Report only real bugs the change introduces, not style or suggestions.
Answer with JSON only: {"bugs": [{"file": "path", "line": <line number in the new version>, "issue": "one sentence"}]}
Use an empty list if the change looks correct."""


def where(repo, rev, path, line):
    """The function (at rev) holding path:line, or None."""
    try:
        text = sh(["git", "show", "%s:%s" % (rev, path)], cwd=repo)
    except RuntimeError:
        return None
    for fn in C.scan_file(path, text)["funcs"]:
        if fn["start"] <= line <= fn["end"]:
            return fn["qual"]
    return None


def review(repo, base, head):
    diff = sh(["git", "diff", "-U30", base, head, "--", "*.py"], cwd=repo)
    r = X.ask(repo, "Pull request diff:\n\n" + diff[:120000], system=SYSTEM, model=MODEL)
    if r.get("error"):
        return {"error": r["error"][:400], "cost": r.get("cost", 0)}
    try:
        text = r["text"]
        bugs = json.loads(text[text.index("{"):text.rindex("}") + 1]).get("bugs") or []
    except (ValueError, AttributeError):
        return {"error": "unreadable answer", "raw": r.get("text", "")[:400], "cost": r.get("cost", 0)}
    for b in bugs:
        try:
            b["function"] = where(repo, head, b.get("file", ""), int(b.get("line")))
        except (TypeError, ValueError):
            b["function"] = None
    return {"bugs": bugs, "cost": r.get("cost", 0)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bugsinpy", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--cases", nargs="+", required=True)
    a = ap.parse_args()
    runs = os.path.join(HERE, os.environ.get("BASELINE_OUT", "runs-baseline"))
    os.makedirs(runs, exist_ok=True)
    for spec in a.cases:
        proj, rng = spec.split(":")
        lo, hi = map(int, rng.split("-"))
        pdir = os.path.join(a.bugsinpy, "projects", proj)
        repo = os.path.join(a.work, proj)
        if not os.path.isdir(repo):
            sh(["git", "clone", "-q", info(os.path.join(pdir, "project.info"))["github_url"], repo])
        for n in range(lo, hi + 1):
            out = os.path.join(runs, "%s-%d.json" % (proj, n))
            bdir = os.path.join(pdir, "bugs", str(n))
            if os.path.exists(out) or not os.path.isdir(bdir):
                continue
            fixed = info(os.path.join(bdir, "bug.info")).get("fixed_commit_id", "").strip()
            patch = open(os.path.join(bdir, "bug_patch.txt")).read()
            rec = {"case": "%s-%d" % (proj, n), "model": MODEL}
            try:
                sh(["git", "checkout", "-q", "-f", fixed], cwd=repo)
                sh(["git", "clean", "-qfdx", "-e", ".witness"], cwd=repo)
                rec["truth"] = sorted("%s::%s" % x for x in functions_at(repo, truth(patch)))
                p = os.path.join(a.work, "patch-%s-%d.txt" % (proj, n))
                open(p, "w").write(patch)
                sh(["git", "apply", "-R", p], cwd=repo)
                sh(["git", "-c", "user.email=e@e", "-c", "user.name=e", "commit", "-qam", "buggy"], cwd=repo)
                buggy = sh(["git", "rev-parse", "HEAD"], cwd=repo).strip()
                rec["bug"] = review(repo, fixed, buggy)
                rec["clean"] = review(repo, buggy, fixed)
                sh(["git", "checkout", "-q", "-f", fixed], cwd=repo)
            except Exception as e:  # noqa: BLE001
                rec["error"] = str(e)[:600]
            open(out, "w").write(scrub(json.dumps(rec, indent=1), a.work))
            tn = {t.split("::")[-1] for t in rec.get("truth", [])}
            hit = [b for b in (rec.get("bug") or {}).get("bugs") or []
                   if b.get("function") and (b["function"] in tn or b["function"].split(".")[-1] in tn)]
            print("%-16s hit=%d clean-bugs=%d" % (rec["case"], len(hit),
                                                   len((rec.get("clean") or {}).get("bugs") or [])), flush=True)


if __name__ == "__main__":
    main()
