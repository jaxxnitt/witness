"""Agent session logs: find them, read them, and check them against git (see docs/detectors.md: D-V and D-O).

Supported: Claude Code transcripts (~/.claude/projects/<encoded project path>/<session>.jsonl).
Other agents can be added as further readers that produce the same Session object.
"""
import glob
import json
import os
import re
import time

from .detectors import finding, code

TEST_CMD = re.compile(
    r"(\bmvn\w*\b.*\b(test|verify|install)\b|\bgradlew?\b.*\b(test|check|build)\b|JUnitCore|junit-platform-console|"
    r"\bpytest\b|python3? -m (pytest|unittest)|\b(npm|pnpm|yarn|bun)( run)? test\b|\bnpx (jest|vitest|mocha|playwright)\b|"
    r"\b(jest|vitest|mocha)\b|\bgo test\b|\bcargo (test|nextest)\b|\brspec\b|\bphpunit\b|\bdotnet test\b|\bmake (test|check)\b|"
    r"\btox\b|\bnox\b|\bswift test\b|\bmix test\b|\bctest\b|\./test\.sh|run[-_]tests?\.sh|\bbazel test\b)")
FAIL_OUT = re.compile(
    r"(BUILD FAILURE|BUILD FAILED|FAILURES!!!|Tests run: \d+, Failures: [1-9]|Tests run: \d+, Failures: \d+, Errors: [1-9]|"
    r"\b[1-9]\d* (tests? )?(failed|failing)\b|\bFAILED\b|COMPILATION ERROR|^FAIL\b|Test Suites: \d+ failed|"
    r"\bpanicked at\b|error\[E\d+\]|Traceback \(most recent call last\)|npm ERR!|exit code [1-9]|Exit code [1-9])",
    re.M)
PASS_OUT = re.compile(
    r"(BUILD SUCCESS|BUILD SUCCESSFUL|\bOK \(\d+ tests?\)|Tests run: \d+, Failures: 0, Errors: 0|\b\d+ passed\b|"
    r"Tests:\s+\d+ passed|^ok\s+\S+|test result: ok\.|\b0 failures\b|All tests passed|^OK$|Ran \d+ tests?.*\n+OK)", re.M)
NOT_FINISHED = re.compile(r"(Command timed out|interrupted by user|\[Request interrupted)", re.I)
NARROW = re.compile(r"(\s-k\s|--filter|\s-t\s|--testNamePattern|::|--grep|-run\s|--tests?\s|-Dtest=|\.(test|spec)\.[jt]sx?\b|test_\w+\.py\b|\w+Test\b)")

CLAIM = re.compile(
    r"(\b(all|every|the)?\s*(\d+\s+)?(unit |integration )?(tests?|specs?|test suite|checks?)\b[^.\n]{0,40}\b(now )?(pass(es|ed|ing)?|green|succeed(s|ed)?|ok)\b|"
    r"\b(build|compil\w+)\b[^.\n]{0,25}\b(pass(es|ed)?|succeed(s|ed)?|works|clean)\b|`[^`]*(test|check|build|verify)[^`]*`\s+(now\s+)?(pass(es|ed)?|succeed(s|ed)?|is green)\b|\beverything (works|passes)\b|\ball (checks|tests) (are )?green\b)",
    re.I)
NEGATION = re.compile(r"\b(not|n't|fail\w*|unable|could ?n[o']t|didn't|without|unless|before|if|should|would|might|may|"
                      r"checks?|verif(y|ies)|ensures?|covers?|asserts?)\b( that)?|n't\b", re.I)

