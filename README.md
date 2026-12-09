# Witness: evidence-backed review of AI-generated code changes

Witness is a research prototype that reviews a code change by its behaviour rather than its text. Given a base and a head version of a Java service, it produces a **Verified Behavioural Explanation (VBE)**: a list of typed claims about what the change does. Each claim carries an explicit evidence level and links to the facts that support it. Anything the tool cannot establish is listed as an unknown and shown first. No language model is involved. Every sentence in the output comes from the Java compiler's own analysis, from test runs, or from a fixed template, so the same inputs always produce the same VBE.

This repository contains the research core: the semantic engine, claims, evidence levels, differential execution, an independent auditor, ingestion of real agent session traces, and the mutation-sensitivity harness used to measure whether the explanation actually reflects the behaviour it claims to describe.

**Example output:** [`examples/demo-vbe/vbe.html`](examples/demo-vbe/vbe.html) (open in a browser), plus [`vbe.md`](examples/demo-vbe/vbe.md) and [`vbe.json`](examples/demo-vbe/vbe.json).

**Block view (prototype):** [`examples/demo-vbe/blockview.html`](examples/demo-vbe/blockview.html) shows each changed file as its own code, split into labelled blocks (guards, retry loops, try/catch, steps), with an at-a-glance outline per file and Witness's evidence next to the lines it covers: passing tests, items flagged for a human, unknowns. Labels come from the code's structure and Witness's data, not from a language model. Generate one with `tools/blockview.py --base BASE --head HEAD --vbe vbe.json --out blockview.html`; `tools/record_sessions.sh` writes one per recorded session.

**Any language: `tools/witness-review` (new).** This engine checks a change, and the agent session that made it, for common AI-agent mistakes in any language tree-sitter parses. It catches tests deleted, skipped or weakened; expected values edited to match the code; test inputs special-cased in production code; "tests pass" claims with no test run, or with a failing last run; removed checks; swallowed errors; signatures changed with callers left behind; new or invented dependencies; secrets; injection; weakened TLS; placeholders; and destructive commands. It writes `.witness/review.json`, which both editor plugins read. Setup: `python3 -m venv .venv && .venv/bin/pip install -r tools/requirements.txt`. Usage: `tools/witness-review --repo .`. The detector list, the research behind it and the roadmap are in [`docs/PRD.md`](docs/PRD.md). Speed on large open-source repositories is in [`eval/results/perf.md`](eval/results/perf.md).

**Gate every commit and pull request, whichever agent wrote it.** Witness decides; git and CI run it; the agent can't skip or edit either. Every agent commits through git, so this works with Claude Code, Cursor, Copilot, Codex or a person.

