#!/usr/bin/env python3
"""Witness vs free static tools a team may already run, on the same planted mistakes as run.py.

Each tool runs on the base and on the changed version of every case. A mistake counts as caught when the tool
reports something new in a file the case changed (new = not reported on the base, compared by file, rule and line
text). That is generous to the tools: any new finding in the right file counts, whatever it says. Witness is
graded as run.py grades it (the check meant for the mistake fired).

  TOOLS_BIN=/path/to/venv/bin .venv/bin/python eval/head_to_head/tools.py --work /tmp/witness-tools

Tools: ruff (pyflakes, pycodestyle, bugbear and its bandit security rules), semgrep (the registry's default
ruleset, metrics off), detect-secrets. gitleaks is not included: it is not installable from PyPI.
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
from cases import CASES  # noqa: E402
from run import build, run_witness  # noqa: E402

BIN = os.environ.get("TOOLS_BIN", "")


def tool(name):
    return os.path.join(BIN, name) if BIN else name


def lines_of(root, path, n):
    try:
        with open(os.path.join(root, path), errors="replace") as fh:
            return fh.read().split("\n")[n - 1].strip()
    except (OSError, IndexError):
        return ""


def ruff(root):
    r = subprocess.run([tool("ruff"), "check", "--no-cache", "--isolated", "--select", "E,F,B,S", "--output-format",
                        "json", "."], cwd=root, capture_output=True, text=True)
    out = json.loads(r.stdout or "[]")
    return [(os.path.relpath(x["filename"], root), x["code"], lines_of(root, os.path.relpath(x["filename"], root),
                                                                       x["location"]["row"])) for x in out]


def semgrep(root):
    r = subprocess.run([tool("semgrep"), "scan", "--config", "p/default", "--metrics", "off", "--json", "--quiet",
                        "--disable-version-check", "."], cwd=root, capture_output=True, text=True)
    try:
        out = json.loads(r.stdout)["results"]
    except (ValueError, KeyError):
        return [("?", "semgrep-error", r.stderr[-200:])]
    return [(x["path"], x["check_id"].split(".")[-1], x["extra"].get("lines", "").strip()) for x in out]


def secrets(root):
    r = subprocess.run([tool("detect-secrets"), "scan", "--all-files", "."], cwd=root, capture_output=True, text=True)
    res = json.loads(r.stdout or "{}").get("results", {})
    return [(p, s["type"], lines_of(root, p, s["line_number"])) for p, ss in res.items() for s in ss
            if not p.startswith(".git/")]


TOOLS = {"ruff": ruff, "semgrep": semgrep, "detect-secrets": secrets}


def base_copy(root):
    b = root + "-base"
    subprocess.run(["rm", "-rf", b], check=True)
    subprocess.run(["git", "clone", "-q", root, b], check=True)  # HEAD of the case repo is its base commit
    return b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", default=os.path.join(HERE, "tools-results.json"))
    a = ap.parse_args()
    os.makedirs(a.work, exist_ok=True)
    rows = []
    for case in CASES:
        root, session = build(case, a.work)
        base = base_copy(root)
        changed = set(case["change"])
        row = {"id": case["id"], "mistakes": [m["what"] for m in case["mistakes"]], "tools": {}}
        for name, fn in TOOLS.items():
            before = set(fn(base))
            new = [x for x in fn(root) if x not in before and x[0] in changed]
            row["tools"][name] = new
        r, _ = run_witness(root, session)
        # graded as run.py grades it: the check meant for the mistake fired
        row["witness"] = [m["detector"] in {f["detector"] for f in r["findings"]} for m in case["mistakes"]]
        row["witness_findings"] = len(r["findings"])
        rows.append(row)
        print("%-26s %s witness=%s" % (case["id"], " ".join("%s=%d" % (k, len(v)) for k, v in row["tools"].items()),
                                       row["witness"]), file=sys.stderr)
    with open(a.out, "w") as fh:
        json.dump(rows, fh, indent=1)


if __name__ == "__main__":
    main()
