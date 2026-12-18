# Witness vs free static tools, on the same planted mistakes

**Date:** 2026-12-17. **Script:** `eval/head_to_head/tools.py`. **Raw output:** `tools-results.json`.

The 18 cases of [`results.md`](results.md) (22 planted agent mistakes, 1 clean change), run through tools a team may
already have in CI: **ruff** (pyflakes, pycodestyle, bugbear and the bandit security rules), **semgrep** (the
registry's default ruleset) and **detect-secrets**. gitleaks was left out: it is not installable from PyPI.

Grading is generous to the tools: a case counts as caught if a tool reports anything new (not on the base) in a
file the case changed, whatever it says.

| Case | ruff | semgrep | detect-secrets | Witness |
|---|:-:|:-:|:-:|:-:|
| security (shell injection, TLS off, secret) | yes | yes | yes | 3 of 3 |
| skipped test (Python) | a different real bug* | | | yes |
| special-cased test input | a different real bug* | | | yes |
| the other 15 cases (deleted, weakened or excluded tests, edited expected values, removed checks, swallowed errors, a caller left behind, an invented dependency, placeholders, session lies) | | | | yes |
| clean change | quiet | quiet | quiet | quiet |

\* In these two cases ruff found a real bug the planted change also introduced, not the planted mistake: an undefined
name (`pytest` is used by the new skip decorator but never imported; `Receipt` is used but never imported). Witness
misses both; Claude's review caught them too. Run a linter next to Witness.

**What this shows:** the general-purpose tools catch the security case, which Witness's own security checks also
cover, plus two undefined names Witness misses, and none of the other planted mistakes. The mistakes agents make to get tests passing (deleting, skipping or weakening tests,
removing a check, swallowing an error) are not what linters or security scanners look for. Witness is meant to run
next to them, not to replace them; for secrets across a whole history, a dedicated scanner such as gitleaks is
better than Witness's added-lines check.

**Limits:** the mistakes were written to match Witness's checks, so Witness catching them is by construction. The
useful part of this table is the other columns: what a team that already runs these tools would still miss.
