"""Run Witness (pr-comments --run) on every pull request in prs.json and fetch the AI reviewers' comments already
on them, as PROTOCOL.md says. Writes results.json (resumable).
Usage: python eval/comment_precision/run.py WORK_DIR TOOLS_DIR   (TOOLS_DIR: tools/ of a checkout at v0.5.0)
For a development rerun (not the registered measurement): CP_RESULTS=other.json CP_VENV_PYTHON=python3.12
CP_NO_BOTS=1 keep the registered results and their environments untouched."""
import glob
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "agent_prs"))
from run import fetch  # noqa: E402  (eval/agent_prs/run.py)

BOTS = {"coderabbitai[bot]", "copilot-pull-request-reviewer[bot]", "cursor[bot]", "greptile-apps[bot]",
        "gemini-code-assist[bot]", "qodo-merge-pro[bot]", "ellipsis-dev[bot]", "sourcery-ai[bot]",
        "graphite-app[bot]", "claude[bot]", "Copilot"}


def gh(*a):
    r = subprocess.run(["gh"] + list(a), capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []


def bot_comments(pr):
    """Review comments (on lines) and reviews with a body, by known AI reviewer accounts."""
    out = []
    for c in gh("api", "--paginate", "repos/%s/pulls/%d/comments?per_page=100" % (pr["repo"], pr["number"])) or []:
        if c.get("user", {}).get("login") in BOTS:
            out.append({"by": c["user"]["login"], "kind": "line", "file": c.get("path"), "line": c.get("line"),
                        "text": c.get("body", "")[:3000]})
    for r in gh("api", "--paginate", "repos/%s/pulls/%d/reviews?per_page=100" % (pr["repo"], pr["number"])) or []:
        if r.get("user", {}).get("login") in BOTS and (r.get("body") or "").strip():
            out.append({"by": r["user"]["login"], "kind": "review", "file": None, "line": None,
                        "text": r["body"][:3000]})
    return out


def env_python(work, d, i):
    """A virtualenv with pytest and the project's declared dependencies, from wheels only (no build or setup code
    runs at install), at most 5 minutes. None when it can't be made: Witness then uses its own Python."""
    vp = os.environ.get("CP_VENV_PYTHON")
    v = os.path.join(work, ("venv-%d" % i) + ("-" + os.path.basename(vp) if vp else ""))
    py = os.path.join(v, "bin", "python")
    if not os.path.exists(py) and subprocess.run([vp or sys.executable, "-m", "venv", v]).returncode:
        return None, "venv failed"
    reqs = [p for p in glob.glob(os.path.join(d, "requirements*.txt")) + glob.glob(os.path.join(d, "*", "requirements*.txt"))][:4]
    cmd = [py, "-m", "pip", "install", "-q", "--only-binary=:all:", "pytest"]
    for r in reqs:
        cmd += ["-r", r]
    note = "requirements: %s" % ", ".join(os.path.relpath(r, d) for r in reqs) if reqs else "no requirements file"
    if not reqs and os.path.exists(os.path.join(d, "pyproject.toml")):
        text = open(os.path.join(d, "pyproject.toml"), encoding="utf-8", errors="replace").read()
        proj = text.split("[project]", 1)[1].split("\n[", 1)[0] if "[project]" in text else ""
        m = re.search(r"^dependencies\s*=\s*\[(.*?)\]", proj, re.S | re.M)
        deps = re.findall(r"[\"']([^\"']+)[\"']", m.group(1)) if m else []
        cmd += deps
        note = "pyproject dependencies: %d" % len(deps)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode:  # some dependency has no wheel: keep what installed, note it
            subprocess.run([py, "-m", "pip", "install", "-q", "--only-binary=:all:", "pytest"], capture_output=True, timeout=120)
            note += " (some not installable from wheels)"
    except subprocess.TimeoutExpired:
        note += " (install timed out)"
    return py, note


def main():
    work, tools = sys.argv[1], sys.argv[2]
    prs = json.load(open(os.path.join(HERE, "prs.json")))["prs"]
    out_path = os.path.join(HERE, os.environ.get("CP_RESULTS", "results.json"))
    done = {r["url"]: r for r in json.load(open(out_path))["results"]} if os.path.exists(out_path) else {}
    version = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                              "from witness_review.__main__ import version; print(version())", tools],
                             capture_output=True, text=True).stdout.strip()
    try:  # the parser must load, or every review is silently empty (Witness's own Python, not the system one)
        import tree_sitter_language_pack  # noqa: F401
    except ImportError:
        raise SystemExit("run this with the Python Witness is installed in (tree-sitter-language-pack missing)")
    for i, pr in enumerate(prs):
        if pr["url"] in done:
            continue
        rec = dict(pr)
        t = time.time()
        try:
            d, mb = fetch(work, pr)
            py, rec["env"] = env_python(work, d, i)
            env = dict(os.environ, PYTHONPATH=tools, WITNESS_CACHE_DIR=os.path.join(work, "cache"))
            if py:
                env["WITNESS_PYTHON"] = py
            p = subprocess.run([sys.executable, "-m", "witness_review", "pr-comments", "--repo", d, "--base", mb,
                                "--run", "--json"], capture_output=True, text=True, env=env, timeout=1200)
            r = json.loads(p.stdout)
            rec["inline"] = [{k: c.get(k) for k in ("path", "line", "body")} for c in r["inline"]]
            rec["summary"] = r["summary"]
            rec["ledger"] = r.get("ledger", [])
        except Exception as e:  # noqa: BLE001 - recorded as an error, replaced per the protocol
            rec["error"] = str(e)[:300]
        rec["bots"] = [] if os.environ.get("CP_NO_BOTS") else bot_comments(pr)
        rec["seconds"] = round(time.time() - t, 1)
        done[pr["url"]] = rec
        json.dump({"witness": version, "results": list(done.values())}, open(out_path, "w"), indent=1)
        print("%3d %-58s %s" % (i, pr["url"][19:], rec.get("error") or "%d inline, %d bot comments, %.0fs" % (
            len(rec["inline"]), len(rec["bots"]), rec["seconds"])), flush=True)


if __name__ == "__main__":
    main()
