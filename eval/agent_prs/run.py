"""Review every pull request in prs.json with Witness, as PROTOCOL.md says. Writes results.json.
Usage: python eval/agent_prs/run.py WORK_DIR [TOOLS_DIR]   (TOOLS_DIR: a frozen copy of tools/, default this repo's)"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def git(cwd, *a, timeout=600):
    return subprocess.run(["git"] + list(a), cwd=cwd, capture_output=True, text=True, timeout=timeout)


def fetch(work, pr):
    d = os.path.join(work, pr["repo"].replace("/", "__") + "-%d" % pr["number"])
    if not os.path.isdir(os.path.join(d, ".git")):
        os.makedirs(d, exist_ok=True)
        git(d, "init", "-q")
        git(d, "remote", "add", "origin", "https://github.com/%s.git" % pr["repo"])
    # history without file contents; contents arrive for the commits checked out or read
    r = git(d, "fetch", "-q", "--filter=blob:none", "origin", pr["head"], pr["base"], timeout=1200)
    if r.returncode:
        r = git(d, "fetch", "-q", "--filter=blob:none", "origin", "pull/%d/head" % pr["number"], pr["base"], timeout=1200)
        if r.returncode:
            raise RuntimeError("fetch failed: " + r.stderr.strip()[-200:])
    mb = git(d, "merge-base", pr["base"], pr["head"]).stdout.strip() or pr["base"]
    r = git(d, "checkout", "-q", "--force", pr["head"], timeout=1200)
    if r.returncode:
        raise RuntimeError("checkout failed: " + r.stderr.strip()[-200:])
    return d, mb


def main():
    work = sys.argv[1]
    tools = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "..", "..", "tools")
    prs = json.load(open(os.path.join(HERE, "prs.json")))["prs"]
    out_path = os.path.join(HERE, "results.json")
    done = {r["url"]: r for r in json.load(open(out_path))["results"]} if os.path.exists(out_path) else {}
    sha = git(HERE, "rev-parse", "HEAD").stdout.strip()
    for i, pr in enumerate(prs):
        if pr["url"] in done:
            continue
        rec = dict(pr)
        t = time.time()
        try:
            d, mb = fetch(work, pr)
            rj = os.path.join(work, "review-%d.json" % i)
            env = dict(os.environ, PYTHONPATH=tools)
            p = subprocess.run([sys.executable, "-m", "witness_review", "--repo", d, "--base", mb, "--session", "none",
                                "--no-run", "--quiet", "--out", rj], capture_output=True, text=True, env=env, timeout=900)
            r = json.load(open(rj))
            rec["findings"] = [{k: f.get(k) for k in ("detector", "severity", "file", "line", "text")}
                               for f in r["findings"]]
            rec["blocking"] = [f for f in rec["findings"] if f["severity"] in ("high", "critical")]
            rec["exit"] = p.returncode
        except Exception as e:  # noqa: BLE001 - recorded as an error, replaced per the protocol
            rec["error"] = str(e)[:300]
        rec["seconds"] = round(time.time() - t, 1)
        done[pr["url"]] = rec
        json.dump({"witness": sha, "results": list(done.values())}, open(out_path, "w"), indent=1)
        print("%3d %-60s %s" % (i, pr["url"][19:], rec.get("error") or "%d findings, %d blocking" % (
            len(rec["findings"]), len(rec["blocking"]))), flush=True)


if __name__ == "__main__":
    main()
