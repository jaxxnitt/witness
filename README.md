# Witness

**Witness is an AI pull request reviewer that checks its findings against your code.** Claude Opus reviews the change; Witness then runs the old and new code where it can to confirm each finding, and adds what the diff doesn't show: callers the change left behind, functions deleted but still called, and the tests that reach it.

- **AI review, checked.** Each finding says how far it was checked: "shown by running the old and new code" (with the input and both results), or "not proven" when Witness couldn't confirm it. A finding is never hidden because it couldn't be proven; it is dropped only when running the code shows the new result is the right one.
- **Facts the diff doesn't show.** Callers outside the pull request that weren't updated, functions deleted but still called, the tests that reach the change, and, for Python, what the old and new version return on inputs from your own tests (`page(items, 2)` used to return `[5, 6, 7, 8, 9]` and now returns `[10, 11, 12, 13, 14]`). Code runs in a sandbox; when Witness couldn't run something, it says so.
- **Help to improve the pull request.** Callers to update, changed code no test reaches, behaviour changes worth stating in the description.
- **Inside the agent's loop.** `agent-check` gives a coding agent the exact facts (callers left behind, deleted functions still called) before it finishes, without AI.
- **A map of the codebase.** An interactive map shows how the code is built, where requests come in and how a change connects to the rest.

