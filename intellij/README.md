# Witness for IntelliJ (prototype)

Shows Witness's review of a change inside the editor:

- a header above every new or changed block saying what it is (`Method charge(request) → ChargeResult`,
  `Endpoint GET /orders/{id}/status`, `Constructors`) with its question, test and flag counts;
  click it for the questions, flags, tests and evidence
- step labels inside each block (guards, retry loops, try/catch, steps)
- edited lines highlighted, and a gutter icon per block: tests pass, flagged, unknown, or no evidence
- a **Witness** tool window listing every "Before you approve" question, most serious first; click to jump to the code

It reads the `review.json` written by `tools/blockview.py --json`. A review at `.witness/review.json`
in the project root loads automatically; otherwise use **Tools → Load Witness Review…**.

## Try it

Needs a JDK 25 or newer. The first run downloads the IntelliJ Platform SDK (about 1.5 GB).

```bash
cd intellij
./gradlew runIde          # opens the demo project (demo/order-service-head) in a sandbox IntelliJ
./gradlew runIde -PwitnessProject=/path/to/project
./gradlew buildPlugin     # build/distributions/witness-intellij-0.1.0.zip, installable via Settings → Plugins → Install from disk
```

Targets IntelliJ Platform 2026.3 (build 263+) and depends only on the core platform.
Line numbers come from the analysed head version, so decorations drift if the file is edited after the review was made.
