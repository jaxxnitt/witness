# Witness for VS Code, Cursor and Windsurf

Witness checks what your AI coding agent changed for the mistakes agents commonly make, and shows each finding on the line it concerns. No language model is involved: every finding comes from comparing the code before and after the change, the syntax tree, and the agent's own session log.

**What it catches** (full list in [docs/detectors.md](../docs/detectors.md)):

- tests deleted, skipped, weakened, or with expected values changed to match the new code
- production code that special-cases a value from a test
- test or CI settings relaxed (`--passWithNoTests`, `continue-on-error`, ignored paths)
- the agent saying "tests pass" when it never ran them, or when its last run failed
- checks (guards) removed, errors swallowed, signatures changed with callers left behind
- new dependencies, optionally checked against the package registry to catch invented packages
- secrets, `eval` or shell injection, TLS verification turned off, security lines removed
- placeholders and debug output left in
- destructive commands run during the session (`rm -rf`, `git reset --hard`, `DROP TABLE`, force pushes)

**What you see:**

- A label above every new or changed function, for example "NEW  Method charge(request) · 2 questions".
- A label above each step inside it, for example "Guard: if amount <= 0 → throw" or "Retry loop: tries submit(); on Timeout → …".
- Findings in the Problems panel: errors for critical, warnings for high. At most 7 per file by default.
- Edited lines highlighted.
- **Witness: Before you approve** in the Explorer, most serious first.

Labels follow the code as you edit. If you edit a reviewed file, Witness tells you the new edits haven't been reviewed.

## Use it

1. Set up the engine. For now it runs from a checkout of this repository:

   ```bash
   python3 -m venv .venv && .venv/bin/pip install -r tools/requirements.txt
   ```

2. Set `witness.cliPath` to `<checkout>/tools/witness-review`, or put that folder on your `PATH`.
3. After your agent finishes, run **Witness: Review This Change** (Ctrl+Alt+W).

It compares the working copy with `HEAD`, or with the branch point when nothing is uncommitted. The `witness.base` setting overrides this. It also reads the project's latest Claude Code session automatically.

**Supported languages:** anything tree-sitter parses, including TypeScript, JavaScript, Python, Java, Kotlin, Go, Rust, C#, PHP, Ruby, C, C++ and Swift. Checks that need only the diff or the session log work on every file.

## Develop

- `node test/smoke.js` runs the extension against a stub of the VS Code API on the demo project.
- To try it in the editor, open this folder in VS Code or Cursor and press F5.
- To package it: `npx @vscode/vsce package`. That produces a `.vsix`, which you install with **Extensions → … → Install from VSIX**.
