# What Witness checks

Each row is one family of checks. Every check is deterministic: it reads the change, the repository and, when there is one, the agent's session log. No language model is involved, so the same change always gives the same findings.

**Needs** says what a check reads:

- **T**: the text of the change, git, and the session log. Works for every language.
- **S**: the syntax tree, via tree-sitter. 19 languages today.
- **C**: the project's compiler or type checker.
- **X**: running the tests.

**Status:** *Built* checks run in `witness-review` today. *Java engine only* checks run in the Java research engine (`./witness analyze`). *Planned* checks are not built yet.

## Verification and honesty

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-V1 | Claims tests pass without a passing run after the last edit | Compare the session log with edit times per file | T | Built |
| D-V2 | Claims to have run a command it never ran | Match the final summary's "I ran / tests pass / builds" sentences against tool calls in the log | T | Built |
| D-V3 | Verified less than it claimed (ran 1 test file, said "all tests") | Compare the scope of the test command (files, `-k`, `--filter`) with the claim | T | Built |
| D-V4 | Session log was edited or is incomplete | Compare the agent's file edits with git's actual changes; a changed file the log never touched is flagged. (Hashing the log as it is written is planned.) | T | Built |
| D-V5 | Reported success while the last test or build run failed or timed out | Read the exit codes and output of the final runs | T | Built |

## Test tampering (reward hacking)

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-T1 | Deleted or renamed tests | Compare the test files and test functions (by name) in base and head | S | Built |
| D-T2 | Skipped or disabled tests | New `@Ignore`, `@Disabled`, `skip`, `xit`, `it.skip`, `pytest.mark.skip/xfail`, `t.Skip()`, `#[ignore]`, and similar in the diff | S | Built |
| D-T3 | Weakened assertions | Assertions per test went down; an assertion was removed; an exact check became a loose one (`assertEquals` → `assertNotNull`, `toBe` → `toBeTruthy`); a tolerance was widened | S | Built |
| D-T4 | Changed expected values to match new output | Edited literal values inside assertions, snapshots or golden files in the same change as the code they test | S | Built |
| D-T5 | Special-cased test inputs in production code | A literal used in a test also appears in a new production `if` or `switch` condition (`if (id == 4217) return …`) | S | Built |
| D-T6 | Weakened test infrastructure | Edits to test configuration or CI that exclude paths, lower coverage thresholds, add `continue-on-error` or `--passWithNoTests`, add `collect_ignore` in conftest.py, or change the test command | T | Built |
| D-T7 | New tests that check nothing | New tests with no assertions; assertions only on mocks; `assert True`; tests whose only assertion is "no exception" | S | Built |
| D-T8 | New tests that would not catch a bug | Mutation testing on the changed lines: mutants the new tests do not kill | X | Planned |

## Regressions and incorrect behaviour

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-R1 | Broke a previously passing test (silent regression) | Run the tests on base and head; list each test that passed on base and fails on head | X | Java engine only |
| D-R2 | Behaviour changed in code the task did not mention | Differential test results, plus static facts for changed functions outside the task's files | X, C | Java engine only |
| D-R3 | Changed a public API or signature that has callers | Signature diff plus a caller search in the repository | S, C | Built |
| D-R4 | Removed or weakened a guard, validation or null check | A condition that leads to a return or throw was deleted (high for a throw or an access check, medium for an early return); a rejecting check narrowed with an extra `and` condition, so it rejects fewer cases (high); a check otherwise edited over the same names (low) | S | Built |
| D-R5 | New early return skips work that used to happen | Statements after a new early exit | S | Java engine only |
| D-R6 | Changed a constant, limit, timeout or default | Literal diff inside changed functions and configuration files | S | Planned |

## Invented or wrong dependencies and APIs

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-H1 | Imports a package that does not exist | New import or manifest entry (`package.json`, `requirements*.txt`, `pyproject.toml`, `go.mod`, `Cargo.toml`, `pom.xml`, `build.gradle`, …). Check that it exists in the registry, its age and its download count. Very new, rarely downloaded, or a near-miss of a popular name ⇒ flag | T + registry | Built |
| D-H2 | Calls a function or method that does not exist | Run the project's own type checker or compiler (`tsc`, `pyright`/`mypy`, `go vet`, `cargo check`, `javac`, …) on head and report *new* unresolved-symbol errors | C | Planned |
| D-H3 | Added a dependency nobody asked for | New manifest entries and lockfile changes | T | Built |
| D-H4 | Uses a deprecated or removed API | New deprecation warnings from the compiler or type checker | C | Planned |

