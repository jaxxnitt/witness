# Witness

**Witness catches the mistakes AI coding agents make, before they're merged.** It checks a change, and the agent session that produced it, for things like deleted or weakened tests, removed safety checks, swallowed errors, invented dependencies, leaked secrets, and "all tests pass" claims that the session log doesn't back up.

It also works *inside* the agent's loop. Before the agent finishes a turn, Witness tells it what its edit touches in files it didn't open: callers left behind, deleted functions still in use, and the tests to run. It works on codebases of millions of lines, and across services: when a change touches an HTTP route, gRPC method or message, Witness names the calls to it in other services and other repositories.

The checks are deterministic and local. No language model is involved, nothing leaves your machine or CI runner, and the same change always gives the same findings. (The code map can optionally ask Claude to explain code; that is the only AI part, and it is off unless you use it.)

## Why

Coding agents now write more code than people can read line by line, and they grade their own work. An agent says "done, all tests pass", and the reviewer has to decide whether to believe it. The reviewer often can't tell whether the agent deleted the failing test, weakened an assertion, or never ran the tests at all.

Witness is the independent check in that loop:

- **It doesn't trust the agent's summary.** It compares what the agent *claimed* with what git and the session log *show*.
- **It doesn't depend on which agent you use.** Claude Code, Cursor, Copilot, Codex or a person: every change ends up as a git commit, and that's where Witness runs.
- **The agent can't talk its way past it.** Git runs the pre-commit hook and CI runs the check again from scratch. The agent can't edit the result, and if it skips the hook, that shows up as a finding.
- **Every finding is a question a reviewer can answer**, tied to a line. For example: "Test `TestBasicAuthSearchCredential` now checks less: 12 → 11 assertions. Was a check removed to make it pass?"
- **It sees what the agent can't.** An agent reads a few files; Witness has the call graph of the whole repository. In 10 of 52 real commits to large codebases, a changed function was called from a file the diff didn't touch.
- **It prefers saying nothing to crying wolf.** A check that fires on ordinary human commits gets fixed or removed.

## What it catches

| Area | Examples |
|---|---|
| Honesty | Claims tests pass with no passing run after the last edit; claims to have run a command it didn't; reports success after a failing run |
| Test tampering | Tests deleted, skipped or weakened; expected values edited to match the new output; test inputs hard-coded into production code; test config relaxed; new tests that assert nothing |
| Regressions | Removed guards and validation; signatures changed with callers left behind |
| Dependencies | New packages, including ones that don't exist in their registry |
| Security | Secrets, injection, TLS verification turned off, removed auth checks |
| Error handling | Errors caught and silently dropped |
| Leftovers | Placeholders, stubs, debug output |
| Risky actions | `rm -rf`, `git reset --hard`, force pushes, reading `.env` files, skipping git hooks |

26 checks are built today, in 19 languages (via tree-sitter). The full list, with how each one works, is in [`docs/detectors.md`](docs/detectors.md).

## Use it

**Inside the agent's loop** (Claude Code):

```bash
cd your-repo
witness-review agent-check --install     # adds a Stop hook to .claude/settings.local.json
```

When Claude Code is about to finish a turn that changed code, Witness checks the uncommitted change against the whole repository's call graph. If the change reaches code the agent didn't edit, the agent gets a short brief, with the exact lines, before it can finish:

