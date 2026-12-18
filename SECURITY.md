# Security policy

Witness reads untrusted code: pull requests, and changes written by AI agents. Its default review also runs the
changed Python functions, as the project's own tests do. A hole in Witness can therefore let a change take over the
machine or CI job that checks it. Please report one privately.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a
vulnerability**. Only the maintainers see the report. Please don't open a public issue for a security problem.

Include what you ran (command, version or commit), what happened, and a minimal repository or change that shows it.
You'll get an answer within 7 days. A confirmed problem is fixed on the main branch, released, and credited to you in
the release notes unless you'd rather not be named.

## What counts

- Code from the reviewed repository running where it shouldn't, for example while Witness only reads it (the class
  of the parse-cache issue fixed in commit 2f5a445).
- A way out of the sandbox the behaviour check and the AI probes run in: network access, file writes outside the
  scratch directory, or starting programs other than the allowed ones.
- Secrets (an API key, a GitHub token) leaking into comments, logs or files Witness writes.
- A change that makes Witness skip or silence its own findings.

Running the repository's tests is by design: the behaviour check executes the code under review, as `pytest` would.
That code runs under operating-system isolation where available: `sandbox-exec` on macOS, and `bubblewrap` (`bwrap`)
on Linux when it is installed and allowed to create namespaces (default Ubuntu 24.04 and GitHub's runners usually
refuse). Both deny network access, file writes outside the temporary folder, and reading files under your home folder
other than the repository, Witness and the Python installation running the code. The code also gets an environment
built from an allowlist (PATH, locale, temporary-folder and Python settings, HOME pointed at an empty folder), so
tokens and keys in your shell or CI job are not passed on; `WITNESS_PASS_ENV` names extra variables a test suite needs. Without either,
only an in-process guard applies, which replaces Python's `open`, `os` and `socket` functions and which code can get
around. `--no-run` turns the behaviour check off. In CI, don't run it on pull requests from forks you don't trust.

## Supported versions

Security fixes go into the main branch and the next release. Older releases are not patched.
