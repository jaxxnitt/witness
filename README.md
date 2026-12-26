<p align="center"><img src="assets/witness.svg" width="112" height="112" alt="Witness logo"></p>

# Witness

### Don't guess. Run it.

Witness is an AI pull request reviewer that runs your old and new code and shows you what changed.

<p align="center"><img src="assets/demo.gif" width="800" alt="An agent's pull request changes an access check. Witness runs the old and the new code on the same input: the old code returns False, the pull request returns True. Its comment shows the bug, the two results and a checked fix."></p>
<p align="center"><sub>A real Witness comment on a small test project, shortened.</sub></p>

- **Proof, not opinions.** ✅ means Witness ran your code and saw it happen. Anything else is marked as the AI's reading.
- **What the diff doesn't show.** Callers the change left behind, deleted functions still called, and tests edited to make a bug pass.
- **Quiet.** The most serious bugs first, and it aims to say nothing about a clean change.
- **Yours.** Free and open source. It runs in your own CI or on your machine, with your own Claude login or API key.

Try it in a minute. The demo needs no API key and runs offline:

```bash
pipx install git+https://github.com/jaxxnitt/witness@v0.8.4
pipx inject witness-review pytest
witness-review demo
```

Then add it to your pull requests: copy [`examples/github/witness.yml`](examples/github/witness.yml) into `.github/workflows/`.

| | Python | TypeScript, JavaScript | 15 more languages |
|---|---|---|---|
| Runs the old and new code on the same input | ✅ | | |
| Shows an AI finding with a test it wrote and ran | ✅ pytest | ✅ vitest, jest | |
| Runs the base branch's tests on the new code | ✅ pytest | ✅ vitest, jest | |
| Offers a fix it has run | ✅ | | |
| AI review, checks on the code | ✅ | ✅ | ✅ |
| Finds callers left behind | ✅ | ✅ | ✅ all but Dart, Elixir and Scala |