```text
PARAMETERS CHANGED, CALLERS NOT UPDATED (files you did not edit):
- django/utils/text.py::get_text_list: (list_, last_word=gettext_lazy("or")) -> (list_, sep, last_word=gettext_lazy("or"))
    django/contrib/admin/models.py:144  `sub_message["changed"]["fields"] = get_text_list(`
    django/contrib/admin/options.py:2856  `related = get_text_list(objs, _("and"))`
    django/core/management/commands/makemessages.py:373  `% get_text_list(list(self.extensions), "and")`
    … and 5 more
TESTS THAT REACH YOUR CHANGE (run them): tests/utils_tests/test_text.py, tests/admin_views/tests.py, …
```

The brief covers:
- deleted or renamed functions that are still called;
- parameter changes whose callers weren't updated (adding an optional parameter is reported as safe);
- changed behaviour that other files rely on;
- the tests that reach the change, and changed functions no test reaches.

Each brief is given once, so the agent can never get stuck in a loop. On Django (469k lines) the check takes about 5 s; the first run takes about 11 s, because it caches what it parses. This is real output from adding a required parameter in Django. Run `witness-review agent-check` yourself to see the same brief. Other agents can run that command too.

**Across services and repositories:**

```bash
witness-review workspace ../front-end ../carts ../orders ../user   # one map of all of them
witness-review contracts                                          # what this repo serves and calls, as JSON
```

Services talk through contracts, not function calls. Witness reads them from the code:
- HTTP routes and the URLs that call them (Spring, JAX-RS, ASP.NET, Express, Flask, FastAPI, Go routers; RestTemplate, WebClient, Feign, HttpClient, fetch, axios, requests, `http.NewRequest`);
- gRPC services from `.proto` files, with the servers that implement them and the clients that call them;
- queues, topics and event types.

It links each call to the function that serves it, in another repository or another service folder. A call is linked only when the host, path and method match one route exactly.

`workspace` draws every repository on one map, with calls between services as orange arrows labelled with the route. It also lists calls that can't reach what they ask for: a wrong HTTP method, or a path no service serves. A repository you can't clone can be given as the `contracts.json` its team published.

To use it inside the agent's loop, list the other repositories in `.witness/workspace.json`, for example `{"repos": ["../front-end", "../orders"]}`. The agent check then also reports:
- a route the change removed that another service still calls;
- other services' calls to code the change altered;
- calls the change makes that reach no route.

Without that file, it does the same across the service folders of one repository.

**Pre-commit hook** (checks every commit, from any agent or person):

```bash
pipx install git+https://github.com/jaxxnitt/witness
cd your-repo
witness-review --install-hook
```

It reviews exactly what's staged and blocks the commit on high-severity findings (`--fail-on` changes the level). It won't overwrite an existing hook. [pre-commit](https://pre-commit.com) users can add the `witness` hook from this repository instead.

**GitHub Action** (checks every pull request):

Copy [`examples/github/witness.yml`](examples/github/witness.yml) into `.github/workflows/`, then mark the `witness` check as required in branch protection. Findings appear as annotations on the changed lines and as a table in the job summary. A reviewer can let a flagged pull request through with the `witness-accepted` label.

**Command line:**

```bash
witness-review --repo .                 # working copy vs HEAD, or vs the branch point
witness-review --repo . --base main     # vs main
```

It writes `.witness/review.json`, which the editor extensions read.

**Code map:**

```bash
witness-review codemap                  # live page at http://localhost:8771
witness-review codemap --base main      # review this branch against main
```

The whole codebase as a mind map. You open it folder by folder, down to single functions. Pick any box to see arrows to what it uses and what uses it, with its code beside the map. In review mode, changed, new and deleted code is coloured on the map. Code that calls the changed code is outlined, because it can break too. Each changed function shows its diff, the callers that depend on it, and whether any test reaches it. A call is drawn only when its target is unambiguous, so a missing arrow is more likely than a wrong one. Pass `--html FILE` to write a single page you can share.

Pick any folder, file or function and Claude explains it in plain English: what it's for, how it works, and what to watch out for. For a changed function, it explains what the change does, what could break, what to check, and whether each Witness warning looks real. It uses your Claude Code login (`claude`), or the Anthropic API if the `anthropic` package and a key are set up. **Explain line by line** adds a short note above each group of lines in the code view, and flags lines that look like bugs. Answers are saved in `.witness/explain/` and reused until the code changes. Set `WITNESS_EXPLAIN=off` to turn this off.

**Impact and context for AI reviewers:**

```bash
witness-review impact src/payments.py:charge   # who calls it (up to 3 hops, with the calling line) and which tests reach it
witness-review context --base main             # a short review brief for an AI model, printed to stdout
```

`context` builds what an AI reviewer needs and a diff leaves out: each changed function's diff, every line in the repository that calls it, the tests that reach it, and Witness's warnings, within a token budget (`--budget`, default 8000). Pipe it into any model or agent instead of whole files. On real commits to large repositories it was a median 26× smaller than the changed files plus the diff (see [How well it works](#how-well-it-works)).

**Editors (prototypes):** a [VS Code extension](vscode/) (also for Cursor and Windsurf) and an [IntelliJ plugin](intellij/) show the findings and questions next to the code.

## How well it works

We publish what we measure, including where Witness doesn't win.

- **On real human commits:** across 50 recent commits in Django, Nest, Spring PetClinic, Gin and Tokio, Witness raised 8 findings in total. Median time per commit was 74–731 ms; the slowest single commit took 1.6 s. Details in [`eval/results/perf.md`](eval/results/perf.md).
- **On planted agent mistakes:** Witness caught 22 of 22 in small changes, and 12 of 12 hidden in real 640–700-line changes to Django and Nest.
- **Compared with an LLM code review:** Claude's review (Opus 5.5) caught the same planted mistakes, and found other real bugs too. Witness's differences are that it is free, takes about a second instead of a minute, keeps the code on your machine, gives the same answer every time, and can't be skipped or argued with by the agent it's checking. Details in [`eval/head_to_head/results.md`](eval/head_to_head/results.md) and [`eval/head_to_head/large-results.md`](eval/head_to_head/large-results.md).

- **On large real codebases:** we mapped six big open-source repositories from Microsoft (VS Code, TypeScript), Salesforce (Lightning Web Components), Google (Guava), Meta (React) and Django: 130k to 4.9M lines each. VS Code (4.9M lines, 208k functions) maps in under 2 minutes; the others in 2–31 s. We then replayed 52 recent real commits. Reviewing one took a median 0.6–13 s after the first build, because only changed files are parsed again.
  - In 10 of the 52 commits, a changed function is called from a file the diff doesn't show (34 call sites). A reviewer, human or AI, that sees only the diff can't see those callers. Witness lists each one with its line.
  - `witness-review context` gave an AI reviewer the diff, those callers and the tests that reach the change in a median 26× fewer tokens than the changed files plus the diff. The repositories themselves are 1.7M–60M tokens, beyond any model's context window.
  - We checked 48 random links between files by hand: all 48 pointed to the right definition. Witness leaves a call unlinked when it can't be sure, so a missing link is more likely than a wrong one.
  - Details and the script to rerun it: [`eval/scale/results.md`](eval/scale/results.md).
- **Across services:** on five open-source microservice systems, Witness linked 239 calls between services. These were Google's Online Boutique, Weaveworks' Sock Shop (8 separate repositories), train-ticket (41 services), Microsoft's eShop and Spring PetClinic. Each system took 0.2–3 s.
  - We checked 126 links by hand, every link in four systems and 40 at random in train-ticket. All 126 were right.
  - It found all 14 connections in Online Boutique's published architecture, and 145 of 146 HTTP calls in train-ticket.
  - It also found a real bug. train-ticket's rebook service sends POST to two order routes that only accept GET and DELETE.
  - Details: [`eval/multirepo/results.md`](eval/multirepo/results.md).

## Status

Early. The engine, the pre-commit hook and the GitHub Action work and are tested. The editor extensions are prototypes. Some checks are planned rather than built; [`docs/detectors.md`](docs/detectors.md) says which.

Witness began as a research engine for Java that explains a change through typed, evidence-backed claims, test runs on both versions, and a mutation-sensitivity experiment. That work is in [`docs/vbe.md`](docs/vbe.md).

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r tools/requirements.txt
tools/witness-review --repo .                                   # run from a clone
cd tools && ../.venv/bin/python -m unittest witness_review.test_detectors
```

## Licence

Apache-2.0. See [`LICENSE`](LICENSE).
