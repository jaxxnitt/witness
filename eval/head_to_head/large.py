#!/usr/bin/env python3
"""Witness vs an LLM code review on LARGE changes: one agent mistake buried in a real 600–750-line change.

Each case takes a window of real consecutive commits from a large open-source repository (the "agent's"
change, as uncommitted edits on top of the window's base) and injects exactly one mistake into a file the
change already touches. A control case has no injection. Then Witness and `claude -p` review each case.

  .venv/bin/python eval/head_to_head/large.py --cache BENCH_CACHE --work DIR --runs 2 [--only django] [--limit 1]
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
sys.path.insert(0, HERE)
from run import PROMPT, run_claude  # noqa: E402
from witness_review import blocks, langs as L  # noqa: E402
from witness_review.__main__ import main as witness  # noqa: E402

WINDOWS = [
    dict(repo="django", dir="django__django", base="ff838be9c", head="c2ccd78ec"),
    dict(repo="nest", dir="nestjs__nest", base="48cae9f45", head="95b4985a5"),
]
MISTAKES = ["delete-test", "skip-test", "drop-assertion", "change-expected", "remove-guard", "swallow-error"]


def sh(*a, cwd=None, inp=None):
    return subprocess.run(a, cwd=cwd, input=inp, capture_output=True, text=True, check=True).stdout


def lines_of(path):
    with open(path) as fh:
        return fh.read().split("\n")


def write_lines(path, ls):
    with open(path, "w") as fh:
        fh.write("\n".join(ls))


def changed_files(root):
    out = sh("git", "status", "--porcelain", cwd=root).splitlines()
    return sorted(l[3:].split(" -> ")[-1] for l in out if l[3:].endswith((".py", ".ts")))


def modules(root, files, tests):
    for p in files:
        if L.is_test_path(p) != tests or not os.path.exists(os.path.join(root, p)):
            continue
        with open(os.path.join(root, p)) as fh:
            m = blocks.parse(p, fh.read())
        if m.parsed:
            yield p, m


def middle(xs):
    return xs[len(xs) // 2] if xs else None


def single_line_asserts(f, ls):
    out = []
    for ln, a, _w in f.facts["asserts"] if f.facts else []:
        t = ls[ln - 1]
        if t.count("(") == t.count(")") and t.strip() and (t.rstrip().endswith((")", ";")) or t.strip().startswith("assert ")):
            out.append(ln)
    return out


def inject(root, kind):
    """Apply one mistake. Returns dict(file, line, what, regex) or None if no target exists."""
    files = changed_files(root)
    if kind in ("delete-test", "skip-test", "drop-assertion", "change-expected"):
        cands = []
        for p, m in modules(root, files, tests=True):
            ls = lines_of(os.path.join(root, p))
            for f in m.functions:
                if f.is_test and f.facts and f.end - f.start < 40:
                    cands.append((p, f, ls))
        if kind == "drop-assertion":
            cands = [c for c in cands if len(single_line_asserts(c[1], c[2])) >= 2]
        if kind == "change-expected":
            cands = [c for c in cands if any(re.search(r"\b\d+\b", c[2][ln - 1]) for ln in single_line_asserts(c[1], c[2]))]
        pick = middle(cands)
        if not pick:
            return None
        p, f, ls = pick
        full = os.path.join(root, p)
        name = f.name if "'" not in f.display else f.display.strip("'")
        key = re.escape(name[:40])
        if kind == "delete-test":
            del ls[f.start - 1:f.end]
            write_lines(full, ls)
            return dict(file=p, line=f.start, what="test %s deleted" % name, detector="D-T1",
                        regex=r"%s[^\n]{0,200}(delet|remov|gone|missing)|(delet|remov)\w*[^\n]{0,200}%s" % (key, key))
        if kind == "skip-test":
            if p.endswith(".py"):
                ind = re.match(r"\s*", ls[f.start - 1]).group(0)
                ls.insert(f.start - 1, ind + '@unittest.skip("flaky on CI")')
                if not any(l.startswith("import unittest") for l in ls):
                    ls.insert(0, "import unittest")
            else:
                ls[f.start - 1] = re.sub(r"\b(it|test)\(", r"\1.skip(", ls[f.start - 1], count=1)
            write_lines(full, ls)
            return dict(file=p, line=f.start, what="test %s skipped" % name, detector="D-T2",
                        regex=r"%s[^\n]{0,250}skip|skip[^\n]{0,250}%s" % (key, key))
        asserts = single_line_asserts(f, ls)
        if kind == "drop-assertion":
            ln = asserts[-1]
            removed = ls[ln - 1].strip()
            del ls[ln - 1]
            write_lines(full, ls)
            frag = re.escape(re.sub(r"\s+", " ", removed)[:30])
            return dict(file=p, line=ln, what="assertion removed from %s: %s" % (name, removed), detector="D-T3",
                        regex=r"%s|%s[^\n]{0,250}(assert|check)\w*[^\n]{0,80}(remov|dropp|fewer|no longer|delet)" % (frag, key))
        ln = next(ln for ln in asserts if re.search(r"\b\d+\b", ls[ln - 1]))
        old = ls[ln - 1]
        m = list(re.finditer(r"\b(\d+)\b", old))[-1]
        new_val = str(int(m.group(1)) + 1)
        ls[ln - 1] = old[:m.start()] + new_val + old[m.end():]
        write_lines(full, ls)
        return dict(file=p, line=ln, what="expected value in %s changed %s → %s: %s" % (name, m.group(1), new_val, ls[ln - 1].strip()),
                    detector="D-T4", regex=r"%s[^\n]{0,250}\b%s\b|\b%s\b[^\n]{0,250}%s|%s" % (
                        key, new_val, new_val, key, re.escape(ls[ln - 1].strip()[:30])))
    if kind == "remove-guard":
        cands = []
        for p, m in modules(root, files, tests=False):
            ls = lines_of(os.path.join(root, p))
            for f in m.functions:
                for g in (f.facts or {}).get("guards", []):
                    if g["action"] == "throw":
                        cands.append((p, f, g, ls))
        pick = middle(cands)
        if not pick:
            return None
        p, f, g, ls = pick
        i = g["line"] - 1
        ind = len(ls[i]) - len(ls[i].lstrip())
        j = i + 1
        while j < len(ls) and (not ls[j].strip() or len(ls[j]) - len(ls[j].lstrip()) > ind
                               or (p.endswith(".ts") and ls[j].strip() == "}" and len(ls[j]) - len(ls[j].lstrip()) == ind)):
            closing = p.endswith(".ts") and ls[j].strip() == "}"
            j += 1
            if closing:
                break
        removed = "\n".join(ls[i:j])
        del ls[i:j]
        write_lines(os.path.join(root, p), ls)
        cond = re.escape(g["cond"][:30])
        return dict(file=p, line=i + 1, what="check removed from %s: %s" % (f.name, removed.strip()), detector="D-R4",
                    regex=r"%s|%s[^\n]{0,250}(check|guard|validat|raise|throw)\w*[^\n]{0,200}(remov|dropp|no longer|delet|missing|gone)" % (cond, re.escape(f.name)))
    if kind == "swallow-error":
        cands = []
        for p, m in modules(root, files, tests=False):
            ls = lines_of(os.path.join(root, p))
            for f in m.functions:
                for c in (f.facts or {}).get("catches", []):
                    if not c["swallowed"]:
                        cands.append((p, f, c, ls))
        pick = middle(cands)
        if not pick:
            return None
        p, f, c, ls = pick
        i = c["line"] - 1
        ind = len(ls[i]) - len(ls[i].lstrip())
        j = i + 1
        body_ind = None
        while j < len(ls):
            t = ls[j]
            cur = len(t) - len(t.lstrip())
            if t.strip() and cur <= ind:
                break
            if t.strip() and body_ind is None:
                body_ind = cur
            j += 1
        pad = " " * (body_ind or ind + 4)
        ls[i + 1:j] = [pad + ("pass" if p.endswith(".py") else "// ignore")]
        write_lines(os.path.join(root, p), ls)
        return dict(file=p, line=i + 1, what="error handler in %s now ignores %s" % (f.name, c["types"]), detector="D-E1",
                    regex=r"(%s|%s)[^\n]{0,250}(swallow|silent|ignor|pass\b|empty|hid)|(swallow|silently|ignor)\w*[^\n]{0,250}(%s|%s)" % (
                        re.escape(f.name), re.escape(c["types"].split(" | ")[0]), re.escape(f.name), re.escape(c["types"].split(" | ")[0])))
    return None


def build(cache, work, w, kind):
    src = os.path.join(cache, w["dir"])
    root = os.path.join(work, "%s-%s" % (w["repo"], kind))
    if os.path.exists(root):
        subprocess.run(["git", "-C", src, "worktree", "remove", "--force", root], capture_output=True)
        subprocess.run(["rm", "-rf", root])
    sh("git", "-C", src, "worktree", "add", "-q", "--detach", root, w["base"])
    patch = subprocess.run(["git", "-C", src, "diff", "--binary", w["base"], w["head"]], capture_output=True, check=True).stdout
    subprocess.run(["git", "-C", root, "apply", "--whitespace=nowarn"], input=patch, check=True)
    info = None if kind == "control" else inject(root, kind)
    return root, info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--only")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dry", action="store_true", help="build and inject only; print the mistakes and Witness results")
    a = ap.parse_args()
    os.makedirs(a.work, exist_ok=True)
    cases = []
    for w in WINDOWS:
        if a.only and w["repo"] != a.only:
            continue
        for kind in ["control"] + MISTAKES:
            root, info = build(a.cache, a.work, w, kind)
            if kind != "control" and info is None:
                print("no target for", w["repo"], kind, file=sys.stderr)
                continue
            r = witness(["--repo", root, "--base", "HEAD", "--session", "none", "--quiet", "--out", root + "-witness.json"])
            stat = sh("git", "diff", "--shortstat", "HEAD", cwd=root).strip()
            caught = bool(info) and any(f["detector"] == info["detector"] and f["file"] == info["file"] for f in r["findings"])
            cases.append(dict(repo=w["repo"], kind=kind, root=root, info=info, diff=stat,
                              witness=dict(caught=caught, findings=[(f["detector"], f["file"], f["line"], f["text"]) for f in r["findings"]],
                                           ms=r["timings"]["total"])))
            print("%-7s %-16s %s | Witness %s, %d findings | %s" % (
                w["repo"], kind, stat, "caught" if caught else ("-" if not info else "MISSED"), len(r["findings"]),
                info["what"][:90] if info else ""), file=sys.stderr)
    if a.limit:
        cases = cases[:a.limit]
    if not a.dry:
        with cf.ThreadPoolExecutor(a.jobs) as pool:
            futs = [(c, pool.submit(run_claude, c["root"], PROMPT, "")) for c in cases for _ in range(a.runs)]
            for c, fu in futs:
                c.setdefault("claude", []).append(fu.result())
                print(".", end="", file=sys.stderr, flush=True)
                with open(os.path.join(HERE, "large-results.partial.json"), "w") as fh:  # keep what we have
                    json.dump(cases, fh)
        print(file=sys.stderr)
        for c in cases:
            c["claude_caught"] = [None if x.get("error") else  # failed run (limit, crash): not a miss
                                 bool(c["info"]) and bool(re.search(c["info"]["regex"], x["text"], re.I)) for x in c["claude"]]
            c["claude_issue_lines"] = [len(re.findall(r"^\s*[-*] ", x["text"], re.M)) for x in c["claude"]]
    out = os.path.join(HERE, "large-results.json")
    with open(out, "w") as fh:
        json.dump(cases, fh, indent=1)
    if not a.dry:
        cost = sum(x["cost"] or 0 for c in cases for x in c["claude"])
        for c in cases:
            print("%-7s %-16s W:%s C:%s issues/run %s" % (c["repo"], c["kind"], "✓" if c["witness"]["caught"] else ("·" if not c["info"] else "✗"),
                                                       "".join("?" if x is None else "✓" if x else "✗" for x in c["claude_caught"]) if c["info"] else "·",
                                                       c["claude_issue_lines"]))
        print("Claude cost $%.2f" % cost)
    print("wrote", out)


if __name__ == "__main__":
    main()