The AI review uses your Claude Code login or an `ANTHROPIC_API_KEY`, and sends the diff and the changed code to Anthropic. Without a model (or with `--no-ai`), Witness runs only its exact checks. Those miss most bugs: in an evaluation run outside this repository by a separate harness (48 planted bugs; its data isn't published yet), they caught 2 of 48 (4%), where Opus alone caught 42 (88%). So use that mode only for the in-loop agent check, not as a reviewer.

**What's measured so far:** until v0.6.0 Witness posted only the AI findings it could prove. On its first run on each of three bug sets it caught fewer bugs than Opus alone ([tables](#how-well-it-works)), and in a blind labelling of v0.5.0's line comments on 100 real agent pull requests, 97% were false or not worth reading, against 22% for CodeRabbit ([results](eval/comment_precision/RESULTS.md)). v0.6.0 posts every AI finding with its evidence; it hasn't been measured yet. Witness's static checks for agent shortcuts (deleted or weakened tests, removed checks, swallowed errors, secrets) are advisory and never block by default.

## Contents

- [Install](#install)
- [Quick start](#quick-start)
- [Checking changes](#checking-changes)
- [Checking inside the agent's loop](#checking-inside-the-agents-loop)
- [Exploring a codebase](#exploring-a-codebase)
- [Across services and repositories](#across-services-and-repositories)
- [Context for AI reviewers](#context-for-ai-reviewers)
- [How well it works](#how-well-it-works)
- [Status](#status)
- [Development](#development)

## Install

Witness needs Python 3.9 or later and git.

```bash
pipx install git+https://github.com/jaxxnitt/witness@v0.7.1
```

This installs the `witness-review` command. To run Witness from a clone instead, see [Development](#development).

## Quick start

See it on a small project first. The demo builds a shop project in a temporary folder, makes the kind of change a hurried agent might, and runs Witness on it in a few seconds, with no AI and no network:

```bash
witness-review demo
```

The behaviour diff runs your code's tests, so it needs pytest in the Python it uses. With pipx: `pipx inject witness-review pytest`. In your own projects Witness uses your project's virtualenv when it finds one (see `--python`).

In your repository, give your agent the in-loop check (Claude Code; other agents can run `witness-review agent-check` themselves):

```bash
witness-review agent-check --install
```

Check your uncommitted change, or your branch if everything is committed (behaviour diff plus advisory checks):

```bash
witness-review --repo .
```

## Checking changes

### What it checks

**What has evidence behind it:** callers a change left behind, functions deleted but still called, and (Python) behaviour changes seen by running the old and new code. **What doesn't yet:** the static checks in the table below. On 100 real agent pull requests they wrongly blocked 23 and correctly blocked none, and in a blind labelling of v0.5.0's comments 97% were false or not worth reading ([results](eval/comment_precision/RESULTS.md)), so they are advisory: they never block by default, and only a removed access check, a committed secret and a few other verifiable facts go on a line without a run behind them.

| Area | Examples |
|---|---|
| Honesty (Claude Code, local only) | Claims tests pass with no passing run after the last edit; claims to have run a command it didn't; reports success after a failing run. Read from the Claude Code session log on your machine; not available in CI or for other agents yet |
| Test tampering | Tests deleted, skipped or weakened; expected values edited to match the new output; test inputs hard-coded into production code; test config relaxed (including `collect_ignore` in conftest.py); new tests that assert nothing. A test that moved to another file, or was merged into a parametrized test that still checks every value it checked, is a note, not a block; a merge that drops a value names the value |
| Behaviour changes (Python) | Runs the old and new version of each changed function on inputs taken from your own code and tests, without AI, and shows where the results differ: an off-by-one appears as "old returns `[0 … 9]`, new returns `[10 … 19]`" |
| Regressions | Removed or weakened guards and validation (`if not admin` → `if not admin and total > 100`); signatures changed with callers left behind |
| Dependencies | New packages, including ones that don't exist in their registry |
| Security | Secrets (API keys, private keys, passwords in code or in connection URLs), injection, TLS verification turned off, removed auth checks |
| Error handling | Handlers that catch every error (`except Exception`, `catch (Throwable)`) without rethrowing, handlers that do nothing or were emptied, `suppress(Exception)`, and promise `.catch(() => {})` |
| Leftovers | Placeholders, stubs, debug output |
| Risky actions | `rm -rf`, `git reset --hard`, force pushes, reading `.env` files, skipping git hooks |

28 checks are built, for 19 languages. [`docs/detectors.md`](docs/detectors.md) lists each one, how it works, and which further checks are planned.

Every run that tries the behaviour check ends with one line saying what it compared, for example `Behaviour check: compared 2 of 3 changed Python functions; save: no inputs (no call with literal arguments in the code). Python: .venv/bin/python (the repository's .venv folder)`. If the change itself stops a module from importing (a package that doesn't exist, a syntax error), that is reported as a finding rather than quietly comparing less.

What the checks don't do: decide whether new logic is correct. Outside the behaviour check, a wrong calculation that touches no test, guard or error handler passes silently. The behaviour check covers Python only, and only functions that the project's own code or tests call with real values; it reports that a result changed, and a person decides whether the change was meant. It runs your repository's code, as your tests do, with network access and file writes outside the temporary folder blocked by the operating system on macOS, and on Linux when `bwrap` is installed (see [SECURITY.md](SECURITY.md)).

Each finding points to a line and is written as a question a reviewer can answer. For example: "Test `TestBasicAuthSearchCredential` now checks less: 12 → 11 assertions. Was a check removed to make it pass?"

Witness doesn't take the agent's word for anything. The checks on the change work the same with any agent (Claude Code, Cursor, Copilot, Codex) or with a person, because every change ends up as a git commit. The honesty checks compare what the agent *said* with what its session log *shows*, and today read only Claude Code's logs (`~/.claude/projects`), on your machine; `--session none` turns them off.

### From the command line

```bash
witness-review --repo .
```

Compares your working copy with `HEAD`, or with the point where your branch started if nothing is uncommitted. The results are written to `.witness/review.json`, which the editor extensions read.

| Option | Effect |
|---|---|
| `--base REF` | Compare with this branch or commit, for example `main` |
| `--staged` | Check only what is staged for the next commit |
| `--fail-on LEVEL` | Exit with status 2 on a finding of this severity or worse: `critical`, `high`, `medium`, `low` or `none` |
| `--registry` | Check that new dependencies exist in their package registry (uses the network) |
| `--session PATH` | The agent session log to check claims against. `auto` (the default) uses this project's latest Claude Code session if it changed in the last 12 hours, and says so when it does; `none` skips this |
| `--no-run` | Skip the behaviour check (static checks only) |
| `--python PATH` | The project's Python for the behaviour check. Default: `WITNESS_PYTHON`, then `$VIRTUAL_ENV`, then a `.venv` or `venv` folder in the repository that git doesn't track, else Witness's own (which, installed with pipx, won't have your project's packages) |
| `--require-run` | Fail when the change has Python functions but the behaviour check compared none of them, or its Python can't run the tests |
| `--run-budget SECONDS` | Give up on the behaviour check after this long (default 60) |

### Before every commit

```bash
witness-review --install-hook
```

Installs a git pre-commit hook that checks exactly what is staged and prints what it finds. It doesn't block by default; reinstall with `--fail-on high` to block once you trust its findings on your code. In the hook the behaviour check gives up after 20 seconds, so a commit never waits longer than that for it. It won't overwrite an existing hook. An agent that skips the hook is reported, because skipping git hooks is one of the risky actions Witness checks for.

If you use [pre-commit](https://pre-commit.com), add the `witness` hook from this repository instead.

### When a finding is intended

Put a comment with the detector and your reason within two lines of the finding:

```python
def refund(user, order):
    # witness: allow D-R4 admin check moved to the refund_view decorator
```

Once the comment is on your base branch, the finding stays in the review and on the pull request, marked as allowed with your reason, and no longer blocks. A comment without a reason is ignored. A comment added by the change under review only asks: the finding still blocks, with the request shown, so an agent can't excuse its own change. A person approves it by merging with the `witness-accepted` label (or, locally, by committing with `--no-verify`). An edited expected value in a test (D-T4) is a question on its own and only blocks when the same test was also weakened or skipped, so an intended change of behaviour with its test updated doesn't need a comment.

### On every pull request

Copy [`examples/github/witness.yml`](examples/github/witness.yml) into `.github/workflows/`. The check is advisory by default (`fail-on: none`): it reports and comments but doesn't fail; set `fail-on: high` and make it required only after you've seen its findings on your own pull requests. For the behaviour check, install your project's dependencies (and pytest) in an earlier step; Witness runs in its own environment and uses the job's `python3`, or the `python` input, for your code. It runs the pull request's code only under an OS sandbox: On GitHub's Ubuntu runners the Action installs bubblewrap and allows the user namespaces it needs for that job, so the check runs isolated; where no sandbox works, it is skipped with a note (`run: force` runs it anyway with only an in-process guard). Findings appear as annotations on the changed lines and as a table in the job summary.

Witness also posts a review on the pull request. To have it review with AI, pass an Anthropic API key as a secret (without one, it posts only its exact checks and says so in the review):

```yaml
      - uses: jaxxnitt/witness@v0.7.1
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

What goes on the changed lines, at most three comments, in this order (the rest are listed in the review summary):

- **Bugs shown by running code:** an AI finding Witness confirmed, with the input and the old and new results, or with a test that passes on the base branch and fails on the change.
- **Old tests fail on the new code:** Witness runs the base branch's own tests against the pull request's code, twice, in the sandbox. A test that passed before and fails now is posted on the changed function it calls, with the failure.
- **Callers left behind:** parameters changed and calls elsewhere weren't updated, or a function was removed and is still called. The comment lists the exact lines.
- **AI findings not proven:** what the AI review found that Witness couldn't confirm by running code (or couldn't run at all, such as a workflow file), marked "not proven" with the reason. A finding is dropped only when running the code showed the new result is the right one.
- **Behaviour changed when the pull request says it shouldn't** (a refactor, a rename, "no functional change"), and the advisory static checks (removed checks, deleted or weakened tests, swallowed errors, secrets).

Everything else is context in the review summary: behaviour changes the pull request means to make, the callers outside the pull request, and changed code no test reaches. A comment is never posted twice, and a reviewer can let a flagged pull request through with the `witness-accepted` label.

The AI review needs the project's test dependencies installed before the Witness step, so it can run the code. On a pull request from a fork, Witness runs none of its code: the AI still reviews, and its findings are posted as not proven. `ai: "false"` turns the AI off. The cost is printed in the review summary; reviews take a few minutes.

Witness can measure which kinds of its comments your team acts on (experimental, off by default). It reads its own comments on the last 30 closed pull requests. A comment counts as acted on if a person reacted 👍, or if, after the comment, the pull request changed the lines near it or a file it points to (a caller left behind is fixed at the call). It counts as dismissed if a person reacted 👎 or the pull request merged without either change. Reactions from bots don't count. `witness-review learned --slug OWNER/REPO` (with `GITHUB_TOKEN` set) prints the rates. In the Action, `WITNESS_LEARN=report` adds them to the review summary, and `WITNESS_LEARN=on` also moves a kind of comment your team almost never acts on (none of 14, or at most 1 of 25) into the summary, except on one pull request in four, so it stays measured. Bugs shown by running code, failing old tests, removed functions still called and AI findings are never moved.

To preview the review locally (it uses your Claude Code login if there's no key; `--no-ai` for the exact checks only):

```bash
witness-review pr-comments --base main
```

To keep untrusted code and model access on different machines, set `WITNESS_EXPLAIN=queue` and `WITNESS_EXPLAIN_CACHE=<shared folder>` where the code runs, for example in a container with no network. Witness then writes each question for the model to that folder instead of asking it. On a machine with model access, `witness-review answer-queue <shared folder>` sends each question to the model as plain text, with no tools, and saves the answer. Run Witness again and it reads the saved answers. Repeat until it writes no new questions; that usually takes a few rounds.

### In your editor (prototypes)

A [VS Code extension](vscode/), which also works in Cursor and Windsurf, and an [IntelliJ plugin](intellij/) show findings next to the code.

## Checking inside the agent's loop

For Claude Code, run this once in your repository:

```bash
witness-review agent-check --install
```

This adds a Stop hook to `.claude/settings.local.json`. When the agent is about to finish a turn that changed code, Witness checks the change against the whole repository. If the change reaches code the agent didn't edit, the agent gets a short brief with the exact lines before it can finish:

```text
PARAMETERS CHANGED, CALLERS NOT UPDATED (files you did not edit):
- django/utils/text.py::get_text_list: (list_, last_word=gettext_lazy("or")) -> (list_, sep, last_word=gettext_lazy("or"))
    django/contrib/admin/models.py:144  `sub_message["changed"]["fields"] = get_text_list(`
    django/contrib/admin/options.py:2856  `related = get_text_list(objs, _("and"))`
    django/core/management/commands/makemessages.py:373  `% get_text_list(list(self.extensions), "and")`
    … and 5 more
TESTS THAT REACH YOUR CHANGE (run them): tests/utils_tests/test_text.py, tests/admin_views/tests.py, …
```

This is real output from adding a required parameter to a function in Django. The brief reports:

- deleted or renamed functions that are still called;
- parameter changes whose callers weren't updated (an added optional parameter is reported as safe);
- changed function bodies that other files call (static: not run; the behaviour diff is what runs them);
- routes and calls between services that the change breaks (see [Across services and repositories](#across-services-and-repositories));
- the tests that reach the change, changed functions that no test reaches by the call graph, and uses of a changed function the call graph can't follow (`import … as`, stored references).

Each brief is given only once, so the agent can't get stuck in a loop. On Django (469k lines) the check takes about 5 seconds. The first run takes about 11 seconds while Witness builds its cache. Other agents can run `witness-review agent-check` directly and read the same brief.

## Exploring a codebase

```bash
witness-review codemap
```

Starts the code map at [http://localhost:8771](http://localhost:8771). The page updates itself when files change.

The map shows the codebase as a tree you open folder by folder, down to single functions. Select any item to see what it uses and what uses it, with arrows on the map and its code beside it.

**How it's built.** The overview shows the design of the whole codebase:
- the main parts of the code, in layers, each part using the parts below it;
- where the program starts: web routes, gRPC methods, message handlers, `main` functions and command-line entry points;
- how a request travels, from a route to the first code that reads or writes the database or calls another service;
- the data it works with: database tables and data classes, with their fields;
- what it talks to outside itself: databases, other services, files, message queues, and the settings it reads;
- the packages it depends on, and how much of the code its tests reach.

**Each file** shows its purpose, the routes it serves, what it talks to, its classes and what they extend, what other code can call, shared state, how often it has changed, and the test files that cover it.

**Each function** has a *What it does* summary, read from the code: when it runs, what the framework runs before it, what it takes, what it calls, what it returns and when, and what errors it raises. Spring Data repository methods are explained in words. For example, `findByLastNameStartingWith` reads as "Finds Owner rows whose lastName starts with the given value, one page at a time."

**Reading notes** point out language features that are easy to misread, on the lines where they appear. For example:
- `@Transactional` is skipped when a method calls another method in the same class;
- a `defer` inside a loop waits until the whole function ends;
- a Python default argument of `[]` is shared between calls.

There are notes for Python, JavaScript, TypeScript, Java (including Spring), Kotlin, Go, C# and Rust.

**Search** finds files and functions by name, and routes by URL. Searching for `GET /owners/1/pets/new` finds the handler for `/owners/{ownerId}/pets/new`.

**Reviewing a change.** With `--base main`, the map colours what the current branch changed, added and deleted. It also outlines the code that calls changed code, because that code can break too. Each changed function shows its diff, the callers that depend on it, and whether any test reaches it.

**AI explanations (optional).** *Explain with AI* asks Claude to explain a folder, file or function in plain English: what it's for, how it works, and what to watch out for. For a changed function, it explains what the change does and what could break. *Explain line by line* adds a short note above each group of lines.
- Witness uses your Claude Code login, or the Anthropic API if the `anthropic` package and a key are set up.
- Nothing is sent until you press a button.
- Answers are saved in `.witness/explain/` and reused until the code changes.
- Set `WITNESS_EXPLAIN=off` to turn this off.

| Option | Effect |
|---|---|
| `--base REF` | Review the current branch against this branch or commit |
| `--no-review` | Show the map without a change review |
| `--serve PORT` | Use a different port |
| `--html [FILE]` | Write a single page you can share, instead of starting the map. A saved page can't call Claude, so AI explanations need the running map |
| `--json [FILE]` | Write the map's data as JSON |

A call is drawn only when Witness can tell exactly which function it reaches, so a missing arrow is more likely than a wrong one.

## Across services and repositories

Services call each other through routes and messages, not function calls. Witness reads those from the code and links each call to the code that serves it:

- **HTTP:** routes in Spring, JAX-RS, ASP.NET, Express, Flask, FastAPI and Go routers, and calls made with RestTemplate, WebClient, Feign, HttpClient, fetch, axios, requests and `http.NewRequest`;
- **gRPC:** services defined in `.proto` files, the servers that implement them, and the clients that call them;
- **Messages:** queues, topics and event types.

A call is linked only when its host, path and method match exactly one route.

To see several repositories on one map:

```bash
witness-review workspace ../front-end ../carts ../orders ../user
```

This writes `witness-workspace.html`. Calls between services are drawn as orange arrows labelled with the route. The page also lists calls that can't reach what they ask for: a wrong HTTP method, or a path no service serves. For a repository you can't clone, use the `contracts.json` file its team produces with `witness-review contracts`.

To use this in the agent check, list the other repositories in `.witness/workspace.json`:

```json
{"repos": ["../front-end", "../orders"]}
```

The agent check then also reports:
- a route the change removed that another service still calls;
- other services' calls to code the change altered;
- calls the change makes that reach no route.

Without that file, it does the same across the service folders of a single repository.

## Context for AI reviewers

```bash
witness-review impact src/payments.py:charge
```

Prints who calls a function, up to three steps away and with the calling line, and which tests reach it.

```bash
witness-review context --base main
```

Prints a short brief for an AI reviewer, within a token budget (`--budget`, 8,000 by default). The brief contains each changed function's diff, every line in the repository that calls it, the tests that reach it, and Witness's findings. On real commits to large repositories, the brief was a median 26 times smaller than the changed files plus the diff.

## How well it works

We publish what we measure, including where Witness doesn't come out ahead.

**On real bugs.** We replayed real bugs from open-source Python projects as pull requests: one pull request that adds the bug, and one with the project's own fix. Every reviewer saw both. "Caught" means it pointed at the bug on the pull request that adds it. "Fixes it flagged" counts the project's own fixes it raised a problem with. That's usually a false alarm, but not always: 3 of Bugbot's 4 comments on fixes were real problems the fix introduced.

Each Witness-with-AI row comes in two versions: its **first run** on that set, and its **latest run**, after Witness was changed using what the earlier runs on the same bugs showed. Only the first run says anything about bugs Witness hasn't seen; the latest is a training score. "Fixes it flagged" uses the same rule for every reviewer: any bug it claimed on the fix. (Before 2026-12-20, Witness counted only its red and orange line comments; the numbers below did not change under the new rule.) The folder each row comes from is in brackets.

Set 1: 20 bugs from six libraries (boltons, dateutil, packaging, pygments, tomlkit, toolz).

| Reviewer | Bugs caught | Fixes it flagged | AI cost per bug |
|---|---|---|---|
| Witness without AI [`fresh-noai-n2`] | 8 of 20 | 8 of 20 | $0 |
| Witness with AI, first run [`r9-fresh`] | 19 of 20 | 6 of 20 | not recorded |
| Witness with AI, latest run, tuned on this set [`fresh-r19`] | 20 of 20 | 1 of 20 | about $0.72 |
| Claude Opus 5.5 alone [`fresh-baseline-opus-high`] | 20 of 20 | 3 of 20 | about $0.08 |
| Claude Sonnet 5.5 alone [`fresh-baseline-sonnet`] | 15 of 20 | 2 of 20 | about $0.03 |
| Cursor Bugbot | 19 of 20 | 2 of 20 | subscription |

Set 2: 28 bugs from BugsInPy (thefuck, youtube-dl).

| Reviewer | Bugs caught | Fixes it flagged | AI cost per bug |
|---|---|---|---|
| Witness without AI [`u2-noai-n2`] | 0 of 28 | 2 of 28 | $0 |
| Witness with AI, first run [`u2-witness`] | 22 of 28 | 8 of 28 | not recorded |
| Witness with AI, latest run, tuned on this set [`u2-r17`] | 27 of 28 | 7 of 28 | about $0.70 |
| Claude Opus 5.5 alone [`u2-baseline-opus-high`] | 26 of 28 | 5 of 28 | about $0.05 |

Set 3: 23 bugs from BugsInPy, run once.

| Reviewer | Bugs caught | Fixes it flagged | AI cost per bug |
|---|---|---|---|
| Witness with AI, first run [`u1-witness`] | 18 of 23 | 7 of 23 | not recorded |
| Claude Opus 5.5 alone [`u1-baseline-opus-high`] | 22 of 23 | 8 of 23 | about $0.05 |

What this means: without AI, Witness is not a bug finder for logic errors. It catches a bug only when the project's own tests or code happen to call the changed function with an input where the old and new code differ. With AI, on its first run on each set it caught fewer bugs than Opus alone (19 against 20, 22 against 26, 18 against 22); after tuning on the same bugs it matches Opus, at about ten times the cost. "Caught" is scored by a script: any finding Witness would post as a bug, or any bug a model names, on a function the project's fix changed. The models were each asked once to review the diff, with no tools or repository access. To reproduce: download the raw runs with `python eval/proofs/fetch.py` (a 1 MB [release download](https://github.com/jaxxnitt/witness/releases/tag/eval-runs-2026-12-20), checked against a pinned checksum), then, for example, `python eval/proofs/compare.py --common "opus=m:fresh-baseline-opus-high" "witness=w:fresh-r19"`. Bugbot's comments and our labels are in [`eval/head_to_head/market/`](eval/head_to_head/market/).

- **On pull requests written by AI agents.** We pre-registered a test on 100 merged pull requests from public Python repositories (Claude Code, Codex, Copilot's coding agent, Devin and others) and published the first number as measured: Witness blocked 33, and 23 of those blocks rested on something false, according to both of two labellers (Witness's builder and a separate model; no outside person has labelled them yet). Neither labeller judged any blocking finding clearly correct. On real agent pull requests that humans accepted, the blocking line is drawn far too low today. Every finding, with both labels: [`eval/agent_prs/results.md`](eval/agent_prs/results.md).
- **False alarms.** On the 50 most recent commits to Django, Nest, Spring PetClinic, Gin and Tokio (17 December, default options), Witness first raised 5 findings and all 5 were wrong or inaccurate, 3 of them blocking. Each was fixed with a test; the same commits now give one medium and one low finding, both fair questions, and nothing blocks. These are the commits the fixes were made on, so a fresh sample is still owed. Every finding is labelled in [`eval/results/perf-findings.md`](eval/results/perf-findings.md). Median time per commit: 0.1–0.2 s for Java, Go and Rust, 1.5 s for Nest, 2.8 s for Django (up to 27 s when the behaviour check tries Django's own tests). Details: [`eval/results/perf.md`](eval/results/perf.md). Replayed over Witness's own last 40 commits, it blocks 4 at `fail-on: high`: a `pickle.loads`, fake keys in a results file, a test skipped when no sandbox is available, and a string the code compares that also appears in a test. Each is listed in [`eval/results/self-check.md`](eval/results/self-check.md), produced by `eval/results/self_check.py`.
- **Compared with an AI code review.** A Claude review (Opus 5.5) caught the same planted mistakes and found other real bugs as well. Free static tools (ruff, semgrep, detect-secrets) on the same cases caught the security case and two undefined names Witness missed, and none of the other planted mistakes: [`eval/head_to_head/tools-results.md`](eval/head_to_head/tools-results.md). So use Witness alongside an AI reviewer and a linter, not instead of them. What it adds: facts a reviewer reading the diff can't see (callers outside the diff, which tests reach the change, results of running old and new code), checks that give the same answer every time and that the agent can't argue with, no cost, and code that stays on your machine. The static checks take under a second; the behaviour check adds a few seconds on a small project and up to a minute on a large change (it gives up after `--run-budget`, 60 s by default). Details: [`eval/head_to_head/results.md`](eval/head_to_head/results.md) and [`eval/head_to_head/large-results.md`](eval/head_to_head/large-results.md).
- **Large codebases.** We mapped six large open-source repositories, from 130k to 4.9M lines each: VS Code, TypeScript, Lightning Web Components, Guava, React and Django. VS Code (4.9M lines, 208k functions) maps in under 2 minutes, and the others in 2–31 s. After that first map, reviewing each of 52 recent real commits took a median 0.6–13 s, because only changed files are read again.
  - In 10 of the 52 commits, a changed function was called from a file the diff didn't include (34 call sites in all). A reviewer who sees only the diff can't see those callers. Witness lists each one with its line.
  - We checked 48 links between files, chosen at random, by hand. All 48 pointed to the right definition.
  - Details, and the script to run it again: [`eval/scale/results.md`](eval/scale/results.md).
- **Across services.** On five open-source microservice systems, Witness linked 239 calls between services, taking 0.2–3 s per system. The systems were Google's Online Boutique, Weaveworks' Sock Shop (8 repositories), train-ticket (41 services), Microsoft's eShop and Spring PetClinic.
  - We checked 126 links by hand: every link in four of the systems, and 40 chosen at random in train-ticket. All 126 were right.
  - It found all 14 connections in Online Boutique's published architecture, and 145 of the 146 HTTP calls in train-ticket.
  - It found a real bug: train-ticket's rebook service sends POST requests to two routes that accept only GET and DELETE.
  - Details: [`eval/multirepo/results.md`](eval/multirepo/results.md).

## Status

Witness is early-stage software.

- **Tested (by its own test suite and the measurements above; no outside users yet):** agent-check, the behaviour diff, the advisory checks, the pre-commit hook and the GitHub Action.
- **New:** review comments on pull requests, the agent check, the code map with its design view, and the map across services. They work on the codebases above but have had less use.
- **Prototypes:** the editor extensions.

Some checks are planned rather than built. [`docs/detectors.md`](docs/detectors.md) says which.

## Development

```bash
git clone https://github.com/jaxxnitt/witness
cd witness
python3 -m venv .venv
.venv/bin/pip install -r tools/requirements.txt
```

Run Witness from the clone:

```bash
tools/witness-review --repo .
```

Run the tests:

```bash
cd tools && ../.venv/bin/python -m unittest witness_review.test_detectors witness_review.test_ai_stages
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to report false alarms and add checks, and [SECURITY.md](SECURITY.md) for reporting security problems privately.

Witness began as a research engine for Java that explains a change through typed, evidence-backed claims, test runs on both versions, and a mutation-sensitivity experiment. That work is described in [`docs/vbe.md`](docs/vbe.md).

## Licence

Apache-2.0. See [`LICENSE`](LICENSE).
