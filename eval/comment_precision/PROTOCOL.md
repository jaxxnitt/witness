# Comment precision on real agent pull requests: protocol (committed before any result)

Question: when Witness reviews a real pull request written by an AI coding agent, what share of what it posts is
true, and what share is worth a reviewer's time? And on the same pull requests, how do the comments of the AI
reviewers those projects already used (CodeRabbit, Copilot code review, Cursor Bugbot, Greptile and others) compare?

## Selection (pick.py, frozen in prs.json before Witness runs)
- GitHub search, public repositories, primary language Python, pull requests created 2026-12-01..2026-12-17, newest
  first. None from the earlier agent-PR corpus (eval/agent_prs/prs.json); none from jaxxnitt repositories.
- Agent signatures as in eval/agent_prs/PROTOCOL.md (Claude Code, Codex, Claude co-author, Copilot coding agent,
  Devin).
- 100 pull requests: 70 merged and 30 closed without merging, taken round-robin across the signatures.
- Eligible: 1-50 changed files, at most 3,000 changed lines, at least one changed non-test `.py` file; repository at
  most 300 MB, not archived, not a fork; at most 2 per repository.
- A pull request that can't be fetched or reviewed is recorded as an error and replaced by the next eligible one.

## Run (run.py)
- Witness v0.5.0 (the tag), `pr-comments --run --json`, the diff from the merge-base to the pull request's head.
- Project environment: a fresh virtualenv per pull request with pytest and the project's declared dependencies
  installed from wheels only (`pip install --only-binary=:all:`; no package build or setup code runs at install),
  at most 5 minutes; if that fails, Witness's own Python. The behaviour diff runs in the OS sandbox (macOS).
- Recorded per pull request: every inline comment, the summary's guidance items, the behaviour ledger (what ran and
  why not), seconds taken.
- Other reviewers: every review comment on the pull request by a known AI reviewer account (coderabbitai[bot],
  copilot-pull-request-reviewer[bot], cursor[bot], greptile-apps[bot], gemini-code-assist[bot], qodo-merge-pro[bot],
  ellipsis-dev[bot], sourcery-ai[bot], graphite-app[bot], claude[bot]), fetched from the GitHub API.

## Items and labels
An item is one Witness inline comment, one Witness guidance line, or one other reviewer's comment. For each:
- true / false: every factual statement in it is correct for this diff (false if any one isn't);
- useful / noise: a careful reviewer of this pull request would want to read it before merging.
Labels are given on a sheet where each item shows the pull request link, file, line and text; item order is
shuffled and the source column is hidden until labelling is done. Witness's style may still be recognisable.
Labeller 1 is Witness's builder. Labeller 2 is a fresh model with no Witness context, given the same sheet and the
diff. Both sets are published with every item; disagreements are reported, not resolved away.

## What is published, whatever it shows
- Witness: items per pull request; share false; share noise; share false-or-noise (target, set now: under 1 in 10).
- The same for the other reviewers, on the pull requests where they commented, by labeller.
- Behaviour diff run rate: changed Python functions compared, out of all changed Python functions.
- Every item with its labels, so anyone can check any of them.
The first numbers are published as measured. Fixes made after seeing them are measured on a new sample.

## Limits, stated with the result
One labeller built Witness. Item-level precision, not recall: a pull request with no comments counts as no items.
The other reviewers' comments are whatever those projects got; their configuration is unknown. An agent signature
does not prove a human didn't edit the pull request.

## Amendment, 2026-12-18, before any labelling

- Reviewer names ("Witness", "CodeRabbit") and bot markup (HTML comments, images, "Prompt to fix" blocks) are removed
  from item text so the source is not named. Writing style can still hint at the source; that is a known limit.
- A bot's review body that only lists its own inline comments ("Actionable comments") is not an item, because each
  listed comment is already an item.
- 2 of the 100 pull requests timed out (20 minutes) and have no Witness output; they are reported as timeouts.
- Result: 570 items from 82 pull requests (16 of the 98 reviewed pull requests got no comments).

## Amendment 2, 2026-12-19

- A reviewer's comment written on an earlier commit of the pull request is judged as of that commit, because a later
  push may have fixed what it found. The sheet shows that commit, and the code excerpt is taken from it. 22 of the 23
  CodeRabbit items were written on earlier commits. The item ids and order are unchanged.
- The model labeller's first pass judged those 23 items against the final commit; they were labelled again against
  their own commits, and only the second pass counts. Both passes are kept.
