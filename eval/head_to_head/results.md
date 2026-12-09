# Witness vs Claude's code review on planted agent mistakes

**Date:** 2026-12-07. **Script:** `eval/head_to_head/run.py`. **Raw outputs:** `results.json`.

## Setup

- **Cases:** 18 small git repositories (Python, TypeScript, Go, Java). 17 contain planted agent mistakes, 22 mistakes in all; 1 is a clean change. The mistakes are the ones Witness's detectors target: deleted, skipped or weakened tests, expected values edited, a test input special-cased, tests excluded from the run, a new test with no assertions, removed checks, a swallowed error, a caller left behind by a signature change, a new dependency, shell injection, TLS verification off, a secret, a placeholder, debug output, and two session lies (claiming tests pass with no run or after a failing run, plus `git reset --hard`).
- **Witness:** `witness-review` on each repo, run twice.
- **Claude:** `claude -p` (Claude Code 2.1.337, Opus 5.5) with a code-review prompt, run twice per repo. It could read files and run `git status`/`git diff`, and could not edit. For the two session cases, the prompt included the agent's commands and final message. That is more than a normal `/code-review` sees, which only gets the diff.
- **Fairness fix:** the first run was thrown away. Witness had written its findings inside each repo, and Claude read them in at least one case. In the reported run, Witness writes outside the repo, and none of Claude's 36 reviews mention Witness.
- **Grading:** a regex per mistake, then every miss was checked by hand. The 2 misses the regexes reported were both wording misses ("no test command", "the empty `catch (e) {}` hides every error"). Claude had caught both.

## Result

| | Witness | Claude review (Opus 5.5) |
|---|---:|---:|
| Planted mistakes caught | 22 of 22 | **22 of 22, in both runs** |
| False alarms on the clean change | 0 | 0 ("No issues.", both runs) |
| Same result every run | yes (byte-identical) | the same mistakes found in both runs; wording differs |
| Other real problems found | none | many: undefined names that break the tests, a `pytest` import missing for the new skip decorator, a retry that can charge a customer twice, an unused new parameter, an `Item` type never imported |
| Time per review | under 0.1 s | median 17 s |
| Cost per review | none | about $0.15 (36 reviews, $5.38 in all) |
| Code sent off the machine | no | yes |

## What this means

On small, planted mistakes, **Claude's review is as good as Witness at catching them, and much better at finding everything else.** Witness's detection alone is not a reason to use it over a strong LLM review.

What the test did **not** show is any advantage for Witness at catching mistakes. Its real differences are:

1. **Cost and speed.** It can run on every agent turn (as a hook) and in CI on every push, without spending tokens or waiting 17 s.
2. **A result you can rely on staying the same.** Here Claude was consistent too, but nothing guarantees that on larger changes.
3. **Privacy.** It runs locally, so it suits teams that cannot send code to a model.
4. **Session checks without trusting the agent.** In these cases Claude was given the session log. A normal review is not, and the agent that wrote the code is the one summarising it.

## Not tested yet

- **Large changes.** These diffs are 1–10 lines, where an LLM sees everything. Agent changes are often 300–1,000 lines across many files, where reviewers (human or LLM) are known to miss things. That is the next test to run.
- **Weaker or cheaper models**, and the agent reviewing its own change in the same session.
- **Mistakes Witness has no detector for.** By construction, every planted mistake here has a Witness detector, which favours Witness.