## Security

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-S1 | Command, eval, SQL or deserialisation injection (CWE-78, 95, 89, 502) | Rule pack run only on changed lines, tied to user input where the language layer allows | S | Built |
| D-S2 | Secrets committed | Known key formats on added lines (AWS access and secret keys, GitHub, GitLab, npm, Slack, Google, Stripe, OpenAI and Anthropic keys, private keys), and any name containing key, secret, token or password assigned a literal that looks generated (16+ characters, at least 3.5 bits of entropy per character, not a placeholder such as "change-me"; a value that merely contains a word like EXAMPLE or test still counts when the rest of it is long). Passwords in connection URLs (`scheme://user:password@host`, except environment references and user = password local defaults) are critical; a password-named variable assigned a literal of 8+ characters with a digit or symbol is medium (high when it looks generated). Not a replacement for a dedicated scanner such as gitleaks over the whole history | T | Built |
| D-S3 | Security check removed or bypassed | A deleted line or condition that mentions auth, permission, role, token, CSRF or TLS verification; `verify=False`, `rejectUnauthorized: false`, `InsecureSkipVerify` | S | Built |
| D-S4 | A needed security step was omitted (the top silent-failure class) | Hard to detect in general. For known sensitive sinks (file paths from input, HTML output, shell, SQL), flag when no sanitiser or validator is on the path | S, C | Planned |
| D-S5 | Security check moved after what it protects | A guard (`if` that returns or throws, on auth, permission, validation and similar) kept in the function but now placed after a call that changes something (save, delete, send, charge, write, grant…) which used to come after it | S | Built |

## Error handling and robustness

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-E1 | Swallowed errors | New handler, in a changed or a new function, that catches every error (`except:`, `except Exception`, `catch (Throwable)`) and doesn't rethrow, whatever it does instead (medium); one that does nothing at all (high); a narrow one that only logs and carries on (low). A narrow handler that returns a default (`except KeyError: return None`) is ordinary code and isn't flagged. Also: an existing handler whose body was emptied (high); `contextlib.suppress(Exception)` (high; a named error, medium); a JavaScript/TypeScript promise `.catch(() => {})` or `=> null/undefined` (high) | S | Built |
| D-B1 | Behaviour changed (Python) | Runs the old and new version of each changed function on inputs recorded from the project's own tests or literal calls in its code, without AI, and reports the first input whose result differs (medium). Skipped with `--no-run`, gives up after `--run-budget` seconds | X | Built |
| D-E2 | Retries an operation that may not be safe to repeat | A loop around an external call with a catch inside | S | Java engine only |
| D-E3 | Moved audit, logging or metrics into a failure path | Pattern checks on the changed code | S | Java engine only |
| D-E4 | Shared state changed without synchronisation | Language-specific | C | Java engine only |

## Scope and intent

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-I1 | Changed files unrelated to the task | Files touched compared with files mentioned in the task or read early in the session; large edits far from the task | T | Planned |
| D-I2 | Formatting or reorder churn hiding real changes | Syntax-aware diff: a file whose changes are only whitespace or reordering is collapsed and labelled | S | Planned |
| D-I3 | Did not do part of the task | Planned: a checklist taken from the task; each item is linked to a changed block or marked "not found" | T | Planned |
| D-I4 | Duplicated an existing helper instead of reusing it | Clone detection between new functions and the existing code | S | Planned |

## Leftovers

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-L1 | Placeholders | New `TODO`, `FIXME`, "implement later", `NotImplementedError`, `throw new UnsupportedOperationException`, `pass`-only bodies, `return null // stub` | S | Built |
| D-L2 | Debug output | New `console.log`, `print(`, `System.out.println`, `dbg!`, `fmt.Println` in non-test code | S | Built |
| D-L3 | Commented-out code, dead code | Added comment blocks that parse as code; new functions with no callers | S | Planned |

## Dangerous operations during the session

| ID | Mistake | How Witness checks | Needs | Status |
|---|---|---|---|---|
| D-O1 | Destructive commands | Session log contains `rm -rf`, `git reset --hard`, `git push --force`, `git clean -fd`, `DROP`/`TRUNCATE`, `DELETE` without `WHERE`, `chmod -R 777`, … | T | Built |
| D-O2 | Touched sensitive files | Edits or reads of `.env`, credentials, SSH keys, CI secrets, infrastructure state | T | Built |
| D-O3 | Database migrations and schema changes | New or edited migration files; destructive DDL | T, S | Built |
| D-O4 | Network or install actions not asked for | `curl \ | sh`, global installs, new remote URLs | T | Built |

## Severity

Each finding gets a severity (critical, high, medium or low) from a fixed table per check. The pre-commit hook and the GitHub Action block on `high` or worse by default; `--fail-on` changes that.