It can also [check a coding agent's work before it finishes](#checking-inside-the-agents-loop) and [draw a map of your codebase](#exploring-a-codebase). The AI review sends the diff and the changed code to Anthropic, without the secrets Witness recognises and without credential files such as `.env` or `*.pem` ([what it can miss](SECURITY.md)); with `--no-ai` nothing leaves your machine.

## Contents

- [Install](#install)
- [Quick start](#quick-start)
- [Checking changes](#checking-changes)
- [Checking inside the agent's loop](#checking-inside-the-agents-loop)
- [Exploring a codebase](#exploring-a-codebase)
- [Across services and repositories](#across-services-and-repositories)
- [Context for AI reviewers](#context-for-ai-reviewers)
- [How well the code map works](#how-well-the-code-map-works)
- [Status](#status)
- [Development](#development)

## Install

Witness needs Python 3.9 or later and git.

```bash
pipx install git+https://github.com/jaxxnitt/witness@v0.8.4
pipx inject witness-review pytest
```

This installs the `witness-review` command, with pytest to run your tests. To run Witness from a clone instead, see [Development](#development).

## Quick start

See it on a small project first. The demo builds a shop project in a temporary folder, makes the kind of change a hurried agent might, and runs Witness on it in a few seconds, with no AI and no network:

```bash
witness-review demo
```

The behaviour diff runs your code's tests, so it needs pytest in the Python it uses (the `pipx inject` line above). In your own projects Witness uses your project's virtualenv when it finds one (see `--python`).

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

**What has evidence behind it:** callers a change left behind, functions deleted but still called, and (Python) behaviour changes seen by running the old and new code. The static checks in the table below are advisory: they never block by default, and only a removed access check, a committed secret and a few other verifiable facts go on a line without a run behind them.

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

Every run that tries the behaviour check ends with one line saying what it compared, for example `Behaviour check: compared 2 of 3 changed Python functions; save: no inputs (no call with literal arguments in the code). Python: .venv/bin/python (the repository's .venv folder)`. When a changed function can't be compared because the change imports a package that doesn't exist, that is reported as a finding. A file that doesn't parse is left to your tests and linter.

What the checks don't do: decide whether new logic is correct. Outside the behaviour check, a wrong calculation that touches no test, guard or error handler passes silently. The behaviour check covers Python only, and only functions that the project's own code or tests call with real values; it reports that a result changed, and a person decides whether the change was meant. It runs your repository's code, as your tests do, with network access and file writes outside the temporary folder blocked by the operating system on macOS, and on Linux when `bwrap` is installed (see [SECURITY.md](SECURITY.md)).

Each finding points to a line and is written as a question a reviewer can answer. For example: "Test `TestBasicAuthSearchCredential` now checks less: 12 → 11 assertions. Was a check removed to make it pass?"

Witness doesn't take the agent's word for anything. The checks on the change work the same with any agent (Claude Code, Cursor, Copilot, Codex) or with a person, because every change ends up as a git commit. The honesty checks compare what the agent *said* with what its session log *shows*, and today read only Claude Code's logs (`~/.claude/projects`), on your machine; `--session none` turns them off.

### From the command line

```bash
witness-review --repo .
```

Compares your working copy with `HEAD`, or with the point where your branch started if nothing is uncommitted. The results are written to `.witness/review.json`.

| Option | Effect |
|---|---|
| `--base REF` | Compare with this branch or commit, for example `main` |
| `--staged` | Check only what is staged for the next commit |
| `--fail-on LEVEL` | Exit with status 2 on a finding of this severity or worse: `critical`, `high`, `medium`, `low` or `none` |
| `--registry` | Check that new dependencies exist in their package registry (uses the network) |
| `--session PATH` | The agent session log to check claims against. `auto` (the default) uses this project's latest Claude Code session if it changed in the last 12 hours, and says so when it does; `none` skips this |
| `--no-run` | Skip the behaviour check (static checks only) |
| `--python PATH` | The project's Python for the behaviour check. Default: `WITNESS_PYTHON`, then `$VIRTUAL_ENV`, then a `.venv` or `venv` folder in the repository that git doesn't track, else Witness's own (which, installed with pipx, won't have your project's packages) |
| `--require-run` | Fail when the change edits Python functions but the behaviour check compared none of them, whatever the reason (no sandbox, no tests that reach them, a Python that can't run the tests) |
| `--run-budget SECONDS` | Stop the behaviour check after this many seconds. Set `WITNESS_RUN_BUDGET` (default: `60`) higher if your tests need more time, or pass `--run-budget` to override it for one run. |

`WITNESS_SANDBOX` (default `on`) controls how the behaviour check runs your code: with it on, the code runs in a child process with network access and file writes outside the temporary folder blocked by the operating system (see [SECURITY.md](SECURITY.md)). Set `WITNESS_SANDBOX=off` (also `0` or `no`) only when that sandbox is unavailable or you are debugging it: the code then runs under a weaker in-process guard that replaces `open`, `os` and `socket`, which determined code can get around, so turn it off only for code you trust. The report says which of the two ran.

`pr-comments`, `agent-check` and `workspace` keep parsed code in `~/.cache/witness/scans` (or `$XDG_CACHE_HOME/witness/scans`), so the next run re-reads only the files that changed. Set `WITNESS_CACHE_DIR` to use another folder, for example when your home folder is read-only; Witness adds a `scans` folder inside it. Choose a private folder outside the repository being reviewed: a cache that others can write to could run their code.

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

Copy [`examples/github/witness.yml`](examples/github/witness.yml) into `.github/workflows/`. The check is advisory by default (`fail-on: none`): it reports and comments but doesn't fail; set `fail-on: high` and make it required only after you've seen its findings on your own pull requests. [What counts](#what-fail-on-counts) is listed below. For the behaviour check, install your project's dependencies (and pytest) in an earlier step; Witness runs in its own environment and uses the job's `python3`, or the `python` input, for your code. It runs the pull request's code only under an OS sandbox: On GitHub's Ubuntu runners the Action installs bubblewrap and allows the user namespaces it needs for that job, so the check runs isolated; where no sandbox works, it is skipped with a note (`run: force` runs it anyway, without isolation; see [SECURITY.md](SECURITY.md)). Findings appear as annotations on the changed lines and as a table in the job summary.

Witness also posts a review on the pull request. To have it review with AI, pass an Anthropic API key as a secret (without one, it posts only its exact checks and says so in the review):

```yaml
      - uses: jaxxnitt/witness@v0.8.4
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

What goes on the changed lines: one comment per function, on the line of the bug (a bug shown by running code, a failing old test, the AI reviewer's notes, a fix), most important first. Another bug in that function rated high can get its own comment when it is on another line. Bugs shown by running code and removed access checks always get a comment. Other findings rated high can get one too, up to three for one exact check and six the AI only read, so that one wrong check can't flood a pull request. The rest share what is left of six comments. The review lists every other finding too, with its severity, and the high ones are never folded away.

- **Bugs shown by running code:** an AI finding Witness confirmed, with the input and the old and new results, or with a test that passes on the base branch and fails on the change.
- **Old tests fail on the new code (pytest, and vitest or jest when installed in the job):** Witness runs the base branch's own tests against the pull request's code, twice, in the sandbox, with the base branch's own test setup. The tests the pull request edited come first, then those closest to the change by what they import, and more as far as about 40 seconds allow. The review names test files that could not run and those left out. A test that passed before and fails now is posted on the changed function it calls, with the failure. A test that fails with the base branch's setup and passes only with the pull request's `conftest.py` or test config gets its own comment.
- **Callers left behind:** parameters changed and calls elsewhere weren't updated, or a function was removed and is still called. The comment lists the exact lines.
- **Other AI findings:** what the AI review found that wasn't shown by running code (or can't be run, such as a workflow file), with a short note saying why. Two findings that seem to say the same thing in other words are listed as one, with the words of both, and a finding is dropped only when running the code showed the new result is the right one.
- **Behaviour changed when the pull request says it shouldn't** (a refactor, a rename, "no functional change"), and the advisory static checks (removed checks, deleted or weakened tests, swallowed errors, secrets).

Everything else is context in the review summary: behaviour changes the pull request means to make, the callers outside the pull request, and changed code no test reaches. A comment already on the pull request is not posted again on the next push (the review summary is brought up to date in place). On the next push, a bug that a comment showed with one plain call has that call run once more (the comment carries the function's name, the call and a hash of the old result, hidden; never code). The comment then says "Fixed in abc1234" when the old result is back, or only "This example is fixed" when the review still names that function, or "Still different" with the new result. Bugs shown by a script or by a test Witness wrote are not run again. With nothing to run, it says "Not found any more" when that code changed and the next complete AI review names neither the bug nor its function. Also, a review with nothing for a line says so in one comment (also when code could not be run), and a reviewer can let a flagged pull request through with the `witness-accepted` label.

The AI review needs the project's test dependencies installed before the Witness step, so it can run the code. Files your build generates and git ignores (such as `_version.py`) are not in the copies Witness runs: when your code imports one, the review says that the code could not run, and committing the file solves it. On a pull request from a fork, GitHub gives the workflow no secrets and a read-only token, so there is no AI review and Witness cannot post comments; its exact checks still run, and the result is in the workflow run. `ai: "false"` turns the AI off.

#### What `fail-on` counts

With `fail-on: high`, the check fails on:

- an exact check's finding rated high or worse (a removed access check, a committed secret, a test deleted or turned off). A check turned into a line comment counts as removed. This reads whole lines: a guard dropped from the middle of a route's arguments (`app.get("/x", requireAdmin, show)`) is left to the AI review;
- a source file that the change puts out of Witness's sight: over 1 MB, not text, with a line over 20,000 characters (unless its name says it is generated, like `.min.js` or `_pb2.py`), or in a new folder that Witness skips (`vendor`, `build`, `dist`, `out`, `target`, `coverage`). Files that were already like that, and changes in such a folder the base branch has, are named in the review and pass;
- a bug from the AI review that is rated high or worse and that Witness showed by running the code, where the old code gives another result. The worst rating counts: when the AI rates the bug lower after running it, the comment gives both.

So a pass doesn't mean that no high bug was found, and an exact check can stop correct code: it asks, and a person decides. It never fails on a finding the AI only read (as a bug in code the pull request forgot to change often is), on a bug in a new function (there is no old result, so what the code should do is the AI's reading; a new branch in a function that was already there does have one), on a finding without a severity, on an old test that fails (your own test run reports that), or on an error of Witness's own. The review says when a high finding wasn't counted. It judges each push afresh, so a bug shown on the last push counts only if this review shows it again. Without AI, without a sandbox, or on a fork's pull request, only the exact checks count. When the AI review did not finish (no answer from the model, the budget reached, a file too large), `fail-on` judges what was found until then and otherwise passes; the review's first lines say what is missing. A reviewer clears it with the `witness-accepted` label, which also covers later pushes until it is removed.

How each finding is marked:

- **✅ Shown by running the code** means Witness ran your code, and the comment shows what came out: an input with the old and the new result, or a test that passes on the old code and fails on the new. What the result means is the AI's explanation, marked as such where the comment leads with an input, and it can mention more than the one input shown. When the old code has nothing to compare with (a new function, a new parameter), the comment says so, and that what the code should do is the AI's reading. Findings without the mark are the AI reviewer's reading of the code, as with other AI reviewers. Tests run for Python (pytest) and for TypeScript and JavaScript projects whose own vitest or jest is installed in the `node_modules` at the top of the repository (Witness never installs packages).
- **Severity** (high, medium or low) is the worst rating the reviewing model gave the bug. A failing old test nobody rated is listed right after the high ones, as "Not rated". A second, lesser bug the AI only read in the same function is on that function's comment with its own severity; one in nearly the same words is named under it when it is high, else in the folded part.
- **Fix, checked by running it** appears on Python bugs shown by comparing the old and new results, when Witness could apply a small fix to a copy of the change and re-run the input that showed the bug: the old result comes back and the other inputs it ran behave as before. When one of them still gives another result than the old code, it is "A possible fix", names that input and has no button. Only those inputs are checked, and only what the code returns or raises, not the files or data it changes, so read a fix before committing it. Where GitHub allows, it is a suggestion you can commit with one click.

A review costs model usage on your own key or login, from about $0.05 up to the $2 limit below, mostly under $1 on a small pull request, and takes a few minutes. A push is reviewed again, for close to the same price: only questions about code that didn't change are answered from the last review. The cost is printed in the review summary. A review stops asking the model once it has spent `WITNESS_MAX_COST` dollars (default 2; 0 for no limit) and says so. A large change can reach that limit before the review is complete: the review then says it is partial, and what it did not cover.

| Setting (environment variable) | What it does |
|---|---|
| `WITNESS_MAX_COST` | Dollars after which a review asks the model nothing more. Default 2; the last question can end a little above it |
| `WITNESS_EXPLORE_BUDGET` | Most of that spent on trying new inputs on changed functions. Default 0.35; the review says when it stopped early |
| `WITNESS_PYTHON` | The Python that runs the project's code and tests: a path, or a command such as `python3.12` |
| `WITNESS_TEST_CMD` | The command that runs one test file, with `{file}` where its path goes, for example `python3 -m pytest {file} -q`. It is plain text, not JSON. Without it, Witness works the command out from the project |
| `WITNESS_LEAD_MODEL`, `WITNESS_JUDGE_MODEL` | The Claude models that review the diff and judge findings. Default `claude-opus-5-6` (`claude-opus-5-5` for an organisation on zero data retention, which Opus 5.6 does not accept) |
| `WITNESS_LEAD_EFFORT` | Reasoning effort for the independent reviewer of the diff. Default `high`; other accepted values are `low`, `medium`, `xhigh` and `max`. Higher effort may find more subtle leads but takes longer and costs more. |
| `WITNESS_EXPLORE_MODEL`, `WITNESS_REVIEW_MODEL`, `WITNESS_REVIEW_STRONG_MODEL` | The smaller Claude models that suggest inputs and write tests. Default `claude-sonnet-5-6`, `claude-haiku-5-5` and `claude-sonnet-5-6` |
| `WITNESS_LEAD_PASSES` | Independent review passes over the diff. Default 2 |
| `WITNESS_REQUIRE_OS_SANDBOX` | Stop with an error when no operating system sandbox works, instead of carrying on without running the project's code. Off by default; turn it on in CI if you'd rather have the check fail than not notice that nothing was run. |
| `WITNESS_ALLOW_UNSANDBOXED` | Run the project's code even where no OS sandbox is available (off by default). Only for code you trust: it can then read the job's keys and files. A container image (below) is the safe way |
| `WITNESS_CONTAINER_IMAGE` | Run the project's code inside this Docker or Podman image instead (no network, its own processes). The image must have the project's dependencies, for example your dev or CI image |
| `WITNESS_CONTAINER_PYTHON` | The Python inside that image (default `python3`), for example its virtualenv's `/opt/venv/bin/python` |
| `WITNESS_ALLOW_MACOS_RUN` | Run the project's code on a macOS CI runner. Off by default: use Linux runners for pull requests from people you don't trust |
| `WITNESS_EXPLAIN=queue` | Split run: code runs on one machine, the model is asked from another (below) |

Witness can measure which kinds of its comments your team acts on (experimental, off by default). It reads its own comments on the last 30 closed pull requests. A comment counts as acted on if a person reacted 👍, or if, after the comment, the pull request changed the lines near it or a file it points to (a caller left behind is fixed at the call). It counts as dismissed if a person reacted 👎 or the pull request merged without either change. Reactions from bots don't count. `witness-review learned --slug OWNER/REPO` (with `GITHUB_TOKEN` set) prints the rates. In the Action, `WITNESS_LEARN=report` adds them to the review summary, and `WITNESS_LEARN=on` also moves a kind of comment your team almost never acts on (none of 14, or at most 1 of 25) into the summary, except on one pull request in four, so it stays measured. Bugs shown by running code, failing old tests, removed functions still called and AI findings are never moved.

To preview the review locally (it uses your Claude Code login if there's no key; `--no-ai` for the exact checks only, which run no code unless you add `--run`):

```bash
witness-review pr-comments --base main
```

On a Mac, a branch with someone else's commits is reviewed without running its code, unless you use a container or allow it ([why, and how](SECURITY.md#running-code-on-macos)).

To keep untrusted code and model access on different machines, set `WITNESS_EXPLAIN=queue` and `WITNESS_EXPLAIN_CACHE=<shared folder>` where the code runs, for example in a container with no network. Witness then writes each question for the model to that folder instead of asking it. On a machine with model access, `witness-review answer-queue <shared folder>` sends each question to the model as plain text, with no tools, and saves the answer. Run Witness again and it reads the saved answers. Repeat until it writes no new questions; that usually takes a few rounds.

**On your company's own GitHub server** (GitHub Enterprise Server): the same workflow works, with a few differences. Witness posts to the server the job runs on, and sends the job's token nowhere else.

- The server must be able to use the action: turn on GitHub Connect, or mirror this repository on your server and change the `uses:` line.
- Your runners need Python and [bubblewrap](https://github.com/containers/bubblewrap), with unprivileged user namespaces allowed, or a `WITNESS_CONTAINER_IMAGE`. Without either, the review is posted but no code is run, and it says so.
- If your server uses a private certificate, set `SSL_CERT_FILE` to your company's certificate file.
- `review.json` is not uploaded, because GitHub's upload step doesn't support these servers. Its path is in the action's `review` output.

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
- Answers are saved in your cache folder (`~/.cache/witness/explain`, never in the repository) and reused until the code changes.
- Set `WITNESS_EXPLAIN=off` to turn this off.
- Set `WITNESS_EXPLAIN_MODEL` to use a different Claude model for these explanations, for example a cheaper one. The default is `claude-opus-5-6` with the Anthropic API, or Claude Code's own default model with a Claude Code login.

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

## How well the code map works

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

- **Tested (by its own test suite and the measurements above):** agent-check, the behaviour diff, the advisory checks, the pre-commit hook and the GitHub Action.
- **New:** review comments on pull requests, the agent check, the code map with its design view, and the map across services. They work on the codebases above but have had less use.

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

## Licence

Apache-2.0. See [`LICENSE`](LICENSE).
