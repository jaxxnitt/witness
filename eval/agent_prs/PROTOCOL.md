# Agent-PR corpus: protocol (written and committed before any result)

Question: on real pull requests written by AI coding agents, how often does Witness (default static checks) block a
pull request wrongly, and what do its blocking findings say that the human reviewers merged anyway?

## Selection (select.py, frozen before running Witness)
- Source: GitHub search, public repositories, primary language Python, pull requests merged 2026-11-01..2026-12-15,
  newest first (`--sort created --order desc`).
- Five agent signatures, 20 pull requests each (100 in all):
  1. body contains "Generated with Claude Code"; 2. body contains "chatgpt.com/codex"; 3. body contains
  "Co-Authored-By: Claude" (and not 1); 4. author `app/copilot-swe-agent`; 5. author `devin-ai-integration[bot]`.
- Eligible: merged; 1-50 changed files and at most 3,000 changed lines; at least one changed file in a language
  Witness reads; repository at most 300 MB, not archived, not a fork; at most 2 pull requests per repository in the
  whole corpus; not a jaxxnitt repository.
- At least 30 must change a test file. If the first 100 have fewer, each signature's list is walked further, adding
  only pull requests that change a test file, until 30 do (the corpus then has more than 100).
- A pull request that can't be fetched or reviewed is recorded as an error and replaced by the next eligible one
  from the same signature. Errors are reported.

## Run (run.py)
- Witness at the commit that adds this protocol (recorded in results.json), `--no-run` (the behaviour check would
  run 100 unknown projects' code without their environments), `--session none`, default `--fail-on high`.
- The diff is the pull request's: merge-base of its base and head commits, to its head commit.

## Labels (written after the run, by two labellers, independently)
For each blocking finding (high or critical):
- correct: what it says is true of this diff, and a careful reviewer would want to know it before merging;
- debatable: true, but a reasonable reviewer may not think it worth raising or blocking on;
- wrong: what it says is false, or it is about something that doesn't run (generated files, fixtures, docs).
Labeller 1 is Witness's builder; labeller 2 is a fresh model with no Witness context, given only the diff excerpt
and the finding. Disagreements are reported, not resolved away.

## What is published, whatever it shows
- Wrong-block rate: pull requests with at least one blocking finding labelled wrong by labeller 1, out of N; and the
  same by labeller 2.
- Blocked rate, and every blocking finding with its pull request link and both labels.
- The first number is published as measured. Fixes made after seeing it are measured on a new sample.

## Limits, stated with the result
Merged pull requests only: human reviewers already accepted them, so this measures false blocks and what reviewers
let through, not how many bugs Witness catches. Static checks only. One labeller built Witness. An agent signature
does not prove a human didn't edit the pull request.
