# Every finding on the 50 performance commits, labelled

**Date:** 2026-12-17. The 10 most recent non-merge commits (at most 500 changed lines) of Django, Nest, Spring
PetClinic, Gin and Tokio, each reviewed against its parent with the default options. Timings: [`perf.md`](perf.md).
These are real commits by the projects' maintainers, so a finding that blocks is almost always a false alarm.

## First run (before the fixes below)

5 findings, 3 of them high (blocking). Labelled by reading each commit:

| Repository | Commit | Finding | Label |
|---|---|---|---|
| django/django | f608b2407e | medium D-O3 "Database migration changed" on `tests/migrations/test_operations.py` | **False alarm**: a test file in a folder named migrations |
| nestjs/nest | e7cd2e76af | high D-E1 empty `catch` in `takeFirst()` | **False alarm at high**: the handler's comment explains why errors from teardown are ignored |
| spring-projects/spring-petclinic | 1fc12f5745 | high D-T3 "5 → 4 assertions" | **False alarm**: the test was rewritten in a fluent style whose nested `assertThat` calls were not counted |
| gin-gonic/gin | e8f24969d5 | low D-T1 "renamed ... with the same body" | **Inaccurate**: the body changed (expected status 404 → 200, an intended feature) |
| tokio-rs/tokio | d4bd7064 | high D-R3 "2 other files call it and 2 of them were not changed" | **False alarm**: those files call their own function of the same name |

Each was fixed with a test: test files are not migrations; an empty handler with an explanatory comment is low; a
fluent chain counts the assertions nested in it; a rename says when the body changed; a file that defines its own
function of the same name is not a caller.

## After the fixes

2 findings, both low, nothing blocks:

| Repository | Commit | Finding | Label |
|---|---|---|---|
| nestjs/nest | e7cd2e76af | medium D-E1 "ignores any error on purpose, says its comment. Is that still right for every error it can catch?" (medium since round 3: a comment is cheap for an agent to write) | Fair question, not a bug |
| gin-gonic/gin | e8f24969d5 | low D-T1 "renamed ... and its body changed slightly. Was what it expects changed on purpose?" | Fair question: it was, the commit adds QUERY to `Any` |

The fixes were made on these same commits, so this second run is not an unbiased measure of false alarms on new
code; the first run is.