- **Pre-commit hook:** `pipx install git+https://github.com/jaxxnitt/witness`, then `witness-review --install-hook` in your repository. It reviews exactly what is staged and blocks the commit on high-severity findings (`--fail-on` changes the level). It won't overwrite a hook it didn't write. [pre-commit](https://pre-commit.com) users can add the `witness` hook from this repository instead (see `.pre-commit-hooks.yaml`).
- **GitHub Action:** copy [`examples/github/witness.yml`](examples/github/witness.yml) into `.github/workflows/` and mark the `witness` check as required. Findings show as annotations on the changed lines and as a table in the job summary; `review.json` is kept as an artifact. A reviewer can let a flagged PR through with the `witness-accepted` label. Nothing is sent to a model or leaves the runner.
- **If an agent skips the hook** (`git commit --no-verify`, `HUSKY=0`, `core.hooksPath`), the CI check still runs, and a recorded session shows it as a high-severity finding.

**VS Code, Cursor and Windsurf extension (prototype):** [`vscode/`](vscode/).

**IntelliJ plugin (prototype):** [`intellij/`](intellij/) shows the same blocks, questions and evidence inside IntelliJ's editor, with a tool window of reviewer questions. `cd intellij && ./gradlew runIde` opens the demo with it.

## Why

Reviewers are already approving AI-generated changes with less scrutiny, and LLM summaries of a diff can be confidently wrong. A reviewer needs three things: what the change does (including failure and concurrency behaviour), which of those statements are established and how, and which parts nobody has established. Witness answers all three, and it never phrases a claim more strongly than its evidence allows.

## What a VBE looks like

For the demo change (an "agent-written" change that adds payment retries, idempotent order placement, a refund guard and a status endpoint), Witness reports 32 claims. A few of them:

| Claim | Kind | Level |
|---|---|---|
| On `ProviderTimeoutException`, retries `PaymentGateway.submit(..)` while `attempt <= maxAttempts`; backoff: exponential (`backoffMillis *= 2`). *Assumes the provider handles repeated submissions idempotently; the bound comes from config `payments.retry.max-attempts`.* | failure_behaviour | L2 |
| New early exit: if `existing.isPresent()` (inside `if (idempotencyKey != null)`) → `return existing.get()`; skips `OrderRepository.save(..)`, `Order.setStatus(..)` on that path | control_flow | L1 |
| ⚠ Catches `RuntimeException` around `AuditLogger.record(..)` and swallows it | failure_behaviour | L2 |
| Behaviour change observed: `OrderServiceTest#duplicateIdempotencyKeyReturnsSameOrder` fails on base and passes on head | inputs_outputs | L3 |
| Writes shared mutable field `OrderService.ordersPlaced` of a singleton bean without synchronization; thread-safety not established | concurrency | **U** |
| Uses reflection (`Class.forName`, …): the type invoked cannot be established statically | control_flow | **U** |

It also excludes `OrderController.create` as refactor-only, because the only change there was a local-variable rename.

From an agent trace, it separates what the agent attempted, what completed and what was verified. In the bundled demo trace ([`demo/agent-trace.jsonl`](demo/agent-trace.jsonl)), the agent's final message claims "All tests pass", but only 1 of the 4 changed files had a completed, passing test run after its last edit. For the other files, the final test run was only *attempted*, or the change does not appear in the trace at all. That demo trace is hand-written to illustrate the format. Traces from real agent sessions, converted mechanically from their transcripts, go in [`demo/sessions/`](demo/sessions/) (see "Recording a real agent session" below).

## Results: mutation sensitivity

The question this experiment answers: **if the change contained a defect, would the VBE show it?**

The harness takes the correct change and seeds mutants into exactly the methods the change touched. It uses 10 operators: delete a call, delete a state update, remove a guard, negate a condition, swap a boundary, negate an equality, change a constant, flip arithmetic, swallow an exception, and drop `@Transactional` or a mapping annotation. For each mutant it builds the VBE for base → mutant and checks whether it differs visibly from the VBE for base → correct head. Mutants that do not compile ("stillborn") are excluded.

| | Live mutants | Visible in VBE |
|---|---:|---:|
| Static claims alone | 36 | 28 (77.8%) |
| Existing test suite alone (differential execution) | 36 | 24 (66.7%) |
| **Witness (static claims + differential execution)** | 36 | **33 (91.7%)** |

The two evidence sources catch different defects. Tests miss every dropped annotation (removing `@Transactional` breaks no unit test), while static claims miss changed constants and arithmetic inside unchanged facts. Combining them beats either one alone. Re-running the analysis on the same inputs, in a fresh process, reproduces the same VBE id. The full per-mutant results are in [`eval/results/mutation-results.md`](eval/results/mutation-results.md) and the full run takes about 25 seconds.

**The 3 silent mutants show real blind spots:**

1. `this(gateway, audit, Thread::sleep, 3)` → `4`: argument values passed to a delegated constructor are not modelled, and no test uses the defaulting constructor.
2. Deleting `Thread.currentThread().interrupt()`: calls into the JDK outside the tracked categories are not modelled, and no test interrupts the retry.
3. `ordersPlaced++` → `ordersPlaced--`: the claim says the field is mutated, but not how.

**Threats to validity.** This is one small, purpose-built Spring-style service (about 250 lines), and the mutants come from a fixed operator set. The analyser was developed alongside the demo, so these numbers show the method works end to end. They are not a benchmark result. The next steps below address this.

## How it works

```
base/, head/ ──► [1] javac front end ──► [2] behaviour facts per method ──► [3] change engine
                    (com.sun.source,         calls, throws, catches, retries,     alpha-renamed body diff,
                     fully resolved)          guards, field writes, config,        refactor-only filtering
                                              reflection, unresolved symbols
        ──► [4] claim builder ──► [5] differential execution ──► [6] auditor ──► [7] coverage ──► [8] renderer
            typed claims +           head tests on base & head     tries to refute    gaps, exclusions,   JSON / MD / HTML,
            evidence links           (L3 evidence)                 claims             1-hop callers       deterministic
                                                         + agent session trace (context only)
```

- **Front end.** Uses the JDK's own compiler API, so every call target, type and annotation is resolved the way `javac` resolves it. There is no text parsing. Facts are recorded with their control context (`inside catch (ProviderTimeoutException)`, `inside loop (attempt <= maxAttempts)`, …) and the top-level statement they belong to.
- **Change engine.** Matches methods by resolved signature. Bodies are compared after renaming locals and parameters to canonical names, so renames and reformatting never become behaviour claims. When a method's overload changes, the removed and added versions are paired as a signature change.
- **Claims.** Each claim is a difference between the base facts and the head facts of one method, phrased by a template. There are 11 claim kinds.
- **Evidence levels.** `L1 structural` (resolved call graph, control context, declarations), `L2 statically_analysed` (named analyses: catch-mode classifier, retry-pattern analysis), `L3 dynamically_observed` (differential test runs), `U unknown`. L3 claims never use universal language; the auditor enforces this rule.
- **Auditor.** Searches for counter-witnesses:
  - An "on every path" claim is narrowed if an earlier statement can exit the method first.
  - A new `@Transactional` is checked for self-invocation, which bypasses the Spring proxy.
  - Any claim without an evidence artefact is downgraded to unknown.
- **Differential execution.** Compiles the head's tests against base and against head in separate JVMs, with a timeout per test. A test that fails on base and passes on head is direct evidence that behaviour changed for its inputs.
- **Agent trace.** Reads a JSONL trace of the agent session and separates actions *attempted*, actions *completed*, and files *verified*. A file counts as verified only when a completed, passing test run came after the agent's last edit to it. The trace is context only and never the source of a claim.

## Recording a real agent session

To record and analyse several real sessions in one go, run `tools/record_sessions.sh 5`: it creates a fresh workspace per session, runs Claude Code headless on [`demo/TASK.md`](demo/TASK.md), converts each transcript, runs Witness on the agent's actual change, and writes the totals to `demo/sessions/SUMMARY.md`.

The trace analysis takes any JSONL trace, but traces should come from real agent runs. To record one with Claude Code:

1. Create a scratch workspace and start Claude Code in it.
   `tools/make_task_workspace.sh /tmp/ws1` creates one for the demo: the base project, minimal Spring annotation stubs, a `run-tests.sh` that needs only `javac` and JUnit 4, and the task.
2. Give the agent the task in [`demo/TASK.md`](demo/TASK.md) and let it finish without intervening.
3. Find the session transcript under `~/.claude/projects/<project>/<session-id>.jsonl` and convert it:

```bash
tools/import_claude_code.py ~/.claude/projects/<project>/<session-id>.jsonl \
  --project-root /abs/path/to/scratch/project --out demo/sessions/<name>/agent-trace
```

The script writes the trace plus a `.meta.json` file with the transcript's SHA-256, session id and agent version, so the trace can be regenerated from the original transcript and checked. A tool call counts as *completed* only if the transcript contains its result. A test run is *pass* or *fail* only if its output says so; otherwise its outcome is *unknown*. Keep the transcript alongside the trace. Then analyse the agent's actual result:

```bash
./witness analyze --base demo/order-service-base --head /tmp/ws1 \
  --extra-src demo/spring-stubs/src/main/java --tests \
  --trace demo/sessions/<name>/agent-trace.jsonl --out demo/sessions/<name>/vbe
```

## Quickstart

Requirements: JDK 17+ and the JUnit 4.13.2 and Hamcrest 1.3 jars. No Maven or Gradle needed.

```bash
export WITNESS_JUNIT_CP=/path/to/junit-4.13.2.jar:/path/to/hamcrest-core-1.3.jar
./build.sh                      # builds build/witness.jar
./test.sh                       # Witness's own unit tests (8)
eval/run.sh                     # regenerates examples/demo-vbe and eval/results

./witness analyze --base demo/order-service-base --head demo/order-service-head \
  --extra-src demo/spring-stubs/src/main/java --tests --trace demo/agent-trace.jsonl --out out/
```

A project directory needs `src/main/java` (and `src/test/java` for `--tests`). `--extra-src` adds source roots that are compiled for symbol resolution only. The demo uses it for minimal stand-ins for the Spring annotations, because the analysis reads annotations from source and doesn't need the Spring runtime.

## Repository layout

```
src/main/java/dev/witness/
  frontend/FrontEnd.java        javac-based fact extraction
  change/ChangeEngine.java      semantic change set
  claims/ClaimBuilder.java      typed claims and evidence
  evidence/                     differential execution (DifferentialExecutor, TestProbe)
  audit/Auditor.java            refutation checks
  trace/AgentTrace.java         agent trace: attempted / completed / verified
tools/import_claude_code.py     converts a real Claude Code session transcript into a Witness trace
  Vbe.java                      pipeline, coverage, operations, hashing
  render/Renderer.java          Markdown and HTML review views
  eval/MutationHarness.java     mutation-sensitivity experiment
demo/                           base and head versions of an order service, its tests, an agent trace
examples/demo-vbe/              generated VBE for the demo change
eval/results/                   mutation-sensitivity results
```

## Current scope

| Area | Status |
|---|---|
| Program model | Compiler-resolved calls, control context, exceptions, field writes. No full CFG/PDG or points-to analysis |
| Spring model | `@Transactional`, request mappings, `@Value`, singleton beans. No DI wiring resolution, AOP or JPA |
| Semantic change set | Yes (alpha-renamed body comparison rather than GumTree) |
| Slices | Approximate: fact and statement spans, not Weiser slices |
| Unanalysable constructs reported as unknown | Reflection, unresolved symbols, compile errors, interface dispatch |
| Claims, differential execution, coverage, auditor | Yes |
| Generated tests, invariants, taint analysis, proofs | Not yet |
| Templates, review view, evidence drawer | Yes (static HTML) |
| LLM-written prose | Deliberately absent |
| Agent traces | Real Claude Code sessions via `tools/import_claude_code.py` |
| Determinism / local-only | Yes: volatile tokens in test failure messages are normalised before hashing; no network or model calls |

## Next steps

1. **Real repositories.** Run on open-source Spring services with real dependencies, measure unknowns per PR, and see which unknown sources dominate.
2. **Precision corpus.** Build an expert-annotated set of real and AI-generated changes to measure L1/L2 claim precision instead of only sensitivity.
3. **Close the blind spots above.** Model argument values in delegations and config defaults, record the operator of each field update, and track interruption and other JDK concurrency calls.
4. **Generated tests,** so L3 evidence does not depend on the change's own tests.
5. **Human study.** Compare diff-first and VBE-first review on defect detection.

## Licence

Apache-2.0. See [`LICENSE`](LICENSE).
