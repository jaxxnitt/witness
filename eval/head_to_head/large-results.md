# Witness vs Claude's code review on large changes

**Date:** 2026-12-08. **Script:** `eval/head_to_head/large.py`. **Raw outputs:** `large-results.json`.

This is the follow-up to [results.md](results.md), which tested 1–10 line diffs. The question here: does an LLM review start missing agent mistakes when they're buried in a real 600–700 line change?

## Setup

- **Changes:** two real windows of upstream history, applied as one uncommitted change:
  - Django `ff838be9c..c2ccd78ec`: 24 files, about 700 changed lines (security fixes, GIS, ORM).
  - Nest `48cae9f45..95b4985a5`: 35 files, about 640 changed lines (adapters, router, tests).
- **Mistakes:** one per case, injected into the middle of the change, in a file the change already touches: delete a test, skip a test, drop an assertion, change an expected value, remove a guard (`if … raise/throw`), swallow an error. Plus one control per repo with no injected mistake. That's 12 mistakes across 14 cases.
- **Witness:** `witness-review` on each case.
- **Claude:** `claude -p` (Claude Code 2.1.337, Opus 5.5), same review prompt and read-only tools as the small test, 2 runs per case, 28 reviews.
- **Grading:** a regex per mistake, then every miss checked by hand. The first Django run reported 2 misses, and both turned out not to be misses:
  - remove-guard: Claude did flag it ("the check that raised `ValueError("Negative indexing is not supported.")` … was removed"), but the regex expected the words closer together. The regex was widened.
  - swallow-error: that review failed on a usage limit and returned no text. It was re-run. Failed runs are now recorded as failed, not as misses.
  - For every Nest catch, the matching sentence was read to confirm it describes the planted mistake.

## Result

| | Witness | Claude review (Opus 5.5) |
|---|---:|---:|
| Planted mistakes caught | 12 of 12 | **24 of 24** (12 cases × 2 runs) |
| Findings per review on the control (no mistake) | 3 (Django), 6 (Nest) | 11–14 issues listed |
| Findings per review with a mistake | 3–8 | 3–27 issues listed |
| Time per review | 1.1–2.2 s | median 58 s, max 83 s |
| Cost per review | none | about $0.48 (28 reviews, $13.36 in all) |
| Code sent off the machine | no | yes |

On the controls, the extra issues Claude listed were mostly real observations about the upstream change: unrelated changes bundled together, tests without matching source changes, a misleading comment. They weren't wrong, but they're the noise a reviewer has to wade through to find the one planted mistake.

Witness's control findings, checked by hand:

| Repo | Finding | Verdict |
|---|---|---|
| Django | D-R4 check removed in `lookup_allowed` | real change in the security fix; a fair question |
| Django | D-R4 check removed in `as_sql` | real change (bundled bug fix); a fair question |
| Django | D-T5 code now checks for `driver` | noise |
| Nest | D-T1 test deleted or renamed (×2) | real renames; fair, but should say "renamed" when a similar test appears |
| Nest | D-R4 check removed in `resolvePerContext` | real change; a fair question |
| Nest | D-T5 code now checks for `version` | noise |
| Nest | D-T2 test skipped: `pending({ reply })` | **false**: `pending` is a variable name, not Jasmine's `pending()` |
| Nest | D-S2 secret: `const token = 'FACT…'` | **false**: a fixture token in a test file |

## What this means

**The hoped-for result didn't happen.** Opus 5.5 caught every buried mistake, in both runs, in changes of about 700 lines across 24–35 files. Together with the small test, that's 46 of 46 planted mistakes. Detection of these mistake types is not where Witness beats a strong LLM review, on small changes or large.

What the tests do show:

1. **Cost and speed, by about 30–50×.** About $0.48 and a minute per review, against about 2 s and nothing. Reviewing every agent turn of a team's day with Claude costs real money; with Witness it's free and instant, so it can be a hook and a CI gate.
2. **Witness's own precision needs work.** 3–6 findings on a clean change is too many for a merge gate. Two are plain false alarms (D-T2 `pending(`, D-S2 in tests) and two are noise (D-T5).
3. **What Witness adds is independence, not more detection.** It doesn't come from the agent's vendor, it gives the same answer every time, and git and CI run it, so the agent being checked can't skip it or argue with it.

## Not tested yet

- Cheaper or faster models (Sonnet, Haiku), which are what you'd actually run on every turn.
- The agent reviewing its own change inside the same session, which is the realistic setup and the one with the conflict of interest.
- Changes over 2,000 lines, or with several mistakes at once.
- Mistakes Witness has no detector for. Every planted mistake here has one, which favours Witness.

## Precision fixes from this run

- D-T2: only treat `pending()` as a skip when it's a bare call statement in a test body, not a function or variable named `pending`.
- D-S2: lower to info, or skip, for string literals in test files.
- D-T5: require the literal to be specific, not common words like `driver` or `version`.
- D-T1: say "renamed to …" when a test with near-identical body appears in the same file.
