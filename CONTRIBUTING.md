# Contributing to Witness

Thanks for helping. The most useful contributions are reports of **false alarms** and **missed mistakes** on real
code: each one becomes a test, and the checks get better because of them.

## Reporting

- **False alarm**: Witness flagged correct code. Use the *False alarm* issue form.
- **Missed mistake**: Witness said nothing about a real problem. Use the *Missed mistake* form.
- **Bug**: a crash, wrong output, or a command that doesn't work as documented. Use the *Bug* form.
- **Security problem**: don't open an issue. See [SECURITY.md](SECURITY.md).

A minimal repository or a pair of commits that reproduces the problem is worth more than a long description.

## Setting up

```bash
git clone https://github.com/jaxxnitt/witness
cd witness
python3 -m venv .venv
.venv/bin/pip install -r tools/requirements.txt
cd tools && ../.venv/bin/python -m unittest witness_review.test_detectors witness_review.test_ai_stages
```

The tests take about three minutes, because some of them run Witness's behaviour check on small sample repositories.

## Changing or adding a check

Every check lives in `tools/witness_review/` and is listed in [`docs/detectors.md`](docs/detectors.md). A change to a
check comes with:

1. **A test for what it should catch**, written as a small base and head pair (see `SeededMistakes` and
   `PrecisionTest` in `test_detectors.py`).
2. **A test for what it must not catch**: the correct code closest to the mistake (a refactor, a moved check, a
   parametrized test). Most false alarms come from this side.
3. **A run on real history**: run the changed check over recent commits of a real repository (Witness's own history
   works) and say in the pull request how many findings it raised and how many of them were right.
4. **The docs**: update the check's row in `docs/detectors.md` if what it catches changed.

Findings are written as a question a reviewer can answer, point at one line, and say why the line matters. A check
that can't tell when it is wrong should report at `low` or `medium`, never `high`: `high` blocks commits.

## Pull requests

- Keep a pull request to one change, with a commit message that says why.
- Run the tests, and run Witness on your own change (`tools/witness-review --repo .`); mention anything it flags.
- Python 3.9 is the oldest supported version: don't use syntax newer than it.

## Conduct

Everyone taking part is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).
