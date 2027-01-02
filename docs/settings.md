# Settings

Witness needs an API key or a Claude Code login for the AI review, and nothing else. It works best with Claude, which it is built and tested with.

| Your key | |
|---|---|
| `ANTHROPIC_API_KEY` | Claude, from Anthropic. Recommended |
| `OPENROUTER_API_KEY` | Claude, through OpenRouter |
| `OPENAI_API_KEY` | OpenAI |
| `GEMINI_API_KEY` | Google Gemini |
| `XAI_API_KEY` | xAI |
| `WITNESS_API_URL`, `WITNESS_API_KEY` and `WITNESS_LEAD_MODEL` | Any other service, or a model of your own, that answers OpenAI's chat completions: its address up to `/v1`, its key, and the name of a model there |

With more than one, Witness takes the address first, then the Claude ones, then the first in this table. Your code goes to the service you choose: the GitHub Action uses the key you pass to it. On your own machine a key from OpenAI, Gemini, xAI or OpenRouter may be there for something else, so `witness-review` only says that it found one and sends nothing, until you set `WITNESS_EXPLAIN=key`. An address in `WITNESS_API_URL` is meant for Witness and needs no such yes. A model whose price Witness doesn't know counts as $8 and $40 per million tokens, so that `WITNESS_MAX_COST` still holds.

All the settings below have a default that fits most repositories. They are environment variables: in the Action, put them under `env:` of the Witness step.

| What a review may cost | |
|---|---|
| `WITNESS_MAX_COST` | Dollars after which a review asks the model nothing more. Default 2; 0 for no limit. Questions already on their way can end a little above it |
| `WITNESS_MAX_SECONDS` | Seconds after which a review ends and posts what it has. Default 1200 on your own machine, and 480 in CI, since Witness can't know when the job is ended, and an ended job posts nothing. In the Action, write minutes instead: `max-minutes: 20` under `with:`, which wins where both are set. The ready-made workflows allow 20 minutes, with a `timeout-minutes` of 45 |
| `WITNESS_STARTED` | Set by the Action: when its first step began, in seconds since 1970. The time a review may take counts from there |
| `WITNESS_LEAD_MODEL` | The model that reviews the change. Default `claude-opus-5-6` (`claude-opus-5-5` for an organisation on zero data retention, which Opus 5.6 does not accept), or the service's own model with another key |
| `WITNESS_LEAD_EFFORT` | How long that model thinks: `low`, `medium`, `high` (default), `xhigh` or `max`. More may find subtler bugs but takes longer and costs more |
| `WITNESS_AI=off` | No AI: the exact checks only, nothing leaves the machine |

| Running the project's code | |
|---|---|
| `WITNESS_PYTHON` | The Python with the project's packages: a path, or a command such as `python3.12`. By default Witness looks for the project's virtualenv, then takes the job's `python3` |
| `WITNESS_TEST_CMD` | How to run one test file, with `{file}` for its path, for example `python3 -m pytest {file} -q` (the Action's `test-command`). It is plain text, not JSON. By default Witness uses pytest, and the project's own vitest or jest |
| `WITNESS_RUN_BUDGET` | Seconds for the behaviour check of `witness-review --repo .`. Default 60 |
| `WITNESS_PASS_ENV` | Names of variables that the project's tests need, separated by commas. Everything else that isn't on Witness's short list is withheld from the code it runs, keys and tokens above all |
| `WITNESS_NO_RUN` | Run none of the project's code; the AI still reviews |

| How the code is shut in ([SECURITY.md](../SECURITY.md)) | |
|---|---|
| `WITNESS_CONTAINER_IMAGE` | Run the project's code inside this Docker or Podman image (no network, its own processes). It must have the project's dependencies, for example your dev or CI image |
| `WITNESS_CONTAINER_PYTHON` | The Python inside that image, for example `/opt/venv/bin/python`. Default `python3` |
| `WITNESS_REQUIRE_OS_SANDBOX` | Stop with an error where no sandbox of the operating system works, even if running without one was allowed. Off by default: turn it on in CI if you'd rather have the check fail than not notice that nothing was run |
| `WITNESS_ALLOW_UNSANDBOXED` | Run the project's code even without one (off by default). Only for code you trust: it can then read the job's keys and files |
| `WITNESS_SANDBOX=off` | Don't use the operating system's sandbox, to find out whether it is what breaks a test. Nothing runs then without the line above |
| `WITNESS_ALLOW_MACOS_RUN` | Run a pull request's code on a macOS CI runner (off by default). Use Linux runners for pull requests from people you don't trust |

| Saved answers | |
|---|---|
| `WITNESS_CACHE_DIR` | Where parsed code and the model's answers are kept, instead of `~/.cache/witness`. Choose a private folder outside the repository: who can write there could run their code |
| `WITNESS_EXPLAIN=queue`, `WITNESS_EXPLAIN_CACHE` | For running code and asking the model on different machines, below |
| `WITNESS_LEARN` | `report` or `on`, below |

## Running code on one machine, asking the model from another

To keep untrusted code and model access on different machines, set `WITNESS_EXPLAIN=queue` and `WITNESS_EXPLAIN_CACHE=<shared folder>` where the code runs, for example in a container with no network. Witness then writes each question for the model to that folder instead of asking it. On a machine with model access, `witness-review answer-queue <shared folder>` sends each question to the model as plain text, with no tools, and saves the answer. Run Witness again and it reads the saved answers. Repeat until it writes no new questions: the reviewer asks for what it wants to see, answers, and then its findings are tested, so expect up to eight rounds.

## Comments your team never acts on

Witness can measure which kinds of its comments your team acts on (experimental, off by default). It reads its own comments on the last 30 closed pull requests. A comment counts as acted on if a person reacted 👍, or if, after the comment, the pull request changed the lines near it or a file it points to (a caller left behind is fixed at the call). It counts as dismissed if a person reacted 👎 or the pull request merged without either change. Reactions from bots don't count. `witness-review learned --slug OWNER/REPO` (with `GITHUB_TOKEN` set) prints the rates. In the Action, `WITNESS_LEARN=report` adds them to the review summary, and `WITNESS_LEARN=on` also moves a kind of comment your team almost never acts on (none of 14, or at most 1 of 25) into the summary, except on one pull request in four, so it stays measured. Bugs shown by running code, failing old tests, removed functions still called and AI findings are never moved.
