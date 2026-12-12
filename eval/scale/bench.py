"""Scale benchmark for the code map and change review on large real codebases. Uses no AI.

  python eval/scale/bench.py REPO_DIR... [--commits 10] [--out eval/scale/results.json]

For each repository: build the whole map (time, memory, size), then replay its most recent commits one by one
(checkout, incremental rebuild, review against the parent) and measure what a reviewer would need:
  - tokens to give an AI the whole repository        (all source text / 4)
  - tokens to give it the changed files plus the diff (what AI review tools usually send)
  - tokens in Witness's context pack                 (changed functions, their call sites, the tests reaching them)
  - call sites of changed functions in files the diff does not show (what a diff-only reviewer cannot see)
"""
import argparse
import json
import os
import random
import resource
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
from witness_review import codemap as C  # noqa: E402


def git(root, *a):
    return subprocess.run(["git", "-C", root] + list(a), capture_output=True, text=True).stdout


def rss_mb():
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(r / (1024 * 1024) if sys.platform == "darwin" else r / 1024)


def sample_edges(g, k, rng):
    """k random cross-file call links, with the calling line, for a by-hand accuracy check."""
    out = []
    edges = [(a, b) for (a, b), w in g.edges.items() if w > 0 and g.nodes[a].get("path") != g.nodes[b].get("path")]
    for a, b in rng.sample(edges, min(k, len(edges))):
        sites = C._call_sites(g, a, b)
        lines = C._lines(g.root, g.nodes[a]["path"])
        line = lines[sites[0] - 1].strip()[:140] if sites and sites[0] <= len(lines) else ""
        out.append({"caller": C._where(g, a), "line": line, "target": C._where(g, b)})
    return out


def bench(root, n_commits, rng):
    name = os.path.basename(root.rstrip("/"))
    head = git(root, "rev-parse", "HEAD").strip()
    C._SCAN_CACHE.clear()
    t0 = time.time()
    g = C.build(root)
    t_build = time.time() - t0
    repo_chars = sum(os.path.getsize(os.path.join(root, p)) for p in g.files)
    t0 = time.time()
    page = C.render_html(C.to_json(g, None, embed_sources=True))
    t_page = time.time() - t0
    res = {"repo": name, "head": head[:10], "files": g.stats["files"], "loc": g.stats["loc"],
           "functions": g.stats["functions"], "calls": g.stats["calls"], "buildSeconds": round(t_build, 1),
           "pageSeconds": round(t_page, 1), "pageMB": round(len(page) / 1e6, 1), "repoTokens": repo_chars // 4,
           "edgeSample": sample_edges(g, 8, rng), "commits": []}
    shas = git(root, "log", "--no-merges", "--format=%H", "-n", str(n_commits + 5)).split()
    try:
        for sha in shas:
            if len(res["commits"]) >= n_commits:
                break
            if not git(root, "rev-parse", "--verify", "-q", sha + "~1").strip():
                continue
            subprocess.run(["git", "-C", root, "checkout", "-q", "--detach", sha], check=True)
            t0 = time.time()
            g = C.build(root)
            t_rebuild = time.time() - t0
            t0 = time.time()
            rv = C.review(g, sha + "~1")
            t_review = time.time() - t0
            if not rv["files"]:
                continue
            code = [i for i in rv["changedFns"] if not g.nodes[i].get("test")]
            if not code:
                continue
            diff = git(root, "diff", sha + "~1", sha, "--", *sorted({g.nodes[i]["path"] for i in rv["changedFns"]}))
            files_chars = sum(os.path.getsize(os.path.join(root, p)) for p in
                              {g.nodes[i]["path"] for i in rv["changedFns"]} if os.path.exists(os.path.join(root, p)))
            pack, st = C.context_pack(g, rv, budget=10 ** 9)
            untested = [i for i in code if g.nodes[i]["status"] != "D" and not g.nodes[i].get("reachedBy")]
            res["commits"].append({
                "sha": sha[:10], "subject": git(root, "log", "-1", "--format=%s", sha).strip()[:80],
                "files": rv["files"], "changedFns": len(code), "impacted": rv["impacted"],
                "untested": len(untested), "callersOutsideDiff": st["callersOutsideDiff"],
                "rebuildSeconds": round(t_rebuild, 2), "reviewSeconds": round(t_review, 2),
                "tokensDiffOnly": len(diff) // 4, "tokensFilesAndDiff": (files_chars + len(diff)) // 4,
                "tokensPack": st["tokens"]})
            print("  %s %s: %d fns, %d outside-diff callers, pack %d tok, %.1fs" % (
                name, sha[:8], len(code), st["callersOutsideDiff"], st["tokens"], t_rebuild + t_review), flush=True)
    finally:
        subprocess.run(["git", "-C", root, "checkout", "-q", "--detach", head])
    res["peakMemoryMB"] = rss_mb()
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repos", nargs="+")
    ap.add_argument("--commits", type=int, default=10)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json"))
    a = ap.parse_args()
    rng = random.Random(42)
    out = []
    for r in a.repos:
        print("== %s" % r, flush=True)
        out.append(bench(os.path.abspath(r), a.commits, rng))
        x = out[-1]
        print("   %d files, %d lines, %d functions, %d calls linked, map %.1fs, page %.1f MB, %d MB peak" % (
            x["files"], x["loc"], x["functions"], x["calls"], x["buildSeconds"], x["pageMB"], x["peakMemoryMB"]),
            flush=True)
        with open(a.out, "w") as fh:
            json.dump(out, fh, indent=1)


if __name__ == "__main__":
    main()
