#!/usr/bin/env python3
"""Convert a Claude Code session transcript into a Witness agent trace.

Claude Code stores each session as JSONL under ~/.claude/projects/<project>/<session-id>.jsonl.
This script reads one transcript and writes:

  <out>.jsonl       Witness trace events (file_read, file_edit, test_run, message)
  <out>.meta.json   provenance: source file, its SHA-256, session id, agent version, counts

The trace is derived mechanically from the transcript. Nothing is added or edited by hand,
so anyone with the transcript can regenerate the same trace and check the SHA-256.

Rules:
  * A tool call counts as "completed" only if the transcript contains its tool_result.
    A call with no result (interrupted, cancelled, session ended) is "attempted".
  * A Bash call is a test_run when its command runs a test suite (mvn/gradle/JUnit/...).
    Its outcome is "pass" or "fail" only when the output says so; otherwise "unknown".
  * Only the agent's final text message is kept as a "message" event, because that is
    the summary a reviewer sees.

Usage:
  tools/import_claude_code.py SESSION.jsonl --project-root /abs/path/to/project --out demo/agent-trace
"""
import argparse
import hashlib
import json
import os
import re
import sys

EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
READ_TOOLS = {"Read"}
SHELL_TOOLS = {"Bash"}

TEST_CMD = re.compile(
    r"(\bmvn\w*\b.*\b(test|verify|install)\b|\bgradlew?\b.*\b(test|check|build)\b"
    r"|JUnitCore|junit-platform-console|\bpytest\b|\bnpm (run )?test\b|\./test\.sh|run-tests\.sh)"
)
FAIL_OUT = re.compile(
    r"(BUILD FAILURE|BUILD FAILED|FAILURES!!!|Tests run: \d+, Failures: [1-9]|Tests run: \d+, Failures: \d+, Errors: [1-9]"
    r"|\b[1-9]\d* (tests? )?failed\b|COMPILATION ERROR|\b[1-9]\d* errors?\b)",
    re.IGNORECASE,
)
PASS_OUT = re.compile(r"(BUILD SUCCESS|BUILD SUCCESSFUL|\bOK \(\d+ tests?\)|Tests run: \d+, Failures: 0, Errors: 0)")
NOT_FINISHED = re.compile(r"(Command timed out|interrupted by user|\[Request interrupted)", re.IGNORECASE)


def result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


def rel(path, root):
    if not path:
        return ""
    p = os.path.normpath(path)
    r = os.path.normpath(root)
    if p.startswith(r + os.sep):
        p = p[len(r) + 1:]
    return p.replace(os.sep, "/")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("transcript")
    ap.add_argument("--project-root", required=True, help="absolute path of the project the agent worked in")
    ap.add_argument("--out", required=True, help="output path without extension")
    a = ap.parse_args()

    raw = open(a.transcript, "rb").read()
    lines = [json.loads(l) for l in raw.decode("utf-8").splitlines() if l.strip()]

    calls = []          # (order, tool_use block)
    results = {}        # tool_use_id -> (text, is_error)
    final_text = ""
    session_id = version = ""
    for rec in lines:
        session_id = session_id or rec.get("sessionId", "")
        version = version or rec.get("version", "")
        msg = rec.get("message") or {}
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if rec.get("type") == "assistant" and block.get("type") == "tool_use":
                calls.append(block)
            elif rec.get("type") == "assistant" and block.get("type") == "text" and block.get("text", "").strip():
                final_text = block["text"].strip()
            elif block.get("type") == "tool_result":
                results[block.get("tool_use_id")] = (result_text(block.get("content")), bool(block.get("is_error")))

    events = []
    for call in calls:
        name, inp, cid = call.get("name"), call.get("input") or {}, call.get("id")
        done = cid in results
        out, is_err = results.get(cid, ("", False))
        if done and NOT_FINISHED.search(out):
            done = False
        status = "completed" if done else "attempted"
        seq = len(events) + 1
        if name in EDIT_TOOLS:
            ok = status == "completed" and not is_err
            events.append({"seq": seq, "type": "file_edit", "path": rel(inp.get("file_path") or inp.get("notebook_path"), a.project_root),
                           "status": "completed" if ok else "attempted"})
        elif name in READ_TOOLS:
            events.append({"seq": seq, "type": "file_read", "path": rel(inp.get("file_path"), a.project_root), "status": status})
        elif name in SHELL_TOOLS and TEST_CMD.search(inp.get("command", "")):
            outcome = "unknown"
            if status == "completed":
                outcome = "fail" if FAIL_OUT.search(out) else ("pass" if PASS_OUT.search(out) and not is_err else "unknown")
            events.append({"seq": seq, "type": "test_run", "command": inp.get("command", ""), "tests": "*",
                           "status": status, "outcome": outcome})
        elif name in SHELL_TOOLS:
            events.append({"seq": seq, "type": "command", "command": inp.get("command", ""), "status": status})
    if final_text:
        events.append({"seq": len(events) + 1, "type": "message", "text": final_text})

    with open(a.out + ".jsonl", "w", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    meta = {
        "source_transcript": os.path.basename(a.transcript),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "agent": "Claude Code",
        "agent_version": version,
        "session_id": session_id,
        "tool_calls": len(calls),
        "events": {t: sum(1 for e in events if e["type"] == t) for t in sorted({e["type"] for e in events})},
        "note": "Generated by tools/import_claude_code.py; not edited by hand.",
    }
    with open(a.out + ".meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
        f.write("\n")
    print(f"wrote {a.out}.jsonl ({len(events)} events) and {a.out}.meta.json", file=sys.stderr)


if __name__ == "__main__":
    main()
