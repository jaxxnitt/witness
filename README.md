<p align="center"><img src="assets/witness.svg" width="112" height="112" alt="Witness Code logo"></p>

# Witness Code

### Great code reviews. Without the enterprise price tag.

Witness runs in your own CI with your own AI account. It runs your old and new code and shows you what changed.

<p align="center"><img src="assets/demo.gif" width="800" alt="An agent's pull request changes an access check. Witness runs the old and the new code on the same input: the old code returns False, the pull request returns True. Its comment shows the bug, the two results and a checked fix."></p>
<p align="center"><sub>A real Witness comment on a small test project, shortened.</sub></p>

- **Don't guess. Run it.** For the bugs it finds, Witness writes a test where the code can run. "Ran it: `649` → `499`" under a finding is what the old and the new code gave. Whether the difference is wanted is for you to decide. A finding without that line is the AI's reading of the code.
- **What the diff doesn't show.** The reviewer looks things up in the rest of your repository: callers the change left behind, deleted functions still called, and tests edited to make a bug pass.
- **It tries things.** While it reads, the reviewer can run a small test on the old and the new code: does the new option take effect when it is reached the way your users reach it? What does the changed pattern no longer match?
- **Sorted.** The most serious bugs first. What is small, or was there before, is folded away.
- **No rate limits of ours.** Ten pull requests in an hour, public or private: Witness reviews them all. The only limits are your own AI account's and GitHub's. (Pull requests from forks get [the exact checks only](#on-every-pull-request).)
- **Free and open source.** You pay only for the AI model. It also runs on your own machine.

Review what you are working on, in your repository, with your Claude Code login or an `ANTHROPIC_API_KEY`. With [uv](https://docs.astral.sh/uv/), nothing has to be installed:

```bash
uvx --with pytest --from git+https://github.com/jaxxnitt/witness@v0.9.0 witness-review
```

It reviews your uncommitted change, or your branch when everything is committed, prints what it finds and posts nothing. Or see a demo first, offline and without a key: the same line with `demo` at its end.

Then [add it to your pull requests](#on-every-pull-request) with a short workflow file.

| | Python | TypeScript, JavaScript | 15 more languages |
|---|---|---|---|
| Shows an AI finding with a test it wrote and ran on the old and the new code | ✅ pytest | ✅ vitest, jest, node:test | ✅ Go (`go test`), Ruby (minitest, rspec), Rust (`cargo test`), PHP (PHPUnit, Pest), Java (Maven) and C# (`dotnet test`: xUnit, NUnit) |
| Runs the base branch's tests on the new code | ✅ pytest | ✅ vitest, jest | |
| Offers a fix it has run | ✅ pytest | ✅ vitest, jest | |
| Also compares changed functions on inputs from your own tests, where they can be recorded | ✅ | | |
| AI review, checks on the code | ✅ | ✅ | ✅ |
| Finds callers left behind | ✅ | ✅ | ✅ all but Dart, Elixir, Scala and Shell |

It can also [check a coding agent's work before it finishes](#checking-inside-the-agents-loop). The AI review sends the diff, the changed code and the parts of other tracked files it asks for to Anthropic, or to the service whose key you use instead, without the secrets Witness recognises and without credential files such as `.env` or `*.pem` ([what it can miss](SECURITY.md)); with `--no-ai` nothing leaves your machine.

## How it compares

| | Witness | [Claude Code Review](https://code.claude.com/docs/en/code-review) | [CodeRabbit](https://docs.coderabbit.ai/management/plans) | [Greptile](https://www.greptile.com/docs) | [PR-Agent](https://github.com/The-PR-Agent/pr-agent) | [Copilot code review](https://docs.github.com/en/copilot/concepts/agents/code-review) |
|---|---|---|---|---|---|---|
| Price | Free, you pay only for the AI model | Usage-based, on Team and Enterprise plans | Free on public repositories, with limits, and for one developer up to $50 a month; [$1 to $10 a review](https://www.coderabbit.ai/pricing) otherwise | Paid by [credits](https://www.greptile.com/pricing); free for qualified open source | Free, you pay only for the AI model | Part of paid Copilot plans |
| Open source | ✅ Apache-2.0 | – | – | – | ✅ MIT | – |
| Runs the pull request's code | ✅ | No, it reads the code | ✅ [Verify](https://docs.coderabbit.ai/verify) runs your app, for credits | ✅ [TREX](https://www.greptile.com/docs/trex/overview) uses your app, for extra credits | – | ✅ [can run](https://github.blog/changelog/2026-09-11-auto-resolution-and-analysis-updates-in-copilot-code-review/) builds and tests |
| Shows the old and the new result | ✅ Python, TypeScript, JavaScript, Go, Ruby, Rust, PHP, Java, C# | – | – | – | – | – |
| Fixes | One click, run before it is offered | Described in the comment; [PR Steward](https://code.claude.com/docs/en/pr-steward) (beta) can push them | One click | Prompts for your coding agent | One click | One click |
| Works with | GitHub | GitHub | GitHub, GitLab, Bitbucket, Azure DevOps | GitHub, GitLab, Bitbucket, Gitea, Perforce | GitHub, GitLab, Bitbucket, Azure DevOps, Gitea | GitHub, Azure DevOps |

<sub>From each tool's public documentation, January 2027. "–" means we did not find it there. Something wrong or out of date? Please open an issue.</sub>

## Contents

- [How it compares](#how-it-compares)
- [Install](#install)
- [Quick start](#quick-start)
- [Checking changes](#checking-changes)
- [Checking inside the agent's loop](#checking-inside-the-agents-loop)
- [Status](#status)
- [Development](#development)

## Install

Witness needs Python 3.9 or later and git.

```bash
pipx install git+https://github.com/jaxxnitt/witness@v0.9.0
pipx inject witness-review pytest
```

This installs the `witness-review` command, with pytest to run your tests. To run Witness from a clone instead, see [Development](#development).

## Quick start

In your repository:

```bash
witness-review
```

That is the full review, with AI, of your uncommitted change, new files too; when everything is committed, of your branch since it left the main one. It says what it sends and where before it sends anything, prints the bugs with the most serious first, and posts nothing. `witness-review --base main` compares with another commit.
`witness-review --no-ai` sends nothing and gives only the exact checks, which take seconds and miss most bugs. With any other option, in a commit hook and in a CI job, the command also runs only those checks: no model is asked unless you typed the command alone.

Someone else's pull request can be reviewed by its address, without cloning anything and with your own key or login:

```bash
witness-review https://github.com/OWNER/PROJECT/pull/123
```

The result is printed for you; nothing is posted to them. Nothing of their code is run, so there are no results of the old and the new code beside the findings. Like every review on your own machine, it ends with exit code 4 when the AI review did not finish, so a script doesn't take that for a clean result.

To see it on a small project first: the demo builds a shop project in a temporary folder, makes the kind of change a hurried agent might, and runs Witness on it in a few seconds, with no AI and no network:

```bash
witness-review demo
```

The behaviour diff runs your code's tests, so it needs pytest in the Python it uses (the `pipx inject` line above). In your own projects Witness uses your project's virtualenv when it finds one (see `--python`).

In your repository, give your agent the in-loop check (Claude Code; other agents can run `witness-review agent-check` themselves):

```bash
witness-review agent-check --install
```

Without installing, put `uvx --with pytest --from git+https://github.com/jaxxnitt/witness@v0.9.0` before each command. It uses your project's virtualenv too. The hooks need an installed Witness.

## Checking changes

### What it checks

**What has evidence behind it:** callers a change left behind, functions deleted but still called, bugs shown by a test that Witness ran on the old and the new code. The static checks in the table below are advisory: they never block by default, and only a removed access check, a committed secret and a few other verifiable facts go on a line without a run behind them.

A test that only reads the source proves nothing. Witness can usually tell whether a test ran the changed code in Python, and in Go and Ruby's minitest when the change is inside functions only; elsewhere it recognises the usual ways to read a source file. Where it can't tell, such a test can still get a "Ran it" line.

| Area | Examples |
|---|---|
| Honesty (Claude Code, local only) | Claims tests pass with no passing run after the last edit; claims to have run a command it didn't; reports success after a failing run. Read from the Claude Code session log on your machine; not available in CI or for other agents yet |
| Test tampering | Tests deleted, skipped or weakened; expected values edited to match the new output; test inputs hard-coded into production code; test config relaxed (including `collect_ignore` in conftest.py); new tests that assert nothing. A test that moved to another file, or was merged into a parametrized test that still checks every value it checked, is a note, not a block; a merge that drops a value names the value |
| Behaviour changes (Python) | Runs the old and new version of each changed function on inputs taken from your own code and tests, without AI, and shows where the results differ: an off-by-one appears as "old returns `[0 … 9]`, new returns `[10 … 19]`" |
| Regressions | Removed or weakened guards and validation (`if not admin` → `if not admin and total > 100`); signatures changed with callers left behind |
| Dependencies (command line and the Action's own check, not in pull request comments yet) | New packages; with `--registry`, ones that don't exist in their registry |
| Security | Secrets (API keys, private keys, passwords in code or in connection URLs), injection, TLS verification turned off, removed auth checks |
| Error handling | Handlers that catch every error (`except Exception`, `catch (Throwable)`) without rethrowing, handlers that do nothing or were emptied, `suppress(Exception)`, and promise `.catch(() => {})` |
| Leftovers | Placeholders, stubs, debug output |
| Risky actions | `rm -rf`, `git reset --hard`, force pushes, reading `.env` files, skipping git hooks |

29 checks are built, for 19 languages. [`docs/detectors.md`](docs/detectors.md) lists each one, how it works, and which further checks are planned.

Every run that tries the behaviour check ends with one line saying what it compared, for example `Behaviour check: compared 2 of 3 changed Python functions on the inputs the code and its tests use; save: no inputs (no call with literal arguments in the code). Python: .venv/bin/python (the repository's .venv folder)`. "Compared" is said of the inputs Witness tried, those your code and its tests use and a few next to them: the same result on those says nothing about others. A file the change stops from being read as Python (a syntax error, a merge conflict left in it) is a finding, and so is a changed function that can no longer be imported, for example because of a package that doesn't exist. A syntax error is found without running anything; syntax newer than the Python that runs Witness is not called one.

Code is compared with a clean checkout of the base branch, which holds what git tracks. Witness adds the version file that `pyproject.toml`, `setup.py` or `setup.cfg` names (setuptools-scm, hatch-vcs) when your checkout has it and it holds only plain values. Code that imports another generated file that git ignores (protobuf output, for example) can be compared once that file is committed on the base branch too; the review names the file.

What the checks don't do: decide whether new logic is correct. Outside the behaviour check, a wrong calculation that touches no test, guard or error handler passes silently. The behaviour check covers Python only, and only functions that the project's own code or tests call with real values; it reports that a result changed, and a person decides whether the change was meant. It runs your repository's code, as your tests do, with network access and file writes outside the temporary folder blocked by the operating system on macOS, and on Linux when `bwrap` is installed (see [SECURITY.md](SECURITY.md)).

Each finding points to a line and is written as a question a reviewer can answer. For example: "Test `TestBasicAuthSearchCredential` now checks less: 12 → 11 assertions. Was a check removed to make it pass?"

Witness doesn't take the agent's word for anything. The checks on the change work the same with any agent (Claude Code, Cursor, Copilot, Codex) or with a person, because every change ends up as a git commit. The honesty checks compare what the agent *said* with what its session log *shows*, and today read only Claude Code's logs (`~/.claude/projects`), on your machine; `--session none` turns them off.

### From the command line

```bash
witness-review --no-ai
```

The exact checks, without a model. Compares your working copy with `HEAD`, or with the point where your branch started if nothing is uncommitted. The results are written to `.witness/review.json`.

| Option | Effect |
|---|---|
| `--base REF` | Compare with this branch or commit, for example `main` |
| `--staged` | Check only what is staged for the next commit |
| `--fail-on LEVEL` | Exit with status 2 on a fact of this severity or worse: `critical`, `high`, `medium`, `low` or `none` ([what counts](#what-fail-on-counts)) |
| `--block-questions` | With `--fail-on`: also on what an exact check only asks about (a deleted test, a removed check, a weakened setting) |
| `--registry` | Check that new dependencies exist in their package registry (uses the network) |
| `--session PATH` | The agent session log to check claims against. `auto` (the default) uses this project's latest Claude Code session if it changed in the last 12 hours, and says so when it does; `none` skips this |
| `--no-run` | Skip the behaviour check (static checks only) |
| `--python PATH` | The project's Python for the behaviour check. Default: `WITNESS_PYTHON`, then `$VIRTUAL_ENV`, then a `.venv` or `venv` folder in the repository that git doesn't track, else Witness's own (which, installed with pipx, won't have your project's packages) |
| `--require-run` | Fail when the change edits Python functions but the behaviour check compared none of them, whatever the reason (no sandbox, no tests that reach them, a Python that can't run the tests), or when the change stops a changed function's file from importing. In the Action: `require-run: "true"` |
| `--run-budget SECONDS` | Stop the behaviour check after this many seconds. Default 60 |

The code runs in a child process with network access and file writes outside the temporary folder blocked by the operating system (see [SECURITY.md](SECURITY.md)). Where no such sandbox works, nothing is run, unless you ask for it with `--allow-unsandboxed`: only for code you trust.

`pr-comments` and `agent-check` keep parsed code in `~/.cache/witness/scans` (or `$XDG_CACHE_HOME/witness/scans`), so the next run re-reads only the files that changed. `WITNESS_CACHE_DIR` moves it.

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

Once the comment is on your base branch, the finding stays in the review and on the pull request, marked as allowed with your reason, and no longer blocks. A comment without a reason is ignored. A comment added by the change under review only asks: the finding still blocks, with the request shown, so an agent can't excuse its own change. A person approves it with the `witness-accepted` label, given for the pull request as it stands: after the next push Witness takes it off (or, locally, by committing with `--no-verify`). An edited expected value in a test (D-T4) is a question on its own and only blocks when the same test was also weakened or skipped, so an intended change of behaviour with its test updated doesn't need a comment.

### On every pull request

Save this as `.github/workflows/witness.yml`:

```yaml
name: Witness
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, labeled, unlabeled]
permissions:
  contents: read
  pull-requests: write
jobs:
  witness:
    uses: jaxxnitt/witness/.github/workflows/review.yml@v0.9.0
    secrets:
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}  # for the AI review; without it, exact checks only
```

Witness works best with Claude, the only one its reviews are measured with. A key from OpenAI, Google Gemini, xAI or OpenRouter works too, but how well it reviews there is not measured: pass `OPENAI_API_KEY`, `GEMINI_API_KEY`, `XAI_API_KEY` or `OPENROUTER_API_KEY` in the same way. [Any other service](docs/settings.md) needs an address as well, with the example file below.

Anyone who can push a branch to your repository can read this key: they can change the file in a pull request, and what the workflow installs runs in the job that holds it. Use a key with a low spending limit, made for this job, and give the workflow no other secrets. Forks get no key.

It calls [Witness's own workflow](.github/workflows/review.yml), once per pull request (a second call would cancel the first). That skips drafts, runs on `ubuntu-latest` and installs what it finds in the top folder:

- **Python**, in the version `.python-version` or `requires-python` asks for: from `uv.lock`, or else `requirements.txt` with its `dev` and `test` variants, the package with its `dev` and `test` extras, and the `dev` dependency group. Poetry's own groups are not installed: use `setup`.
- **JavaScript**, from an npm, pnpm or yarn lock file, without install scripts. A lock file of Yarn 2 or newer needs `packageManager` in `package.json`, and a project with a `.pnpmfile.cjs` needs `setup`.
- **Any other language:** nothing by itself. Use `setup`, for example `cargo fetch`, `composer install`, `bundle install`, `go mod download`, `dotnet restore`, or for Maven one run of the project's tests (`mvn -q test`), since it fetches some plugins only then. Witness's own runs have no network. Tests in Rust, PHP, rspec, Java and C# need bubblewrap on Linux; they do not run on macOS or in a container of your own (`WITNESS_CONTAINER_IMAGE`).

If one of these fails, the review still runs and says so. There are two settings, under `with:`

- `setup`: your own install commands instead, for example `setup: python3 -m venv .venv && .venv/bin/pip install -r api/requirements.txt pytest`. Never put text from a pull request, such as its title, in them. If they fail, the check fails.
- `fail-on`: `none` by default, so the check only advises. Once you trust its findings on your pull requests, set `high`, and keep your tests and a person's review as what a merge needs. [What counts](#what-fail-on-counts) is listed below.

For more control, or on GitHub Enterprise Server, copy [`examples/github/witness.yml`](examples/github/witness.yml) instead and install your dependencies, with pytest, before its Witness step.

Your code runs with the `python` input of the action, else an activated environment, else an untracked `.venv` or `venv` in the repository, else the job's `python3`. It runs only under an OS sandbox, which the action sets up on GitHub's Ubuntu runners; where none works, that check is skipped with a note (`run: force` runs it without one; see [SECURITY.md](SECURITY.md)). Findings appear as annotations on the changed lines and as a table in the job summary.

Witness also posts a review on the pull request. To have it review with AI, pass an API key as a secret (without one, it posts only its exact checks and says so in the review):

```yaml
      - uses: jaxxnitt/witness@v0.9.0
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

What goes on the changed lines: every bug the AI review finds, each as a comment of its own on the line it is about, the most serious first. The review reads the change with the changed files and what Witness saw when it ran the old and the new code. Then it looks up what it needs in the rest of the repository, as it is now or as it was before: who calls this, what overrides it, where the other version of it is. Witness does the reading for it, and only of files git tracks. No later step drops a finding or merges two: what follows adds evidence. A comment with a checked fix stands on the lines the fix changes, and names the line of the bug. What an exact check says about the same function is put under the bug. Other exact findings come after, up to six comments, and the review lists the rest.

- **Bugs shown by running code:** a finding with an input and the old and new results, or with a test Witness had written for it, which passes on the base branch and fails on the change.
- **Old tests that fail on the new code (pytest, and vitest or jest when installed in the job):** Witness runs the base branch's own tests against the pull request's code, twice, in the sandbox, with the base branch's own test setup. Those closest to the change by what they import come first, and more as far as the time allows. The review names test files that could not run and those left out. The AI reviewer reads what has failed by the time it is asked (slow test suites run on beside it); without AI, a test that passed before and fails now is posted on the changed function it calls.
- **Callers left behind:** parameters changed and calls elsewhere weren't updated, or a function was removed and is still called. The comment lists the exact lines.
- **Other AI findings:** what the AI review found that wasn't shown by running code (or can't be run, such as a workflow file), with a short note saying why. When two tests written for a finding both pass on the new code and the reviewer, shown them, agrees that it was wrong, the finding moves to the summary under "Found, then taken back", with the reason.
- **Behaviour changed when the pull request says it shouldn't** (a refactor, a rename, "no functional change"), when no AI has read the results, and the advisory static checks (removed checks, swallowed errors, secrets).

Everything else is context in the review summary: tests that the change edited, renamed or deleted, behaviour changes the pull request means to make, the callers outside the pull request, and changed code no test reaches. While Witness works, a comment says so; it goes away when the review is done. A comment already on the pull request is not posted again on the next push (the review summary is brought up to date in place). On the next push, a comment that showed one plain call (a function or static method, with numbers, text or lists of them written out) has that call run once more (the comment carries the function's name, the call and a hash of the old result, hidden; never code). What a script, a written test or a call on an object showed is not run again by itself; the new review reads that code afresh. The comment then says "Fixed in abc1234" when the old result is back, or only "This example is fixed" when the review still names that function, or "Still different" with the new result. With nothing to run again, it says "Not found any more" when that code changed and the next complete AI review names neither the bug nor its function. Where GitHub allows it, a comment that is settled is then folded away, and so is the summary of an old review; "Show comment" opens it. A finding that is still open stays in sight, and so does a comment that somebody answered. The newest review ends with a folded list of all earlier comments and what became of them. Also, a review with nothing for a line says so in one comment (also when code could not be run), and a reviewer can let a flagged pull request through with the `witness-accepted` label.

The AI review needs the project's test dependencies installed before the Witness step, so it can run the code. On a pull request from a fork, GitHub gives the workflow no secrets and a read-only token, so there is no AI review and Witness cannot post comments, also not the one that says a review is under way; its exact checks still run, and the result is in the workflow run. `ai: "false"` turns the AI off.

#### What `fail-on` counts

With `fail-on: high`, the check fails on:

- a fact an exact check found: a file that can't be read as Python any more, (outside tests) a merge conflict left in any code or settings file, in Python an import that went while code still uses the name (type hints aside), or a name, or a module of a package, that went while another file still imports it, (outside tests) a key of a known kind or a password in a URL committed in code, a hidden line break that makes code look like a comment, a new dependency that doesn't exist (with `registry`), an old test that fails on the new code and that this change deleted, skipped or loosened;
- a compiled or packed file (`.so`, `.pyd`, `.pyc`, `.node`, `.dll`, `.exe`, `.class`, `.jar`, `.wasm`, `.whl`, `.egg`, `.pyz`) that the change adds or replaces, because nobody can read what is in it;
- a source file that the change puts out of Witness's sight: over 1 MB, not text, with a line over 20,000 characters (unless its name says it is generated, like `.min.js` or `_pb2.py`), or in a new folder that Witness skips (`vendor`, `dist`). Files that were already like that, and changes in such a folder the base branch has, are named in the review and pass;
- a bug from the AI review that is rated high or worse and that Witness showed by running the code, where the old code gives another result;
- a check on who may go on, or on a signature or token, that refused an input before the change and accepts it now, shown by running both versions.

Everything an exact check only asks about is listed and doesn't fail the check: a removed or changed access check, a deleted or skipped test, a weakened setting, code that could take user input. Correct changes do all of these too. If a person has to say yes to each of them in your repository, set `block-questions: "true"`; it then stops correct changes now and then.

Witness advises; your tests and a person decide, so use `fail-on` beside them, not in their place. A pass doesn't mean that no high bug was found, or that no access check went: `fail-on` is no security gate. It never fails on a finding the AI only read (as a bug in code the pull request forgot to change often is), on a bug in a new function (there is no old result, so what the code should do is the AI's reading; a new branch in a function that was already there does have one), on a finding without a severity, on an old test that fails (your own test run reports that), or on an error of Witness's own. The review says when a high finding wasn't counted. It judges each push afresh, so a bug shown on the last push counts only if this review shows it again. Without AI, without a sandbox, or on a fork's pull request, only the exact checks count. When the AI review did not finish (no answer from the model, the budget or the time limit reached, a file too large), `fail-on` judges what was found until then and otherwise passes; the review's first lines say what is missing. To fail the check there too, set `require-ai: "true"`; `require-run: "true"` fails it when Witness could compare none of the changed Python functions, or the change stops a changed function's file from importing. Both are off by default, and neither applies to a fork's pull request. A reviewer clears it with the `witness-accepted` label, which counts for the change it was given on: a new push takes it off.

#### What stands at the top

The review starts with what the pull request does, in at most three points, whether it does what its title and description say, and a merge risk. The risk only informs: it never blocks a merge.

The AI names the business rules a change can alter, each with its line. Witness works out the level from that:

- **Medium:** a rule about money, access (login, permissions) or stored data.
- **High:** such a rule, when ten or more places use the changed code, when it can't simply be undone, or when no test reaches it.
- **Low:** no business rule, or any other rule. One of those three facts makes it Medium.
- Open bugs only raise it: a critical or high one makes it High, a medium one at least Medium. Finding no bug never lowers it.

A review that could not read everything says "not rated" and why. "Low" is no promise that the change is right.

#### How each finding is marked

- **"Ran it: `649` → `499`"** under a finding is what the old and the new code gave for the same input. Where there is no such pair, it says "a test passes on the old code and fails on the new". It proves the difference, not the mistake: whether it is wanted is for you to decide. The AI's explanation can mention more than the one input shown, and a change you made on purpose can have this line when the AI misreads it.
- **"Ran it: a test fails on the new code"** means that there is no old result to compare with (a new function, a new parameter, or old code that doesn't load with the packages installed for the new). What the code should do is the AI's reading. These never count for `fail-on`.
- **No such line** means the finding is the AI reviewer's reading of the code, as with other AI reviewers.
- **Where tests can run.** Tests run for Python (pytest), for TypeScript and JavaScript projects whose own vitest or jest is installed at the top of the repository or in the package's folder, for JavaScript that Node's own test runner can load, for Go modules whose packages are in the job's module cache, and for Ruby projects that can load minitest. On Linux they also run for Ruby (rspec), Rust (cargo), PHP (PHPUnit or Pest, not a copy kept in the repository), Java (Maven) and C# (`dotnet test` with xUnit or NUnit). Witness never installs packages.
- **Not all of it was real** under a result names what the script or test that Witness ran replaced with its own version (files, the network, a clock), as far as Witness can read that from its code.
- **Fix, checked by running it** is a small edit you can commit with one click. Witness made it in a copy of the change and ran the test that showed the bug (it now passes) and the nearest tests of the project, the pull request's own among them (those that passed still do). It is offered only when all of that holds, for a bug that a test showed, in a pull request that adds or changes a test of that code. The comment says how many of those tests need the pull request's change; when none does, check yourself that the fix keeps what the change is for. It is checked against those tests and nothing more (in TypeScript, not even the types), so read it before you commit it.
- **"This check now lets in what it refused"** is said from the run alone, whatever the AI made of it: a function that decides who may go on, or whether a signature or token is good (Witness goes by its name: `is_admin`, `may_export` and `verify_token` count, `allowed` alone doesn't), refused an input before the change and says `True` to it now. (A guard that raises, and now returns nothing, is not covered by this rule.) It is rated high and counts for `fail-on`. When that is meant, a reviewer can put `witness: allow D-B1 <reason>` beside the function on the base branch.
- **Severity** (critical, high, medium or low) is the rating the reviewing model gave the bug. What it calls old, asked for by the pull request, a matter of style, or small and unsure is folded in the summary, not posted on a line; a critical or high bug is folded only if the model names the old line that already had it.

A review costs model usage on your own key or login, mostly between $0.20 and $1.40, and up to about $2 on a larger pull request, and takes mostly one to eight minutes, and up to twenty on a large change, the longest where many findings are tested or a project compiles slowly. The size of the change and the number of findings to test decide the price. A push is reviewed again, for close to the same price: only questions about code that didn't change are answered from the last review. The cost is printed in the review summary. A review stops asking the model once it has spent `WITNESS_MAX_COST` dollars (default 2; 0 for no limit), and it ends after 20 minutes on your own machine and in the ready-made workflows, and after 8 in any other CI job: it then posts what it has found, and says that it is partial and what it did not cover.

To give large changes longer, set both times in a workflow of your own, such as a copy of the example. GitHub's timer also covers installing and your tests, and a job that it stops posts nothing, so keep it at least 25 minutes above Witness's. On your own machine, set `WITNESS_MAX_SECONDS`.

```yaml
    timeout-minutes: 65
    steps:
      - uses: jaxxnitt/witness@v0.9.0
        with:
          max-minutes: 40
```

Nothing else needs setting. [`docs/settings.md`](docs/settings.md) lists what can be changed: the model, the time limit, a container to run the code in, a comment kind your team never acts on, and a split between the machine that runs code and the one that asks the model.

To see the comments as they would be posted, without posting them: `witness-review pr-comments --base main` (`--no-ai` for the exact checks only, which run no code unless you add `--run`).

On Windows, Witness reads the change and runs no code: use the GitHub workflow, or WSL, to have bugs shown by running them. (It has not been tried on Windows yet.)

On a Mac, a branch with someone else's commits is reviewed without running its code, unless you use a container or allow it ([why, and how](SECURITY.md#running-code-on-macos)).

**On your company's own GitHub server** (GitHub Enterprise Server): copy [`examples/github/witness.yml`](examples/github/witness.yml), not the short workflow above. Witness posts to the server the job runs on, and sends the job's token nowhere else.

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
PARAMETERS CHANGED, CALLS NOT UPDATED (calls whose lines you did not edit, in any file):
- django/utils/text.py::get_text_list: (list_, last_word=gettext_lazy("or")) -> (list_, sep, last_word=gettext_lazy("or"))
    django/contrib/admin/models.py:144  `sub_message["changed"]["fields"] = get_text_list(`
    django/contrib/admin/options.py:2856  `related = get_text_list(objs, _("and"))`
    django/core/management/commands/makemessages.py:373  `% get_text_list(list(self.extensions), "and")`
    … and 5 more
TESTS THAT REACH YOUR CHANGE (run them): tests/utils_tests/test_text.py, tests/admin_views/tests.py, …
```

This is output from adding a required parameter to a function in Django. The hook stops the agent only for removed functions that are still called and for calls that weren't updated. The whole brief, which `agent-check` prints, reports:

- deleted or renamed functions that are still called;
- parameter changes whose callers weren't updated (an added optional parameter is reported as safe);
- changed function bodies that other files call (static: not run; the behaviour diff is what runs them);
- the tests that reach the change, changed functions that no test reaches by the call graph, and uses of a changed function the call graph can't follow (`import … as`, stored references).

## Status

Witness is early-stage software.

- **Tested by its own test suite:** agent-check, the behaviour diff, the advisory checks, the pre-commit hook and the GitHub Action.
- **New:** review comments on pull requests and the agent check have had less use.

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

They run real code in the sandbox, so all of them in one process take ten to thirty minutes. In several at once, by class:

```bash
grep -ho "^class [A-Za-z0-9]*\(Test\b\|Mistakes\)" witness_review/test_*.py | cut -d" " -f2 | sort -u | xargs -P 6 -I{} ../.venv/bin/python -m unittest witness_review.test_detectors witness_review.test_ai_stages -k {}
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to report false alarms and add checks, and [SECURITY.md](SECURITY.md) for reporting security problems privately.

## Licence

Apache-2.0. See [`LICENSE`](LICENSE).
