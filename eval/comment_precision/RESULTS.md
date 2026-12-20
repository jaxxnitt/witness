# Comment precision on 100 fresh agent pull requests: results

Pre-registered in [PROTOCOL.md](PROTOCOL.md) ("published whatever it shows"). Target there: under 1 in 10 of
Witness's comments false or noise. **Witness missed it by far.**

## Headline: Witness v0.5.0, as registered

98 pull requests reviewed (2 timed out), 570 items from 82 of them. Labelled blind (source names removed) by a model
labeller: 8 agents with read-only git, each comment judged at the commit it was written on (amendment 2).

| source | items | false | false or noise | useful |
|---|---|---|---|---|
| Witness guidance ("to make this easier to trust") | 300 | 66% | 96% | 12 |
| Witness line comments | 247 | 54% | 97% | 7 |
| CodeRabbit | 23 | 0% | 22% | 18 |

Recompute: `python eval/comment_precision/score.py eval/comment_precision/key.json eval/comment_precision/labels-model-v0.5.0.json`.
Witness's raw output is `results.json`; labels with the labeller's note per item are `labels-model-v0.5.0.json`.

## After fixes (post-hoc, not evidence of improvement on new pull requests)

Fixes were made after reading these labels, then Witness (commit 73b8e67) was run again on the same 98 pull requests
and its new output labelled by 8 fresh model agents with the same brief. Because the fixes were tuned on these pull
requests, this shows what changed on them, not how Witness does on pull requests it hasn't seen.

| part of the review | items | false | false or noise | useful |
|---|---|---|---|---|
| line comments | 134 | 12% | 93% | 9 |
| "also worth a look" | 104 | 12% | 99% | 1 |
| guidance | 55 | 75% | 96% | 2 |
| behaviour changes seen by running code | 14 | 7% | 100% | 0 |

Recompute: `python eval/comment_precision/score.py eval/comment_precision/key-73b8e67.json eval/comment_precision/labels-model-73b8e67.json`
(output: `results-dev-73b8e67.json`).

What it says: false statements fell (54% to 12% on line comments), but almost nothing Witness said was worth a
reviewer's time. Later changes (line comments only with proof, every finding shown, exact values) have not been
measured on this or any sample yet.

## Limits

- Labels come from a model, not people. The protocol's human labeller (the author) has not finished, and an outside
  human labeller has not been found. Writing style can hint at the source even with names removed.
- CodeRabbit is the only other reviewer that commented on these pull requests, so it is 23 items; Copilot, Bugbot and
  Greptile had none here.
- Owed: a fresh sample of pull requests, a tagged release, an outside human labeller, and the same rules for every
  reviewer.
