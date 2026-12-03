# Witness: evidence-backed review of AI-generated code changes

Witness is a research prototype that reviews a code change by its behaviour rather than its text. Given a base and a head version of a Java service, it produces a **Verified Behavioural Explanation (VBE)**: a list of typed claims about what the change does. Each claim carries an explicit evidence level and links to the facts that support it. Anything the tool cannot establish is listed as an unknown and shown first. No language model is involved. Every sentence in the output comes from the Java compiler's own analysis, from test runs, or from a fixed template, so the same inputs always produce the same VBE.

This repository covers the research core of the Witness PRD (phases M0–M3): the semantic engine, claims, evidence levels, differential execution, an independent auditor, ingestion of Flight Recorder agent traces, and the mutation-sensitivity harness used to measure whether the explanation actually reflects the behaviour it claims to describe.

**Example output:** [`examples/demo-vbe/vbe.html`](examples/demo-vbe/vbe.html) (open in a browser), plus [`vbe.md`](examples/demo-vbe/vbe.md) and [`vbe.json`](examples/demo-vbe/vbe.json).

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

From the agent's Flight Recorder trace, it reports that the agent's final message claimed "All tests pass", but only 1 of the 4 changed files had a completed, passing test run after its last edit. For the other files, the final test run was only *attempted*, or the change does not appear in the trace at all.

## Results: mutation sensitivity

The question this experiment answers: **if the change contained a defect, would the VBE show it?**

Following PRD §13.2, the harness takes the correct change and seeds mutants into exactly the methods the change touched. It uses 10 operators: delete a call, delete a state update, remove a guard, negate a condition, swap a boundary, negate an equality, change a constant, flip arithmetic, swallow an exception, and drop `@Transactional` or a mapping annotation. For each mutant it builds the VBE for base → mutant and checks whether it differs visibly from the VBE for base → correct head. Mutants that do not compile ("stillborn") are excluded.

| | Live mutants | Visible in VBE |
|---|---:|---:|
| Static claims alone | 36 | 28 (77.8%) |
| Existing test suite alone (differential execution) | 36 | 24 (66.7%) |
| **Witness (static claims + differential execution)** | 36 | **33 (91.7%)** |

The two evidence sources catch different defects. Tests miss every dropped annotation (removing `@Transactional` breaks no unit test), while static claims miss changed constants and arithmetic inside unchanged facts. Combining them beats either one alone. A fresh re-run produced a byte-identical VBE id (NFR-2). The full per-mutant results are in [`eval/results/mutation-results.md`](eval/results/mutation-results.md) and the full run takes about 25 seconds.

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
                                                         + Flight Recorder trace (context only)
```

- **Front end.** Uses the JDK's own compiler API, so every call target, type and annotation is resolved the way `javac` resolves it. There is no text parsing. Facts are recorded with their control context (`inside catch (ProviderTimeoutException)`, `inside loop (attempt <= maxAttempts)`, …) and the top-level statement they belong to.
- **Change engine.** Matches methods by resolved signature. Bodies are compared after renaming locals and parameters to canonical names, so renames and reformatting never become behaviour claims. When a method's overload changes, the removed and added versions are paired as a signature change.
- **Claims.** Each claim is a difference between the base facts and the head facts of one method, phrased by a template. There are 11 claim kinds, following the PRD taxonomy.
- **Evidence levels.** `L1 structural` (resolved call graph, control context, declarations), `L2 statically_analysed` (named analyses: catch-mode classifier, retry-pattern analysis), `L3 dynamically_observed` (differential test runs), `U unknown`. L3 claims never use universal language; the auditor enforces this rule.
- **Auditor.** Searches for counter-witnesses:
  - An "on every path" claim is narrowed if an earlier statement can exit the method first.
  - A new `@Transactional` is checked for self-invocation, which bypasses the Spring proxy.
  - Any claim without an evidence artefact is downgraded to unknown.
- **Differential execution.** Compiles the head's tests against base and against head in separate JVMs, with a timeout per test. A test that fails on base and passes on head is direct evidence that behaviour changed for its inputs.
- **Flight Recorder.** Reads a JSONL trace of the agent session and separates actions *attempted*, actions *completed*, and files *verified*. A file counts as verified only when a completed, passing test run came after the agent's last edit to it. The trace is context only and never the source of a claim.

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
  trace/AgentTrace.java         Flight Recorder: attempted / completed / verified
  Vbe.java                      pipeline, coverage, operations, hashing
  render/Renderer.java          Markdown and HTML review views
  eval/MutationHarness.java     mutation-sensitivity experiment
demo/                           base and head versions of an order service, its tests, an agent trace
examples/demo-vbe/              generated VBE for the demo change
eval/results/                   mutation-sensitivity results
```

## Scope against the PRD

| Area | Status |
|---|---|
| FR-1 program model | Compiler-resolved calls, control context, exceptions, field writes. No full CFG/PDG or points-to analysis |
| FR-2 Spring model | `@Transactional`, request mappings, `@Value`, singleton beans. No DI wiring resolution, AOP or JPA |
| FR-3 semantic change set | Yes (alpha-renamed body comparison rather than GumTree) |
| FR-4 slices | Approximate: fact and statement spans, not Weiser slices |
| FR-5 unanalysable constructs | Reflection, unresolved symbols, compile errors, interface dispatch |
| FR-10/11/15/16 claims, differential execution, coverage, auditor | Yes |
| FR-12/13/14/17 generated tests, invariants, taint, proofs | Not yet |
| FR-20/22/23/25 templates, review view, evidence drawer, slices | Yes (static HTML) |
| FR-21 LLM prose | Deliberately absent |
| FR-24/26/27/28/29 graphs, engagement features, approval log, intent contracts, calibration | Not yet |
| NFR-2 determinism / NFR-3 local-only | Yes; checked by the harness / no network or model calls |

## Next steps

1. **Real repositories (M1 gate).** Run on open-source Spring services with real dependencies, measure unknowns per PR, and see which unknown sources dominate.
2. **Precision corpus.** Build an expert-annotated set of real and AI-generated changes to measure L1/L2 claim precision instead of only sensitivity.
3. **Close the blind spots above.** Model argument values in delegations and config defaults, record the operator of each field update, and track interruption and other JDK concurrency calls.
4. **Generated tests (FR-12),** so L3 evidence does not depend on the change's own tests.
5. **Human study (PRD §13.4).** Compare diff-first and VBE-first review on defect detection.
