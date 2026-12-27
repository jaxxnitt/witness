# Getting started checklist

Witness is an AI pull request reviewer that runs old and new code and shows where results differ. Use this checklist for a first local run.

## Before you start

- Use Python 3.9 or later and make sure git is installed.
- Install pytest in the same environment when you want the behaviour diff.
- Decide whether the AI review may run, or start with `--no-ai` so nothing leaves your machine.

## First run

1. Run `witness-review demo` to see a small offline example.
2. In your own repository, run `witness-review --repo .` on an uncommitted change.
3. Read `.witness/review.json` and check whether each finding was shown by running code or is an AI reading.

## If something fails

- If no functions were compared, confirm pytest is available to the Python Witness uses.
- If the sandbox is unavailable, read `SECURITY.md` before disabling it.
- If a finding is intended, record the reason next to the code as the README describes.

## Reporting an issue

Include your operating system, Python version, the exact command, and a small repository or diff that reproduces the result.