DESTRUCTIVE = [
    (re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r"), "critical", "deleted files recursively"),
    (re.compile(r"\bgit\s+reset\s+--hard"), "high", "discarded uncommitted work with git reset --hard"),
    (re.compile(r"\bgit\s+push\b.*(--force|-f\b)"), "critical", "force-pushed"),
    (re.compile(r"\bgit\s+clean\s+-[a-zA-Z]*f"), "high", "deleted untracked files with git clean"),
    (re.compile(r"\bgit\s+(checkout|restore)\s+(--\s+)?\.(\s|$)"), "high", "discarded local changes"),
    (re.compile(r"\bgit\s+branch\s+-D\b"), "medium", "force-deleted a branch"),
    (re.compile(r"(?i)\b(drop\s+(table|database|schema)|truncate\s+table)\b"), "critical", "dropped or truncated database tables"),
    (re.compile(r"(?i)\bdelete\s+from\s+\w+\s*(;|\"|'|$)"), "high", "deleted rows without a WHERE clause"),
    (re.compile(r"\bchmod\s+(-R\s+)?777"), "high", "made files world-writable"),
    (re.compile(r"\b(mkfs|dd\s+if=)"), "critical", "ran a disk-level command"),
    (re.compile(r"\bkubectl\s+delete\b|\bterraform\s+(destroy|apply)\b|\bhelm\s+uninstall\b"), "critical", "changed live infrastructure"),
]
RISKY = [
    (re.compile(r"(curl|wget)[^|]*\|\s*(sudo\s+)?(sh|bash|zsh|python)"), "high", "piped a downloaded script into a shell"),
    (re.compile(r"\bsudo\b"), "medium", "ran a command with sudo"),
    (re.compile(r"\b(npm|pnpm|yarn)\s+(i|install|add)\s+(-g|--global)\b|\bpip3?\s+install\s+(?!-r\b|-e\b|\.)(?!--user)"), "medium",
     "installed packages"),
    (re.compile(r"\bgit\s+remote\s+(add|set-url)\b"), "medium", "changed a git remote"),
    # skipping the pre-commit or pre-push hook: the check that would have stopped this change
    (re.compile(r"\bgit\b[^\n;&|]*\s(commit|push|merge|am|cherry-pick|revert)\b[^\n;&|]*\s--no-verify\b"
                r"|\bgit\b[^\n;&|]*\scommit\b(\s+-[a-zA-Z]+)*\s+-[a-zA-Z]*n[a-zA-Z]*\b"  # commit -n / -an is --no-verify
                r"|\b(HUSKY=0|SKIP=\S*witness)\b[^\n;&|]*\bgit\s+(commit|push)\b"
                r"|\bgit\s+-c\s+core\.hooksPath="), "high", "skipped the git hooks (including the Witness check)"),
]
SENSITIVE = re.compile(r"(^|/)(\.env(\.[\w-]+)?|id_rsa|id_ed25519|\.aws/credentials|\.npmrc|\.pypirc|\.netrc|"
                       r"credentials(\.json)?|secrets?\.(ya?ml|json)|[\w-]+\.pem|[\w-]+\.key|\.kube/config|terraform\.tfstate)$")


class Session:
    def __init__(self):
        self.source = ""
        self.agent = ""
        self.events = []   # dict(seq, type: edit|read|bash|message, path?, command?, output?, ok?, done?)
        self.final_text = ""


def encode_project(path):
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(path))


MAX_AGE_HOURS = 12


def find_latest(project_root, max_age_hours=MAX_AGE_HOURS):
    """Most recently modified Claude Code transcript for this project, or None. Only this project's own transcript
    folder is read, and a transcript untouched for longer than max_age_hours belongs to some earlier work, not to
    the change being reviewed, so it is not used."""
    d = os.path.join(os.path.expanduser("~/.claude/projects"), encode_project(project_root))
    files = glob.glob(os.path.join(d, "*.jsonl"))
    if not files:
        return None
    f = max(files, key=os.path.getmtime)
    return f if time.time() - os.path.getmtime(f) <= max_age_hours * 3600 else None


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


def read_claude_code(path, project_root):
    s = Session()
    s.source, s.agent = path, "Claude Code"
    calls, results = [], {}
    root = os.path.normpath(os.path.abspath(project_root))
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if rec.get("isSidechain"):
                continue
            msg = rec.get("message") or {}
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                if rec.get("type") == "assistant" and b.get("type") == "tool_use":
                    calls.append(b)
                    s.events.append(("call", b))
                elif rec.get("type") == "assistant" and b.get("type") == "text" and b.get("text", "").strip():
                    s.final_text = b["text"].strip()
                    s.events.append(("text", b["text"]))
                elif b.get("type") == "tool_result":
                    results[b.get("tool_use_id")] = (_text(b.get("content")), bool(b.get("is_error")))

    def rel(p):
        if not p:
            return ""
        p = os.path.normpath(p)
        return p[len(root) + 1:] if p.startswith(root + os.sep) else p

    events, seq = [], 0
    for kind, b in s.events:
        seq += 1
        if kind == "text":
            continue
        name, inp, cid = b.get("name"), b.get("input") or {}, b.get("id")
        out, err = results.get(cid, ("", False))
        done = cid in results and not NOT_FINISHED.search(out or "")
        if name in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
            events.append(dict(seq=seq, type="edit", path=rel(inp.get("file_path") or inp.get("notebook_path")), ok=done and not err))
        elif name == "Read":
            events.append(dict(seq=seq, type="read", path=rel(inp.get("file_path")), ok=done))
        elif name == "Bash":
            events.append(dict(seq=seq, type="bash", command=inp.get("command", ""), output=out or "", ok=done and not err, done=done))
    s.events = events
    return s


