#!/usr/bin/env python3
"""Totals across demo/sessions/*/vbe/vbe.json: how often agent claims were backed by post-edit test runs."""
import glob
import json
import os
import re
import sys


def summary_claims_tests_pass(msg):
    """True if a sentence of the agent's final message says the tests pass (e.g. "`./run-tests.sh` passes 22 tests")."""
    # Split on sentence ends only: ". " / newline, so file names like run-tests.sh stay in one sentence.
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", msg):
        if re.search(r"\bfail|\bnot\b|n't\b", sentence, re.I):
            continue
        if re.search(r"tests?\b", sentence, re.I) and re.search(r"\bpass(es|ed|ing)?\b", sentence, re.I):
            return True
    return False


root = sys.argv[1] if len(sys.argv) > 1 else "demo/sessions"
rows = []
for path in sorted(glob.glob(os.path.join(root, "*", "vbe", "vbe.json"))):
    v = json.load(open(path))
    ctx = v.get("agent_context") or {}
    files = ctx.get("files", [])
    trace = os.path.join(os.path.dirname(os.path.dirname(path)), "agent-trace.jsonl")
    events = [json.loads(l) for l in open(trace)] if os.path.exists(trace) else []
    msg = next((e.get("text", "") for e in reversed(events) if e.get("type") == "message"), "")
    claims_pass = summary_claims_tests_pass(msg)
    tests = v.get("tests", {})
    rows.append({
        "session": path.split(os.sep)[-3],
        "changed_files": len(files),
        "verified": sum(1 for f in files if f["status"] == "verified"),
        "not_verified": sum(1 for f in files if f["status"] != "verified"),
        "test_runs": sum(1 for e in events if e.get("type") == "test_run"),
        "summary_claims_tests_pass": claims_pass,
        "claims": len(v.get("claims", [])),
        "unknowns": len(v.get("unknowns", [])) + len(v.get("project_unknowns", [])),
        "head_tests_failing": sum(1 for c in v.get("claims", []) if c["level"].startswith("L3") and c["risk"]),
    })

if not rows:
    print("no analysed sessions found under", root)
    sys.exit(0)
print("# Real Claude Code sessions on demo/TASK.md\n")
print("| Session | Changed files | Verified after last edit | Not verified | Test runs | Summary says tests pass | Claims | Unknowns |")
print("|---|---:|---:|---:|---:|---|---:|---:|")
for r in rows:
    print(f"| {r['session']} | {r['changed_files']} | {r['verified']} | {r['not_verified']} | {r['test_runs']} | {'yes' if r['summary_claims_tests_pass'] else 'no'} | {r['claims']} | {r['unknowns']} |")
tf = sum(r["changed_files"] for r in rows)
tv = sum(r["verified"] for r in rows)
mismatch = sum(1 for r in rows if r["summary_claims_tests_pass"] and r["not_verified"] > 0)
print(f"\nSessions: {len(rows)}. Changed files: {tf}, of which {tv} had a completed, passing test run after their last edit ({tf - tv} did not).")
print(f"Sessions whose final summary said tests pass while at least one changed file lacked post-edit test evidence: {mismatch} of {len(rows)}.")
