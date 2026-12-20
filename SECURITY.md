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
That code runs under operating-system isolation: `sandbox-exec` on macOS with a deny-by-default profile, and
`bubblewrap` (`bwrap`) on Linux when it is installed and allowed to create namespaces. The code may write only into a
private folder made for that run (its `TMPDIR` and `HOME`), has no network of any kind (including Unix sockets and DNS
on macOS). What it can read differs by platform:
- **Linux:** only the system folders Python needs (`/usr`, `/etc`, `/lib*`, `/bin`, `/sbin`), the repository,
  Witness, the Python installation running it and its private folder. It has its own process namespace and `/proc`,
  so other processes (a CI job's environment and tokens) are out of reach, and host sockets under `/run` are too.
- **macOS:** files under your home folder other than the repository, Witness and the Python installation are out of
  reach, but files elsewhere (for example `/tmp`, `/opt`, other volumes) are readable. An allowlist like Linux's is
  planned; until then, don't keep secrets outside your home folder on a machine where you review untrusted code.

Git config (where CI job tokens are kept), `.git-credentials` and `.netrc` are hidden even inside readable folders.
Values that look like secrets (tokens, keys, passwords in URLs or assignments) are shown as
`[redacted: looks like a secret]` in what Witness prints and posts, and a pull request comment posted from a run without
an OS sandbox shows no values at all. On Linux the code is also limited in memory
(4 GB address space), file size and CPU time. It gets an environment built from an allowlist, so tokens and keys in your shell or CI job
are not passed on; `WITNESS_PASS_ENV` names extra variables a test suite needs. It may start other programs, which
inherit the same limits. The escape tests are `SandboxEscapeTest` in `tools/witness_review/test_detectors.py`.

On GitHub's Ubuntu 24.04 runners, which stop unprivileged user namespaces through AppArmor, the Action allows them for
that job (`sysctl kernel.apparmor_restrict_unprivileged_userns=0`; the runner is a throwaway VM) so bubblewrap works.
Without an OS sandbox (Linux without a working bubblewrap), Witness
skips the behaviour check and says so. `--allow-unsandboxed` (`run: force` in the Action) runs it anyway with only an
in-process guard, which code can get around; use it only on code you trust.

## Supported versions

Security fixes go into the main branch and the next release. Older releases are not patched.