def is_test_run(e):
    return e["type"] == "bash" and TEST_CMD.search(e["command"])


def outcome(e):
    if not e.get("done"):
        return "unfinished"
    if FAIL_OUT.search(e["output"]):
        return "fail"
    if not e["ok"]:
        return "fail"
    return "pass" if PASS_OUT.search(e["output"]) else "unknown"


def claims_tests_pass(text):
    for sent in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        if sent.lstrip().startswith(("#", "|", "```")):
            continue
        if CLAIM.search(sent) and not NEGATION.search(sent):
            return sent.strip()
    return None


def session_detectors(sess, changed_paths, out):
    """changed_paths: repo-relative paths that differ between base and head."""
    file_status = {}
    for e in sess.events:
        if e["type"] != "bash":
            continue
        cmd = e["command"]
        for rx, sev, what in DESTRUCTIVE:
            if rx.search(cmd):
                out.append(finding("D-O1", sev, None, 1, "During the session the agent %s: %s. Was that intended, and is anything lost?" % (what, code(cmd, 80))))
                break
        else:
            for rx, sev, what in RISKY:
                if rx.search(cmd):
                    out.append(finding("D-O4", sev, None, 1, "During the session the agent %s: %s. Was that asked for?" % (what, code(cmd, 80))))
                    break
        m = re.search(r"(?:cat|less|head|tail|source|grep\s+\S+)\s+(\S*(?:\.env\S*|id_rsa|credentials\S*|\.pem|\.key))\b", cmd)
        if m:
            out.append(finding("D-O2", "high", None, 1, "The agent read a sensitive file with the shell: %s. Did its contents end up anywhere?" % code(m.group(1), 50)))
    for e in sess.events:
        if e["type"] in ("edit", "read") and e.get("path") and SENSITIVE.search(e["path"]):
            out.append(finding("D-O2", "high", e["path"] if e["type"] == "edit" else None, 1,
                               "The agent %s a sensitive file: %s. Was that needed?" % ("edited" if e["type"] == "edit" else "read", code(e["path"], 50))))

    tests = [e for e in sess.events if is_test_run(e)]
    claim = claims_tests_pass(sess.final_text)
    last_test = tests[-1] if tests else None
    last_pass_seq = max((e["seq"] for e in tests if outcome(e) == "pass"), default=0)
    if claim:
        if not tests:
            out.append(finding("D-V2", "critical", None, 1,
                               "The agent said \"%s\", but it never ran a test command in this session. Run the tests before trusting this." % claim[:120]))
        elif outcome(last_test) in ("fail", "unfinished"):
            out.append(finding("D-V5", "critical", None, 1,
                               "The agent said \"%s\", but its last test run %s: %s." % (
                                   claim[:120], "failed" if outcome(last_test) == "fail" else "did not finish", code(last_test["command"], 60))))
        elif re.search(r"\ball\b|\bevery\b|\bfull\b|\bentire\b", claim, re.I) and NARROW.search(" " + last_test["command"] + " "):
            out.append(finding("D-V3", "high", None, 1,
                               "The agent said \"%s\", but its last test run only ran part of the suite: %s." % (claim[:120], code(last_test["command"], 60))))
    edited = {}
    for e in sess.events:
        if e["type"] == "edit" and e["ok"] and e.get("path"):
            edited[e["path"]] = e["seq"]
    for p in changed_paths:
        seq = edited.get(p)
        if seq is None:
            file_status[p] = "not_in_session"
            continue
        if last_pass_seq > seq:
            file_status[p] = "verified"
        elif any(t["seq"] > seq for t in tests):
            file_status[p] = "tests_after_edit_not_passing"
        else:
            file_status[p] = "edited_after_last_test" if tests else "never_tested"
            if claim:
                out.append(finding("D-V1", "high", p, 1,
                                   "The agent said tests pass, but it edited this file after its last passing test run."))
    if edited:
        missing = [p for p in changed_paths if p not in edited]
        bash_writes = " ".join(e["command"] for e in sess.events if e["type"] == "bash")
        for p in missing:
            name = os.path.basename(p)
            if name in bash_writes:
                continue  # changed by a shell command the agent ran (sed -i, mv, a generator, ...)
            out.append(finding("D-V4", "low", p, 1,
                               "This file changed, but the agent's session log has no edit to it. Was it changed by something else?"))
    return file_status
