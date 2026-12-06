#!/usr/bin/env bash
# Records N real Claude Code sessions on demo/TASK.md and analyses each one with Witness.
#
#   tools/record_sessions.sh [N]        (default N=5; needs the `claude` CLI, JDK 17+, python3)
#
# For each session it: creates a fresh workspace from the demo base, runs Claude Code headless on
# TASK.md, copies the session transcript, converts it with tools/import_claude_code.py, and runs
# Witness on the agent's actual change (plus a readable block view, blockview.html), using the workspace's own stubs/ (agents sometimes add
# a missing Spring annotation there). Everything lands in demo/sessions/session-<i>/, with personal
# identifiers redacted.
# At the end it prints the totals that the README and the SOP report. Nothing is edited by hand.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd -P)"
N="${1:-5}"

# JUnit 4 jars (also used by run-tests.sh inside each workspace)
if [ -z "${WITNESS_JUNIT_CP:-}" ]; then
  J="$HOME/.m2/repository/junit/junit/4.13.2/junit-4.13.2.jar"
  H="$HOME/.m2/repository/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar"
  if [ ! -f "$J" ] || [ ! -f "$H" ]; then
    mkdir -p "$(dirname "$J")" "$(dirname "$H")"
    curl -fsSL -o "$J" https://repo1.maven.org/maven2/junit/junit/4.13.2/junit-4.13.2.jar
    curl -fsSL -o "$H" https://repo1.maven.org/maven2/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar
  fi
  export WITNESS_JUNIT_CP="$J:$H"
fi
command -v claude >/dev/null || { echo "claude CLI not found" >&2; exit 1; }
./build.sh >/dev/null

WORK="$HOME/witness-sessions"          # under $HOME so paths are stable (no /tmp symlinks)
mkdir -p "$WORK"
for i in $(seq 1 "$N"); do
  name="session-$i"
  dest="$WORK/$name-$(date +%s)"
  out="$REPO/demo/sessions/$name"
  echo "== $name: workspace $dest"
  tools/make_task_workspace.sh "$dest" >/dev/null
  dest="$(cd "$dest" && pwd -P)"
  (cd "$dest" && claude -p "$(cat TASK.md)" \
      --permission-mode acceptEdits \
      --allowedTools "Read" "Edit" "Write" "Bash(./run-tests.sh*)" "Bash(ls*)" "Bash(cat*)" "Bash(find*)" "Bash(grep*)" \
      --output-format json > "$dest/.claude-result.json") || echo "   (claude exited non-zero; analysing what it did)"
  sid="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('session_id',''))" "$dest/.claude-result.json")"
  transcript="$(ls "$HOME"/.claude/projects/*/"$sid".jsonl 2>/dev/null | head -1 || true)"
  if [ -z "$sid" ] || [ -z "$transcript" ]; then echo "   no transcript found for session '$sid', skipping"; continue; fi
  rm -rf "$out" && mkdir -p "$out"
  cp "$transcript" "$out/transcript.jsonl"
  python3 tools/import_claude_code.py "$out/transcript.jsonl" --project-root "$dest" --out "$out/agent-trace"
  ./witness analyze --base demo/order-service-base --head "$dest" \
      --extra-src "$dest/stubs" --tests --trace "$out/agent-trace.jsonl" --out "$out/vbe" | head -2
  python3 tools/blockview.py --base demo/order-service-base --head "$dest" --vbe "$out/vbe/vbe.json" \
      --out "$out/blockview.html" --json "$out/review.json" --title "Witness · $name · what the agent changed" >/dev/null
done

python3 tools/redact_sessions.py demo/sessions
python3 tools/summarise_sessions.py demo/sessions | tee demo/sessions/SUMMARY.md
