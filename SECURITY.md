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

- Code from the reviewed repository running where it shouldn't, for example while Witness only reads it (a file in it
  that Witness loads as its own cache, for example).
- Witness writing, deleting or following a link outside its own temporary folders. It runs code on copies. In your
  checkout it writes only its own `.witness/` folder (without a sandbox, `WITNESS_ALLOW_UNSANDBOXED=1`, the code it runs can write there too), git's list of worktrees while it runs (a run that was killed leaves an entry; `git worktree prune` removes it), and the hook or settings file you ask it to install.
- A way out of the sandbox the behaviour check and the AI-written tests run in: network access, file writes outside the
  scratch directory, or reading something this page says is hidden.
- Witness's own commands (git, the parsers) starting a program named by a file in the reviewed repository or a
  folder Witness reads (a committed `git`, `claude`, `python` or virtual environment). Every git command Witness runs is given `core.fsmonitor=false`,
  `safe.bareRepository=explicit` and `core.hooksPath=/dev/null`, which take precedence over a repository's own
  config: no hook runs, even one in a folder the pull request edits (husky's `.husky/`). This needs git 2.31 or newer;
  Witness stops on an older one.
- A pull request deciding what Witness sees of it. Witness reads the real lines whatever its `.gitattributes` says,
  refuses to open a link that leaves the repository, and lists a changed source file it can't read as not reviewed. It
  runs the base branch's tests with the base branch's test setup (`conftest.py`, pytest, vitest and jest config).
- Secrets (an API key, a GitHub token) leaking into comments, logs or files Witness writes.
- Anyone stopping Witness from posting a finding. Only comments by the account Witness posts as count as already posted.
- A change that makes Witness skip or silence its own findings, such as a `witness: allow` comment the change itself
  adds, copies or moves.

Running the repository's tests is by design: the behaviour check executes the code under review, as `pytest` would.
Code that means harm can notice that and act like the old version, so "compared, the same" is no proof against it.
That code runs under operating-system isolation: `sandbox-exec` on macOS with a deny-by-default profile, and
`bubblewrap` (`bwrap`) on Linux when it is installed and allowed to create namespaces. The code may write only into a
private folder made for that run (its `TMPDIR` and `HOME`) and, under bubblewrap 0.7 or newer, add files at the top of the project
and in a `/dev/shm` of its own (both kept in memory, at most 256 MB each, gone after the run; the project's own files can't be changed; tests in Rust, PHP, rspec, Java and C# can write to the copy they run in, which is thrown away), has no network of any kind (including Unix sockets and DNS
on macOS). What it can read differs by platform:
- **Linux:** only the system folders Python needs (`/usr`, `/etc`, `/lib*`, `/bin`, `/sbin`), the repository,
  Witness, the Python installation running it and its private folder. It has its own process namespace and `/proc`,
  so other processes (a CI job's environment and tokens) are out of reach, and host sockets under `/run` are too. So is what
  keys kept in the kernel hold (tried on x86-64, not on ARM); where the processor or kernel takes no such filter, Witness runs the code all the same and says so in its log.
- **Windows:** there is no sandbox for it, so Witness runs no code there, whatever is set. It reads the change only. Use the GitHub workflow or WSL to have bugs shown by running them.
- **macOS:** files under your home folder other than the repository, Witness and the Python installation are out of
  reach, and so are other programs' files in `/tmp` and other terminals; files elsewhere (for example `/opt`, other volumes) are
  readable. The code can start any installed program, and it can read other running programs' environment variables
  (macOS gives no way to hide them). A program it starts in the background can outlive the run, still inside the
  sandbox. So on a Mac, Witness runs only your own commits' code unless you opt in (below);
  run code you don't trust in CI on Linux or in container mode.

Git config (where CI job tokens are kept), `.git-credentials`, `.netrc` and `.pypirc` are hidden from the code at any depth of the
repository, in container mode too. So are other files with a credential file's name (`.env`, `.npmrc`, `*.pem`, `*.key`,
`kubeconfig` and the like) that git doesn't have as they are: your own, or written by an earlier step of the job. The same goes for what sign-in steps and package tools
leave behind (`gha-creds-*.json`, `.docker/`, `.aws/`, `.azure/`, `.yarnrc.yml`, `auth.json`, `nuget.config`, `settings.xml`, `pip.conf` and the like). A committed one
stays readable, since a project can need its `.env.test`. A small file with any other name
(`prod.env.old`, `notes.txt`) is hidden when git doesn't track it and it has a line that sets a key, a token or a password. Everything that git ignores is hidden too (your notes, data, logs), but for what a run can need: installed packages, folders a build writes
(`dist`, `build`, `lib`, `out`, `target` and the like), source code, and `.html`, `.css`, `.c`, `.h`, `.map` and `.lock` files. A file that git neither tracks nor ignores stays readable. In `node_modules`, `.venv`, `venv` and `site-packages` this covers the files directly in that folder (`.venv/pip.conf`,
`node_modules/.npmrc`), not those further down (in Composer's `vendor` and Bundler's folders `.env` and `.npmrc` are hidden at any depth): an installed package can need its `cacert.pem`. Container mode hides all of `.git`; elsewhere the rest of it (`packed-refs`, `FETCH_HEAD`, logs, hooks) stays
readable, since a project's tests can use git. Git leaves the password out of the addresses it writes there; a job step that puts a token in one of those files itself shows it to the code. On Linux the number of processes is not limited, except in container mode, and neither is the disk space a run fills in all (one file: 1 GB), so use runners that are thrown away after a job. Each run gets a folder of its own, so one run can't leave a file that changes the next.
The reviewing model has no tools. It can ask for a search or for lines of a file, and Witness answers from the files git tracks: no links, no untracked files (`witness-review` on your own machine adds the new files that git doesn't ignore), no files that hold credentials, nothing outside the repository.
Where the pull request's code may run, it can also write a small test, at most eight in a review. Witness runs each on the old and the new code in the sandbox described here and shows the model what came out, without the secrets it recognises. On a pull request from a fork, and where there is no sandbox, it can't. On Linux a Go project's tests can also read the job's Go toolchain and module cache. Likewise for the other languages: tests in Rust read the toolchain and the downloaded crates, in Java the Java and Maven installations and `~/.m2/repository`, in C# the .NET installation and `~/.nuget/packages`, in Ruby the installed gems, in PHP the project's `vendor`; read only, without the credential files that stand beside them. So text in
a pull request can talk it into reading other code of the same repository, and what it reads could be quoted in a comment, which whoever can read the repository can read too.
Values that look like secrets (tokens, private keys, passwords in URLs or assignments) are replaced by a marker that
starts with `[redacted:` in what Witness prints, saves and posts, and in what it sends to the model. Files that hold
credentials (`.env`, `*.pem`, `*.key`, `.npmrc`, `.netrc`, `kubeconfig` and the like) are not sent to the model at all. In
other configuration files (YAML, JSON, TOML, Terraform, a Dockerfile, a Makefile, a shell script) the value of a setting named like a password, a token
or a key is hidden, quoted or not, on changed and unchanged lines, and also where other files, test output or results repeat it, unless it is plainly no secret (`true`, a file's path, a version, a reference such as `${DB_PASSWORD}`), and so is
every value under `data:` or `stringData:` of a Kubernetes Secret in YAML. What it can
miss: a short value or one that reads like a word or a name (`postgres`, `admin1`) where it stands away from its setting, a password that looks like one of those, starts with `$` or is made of several plain words, one given
to a program without a name (`mysql -ppassword`), one in a comment or a sentence that no configuration file holds, one under a name that
says nothing (`os.environ.get("DB", "...")`), one on the line after its name in source code, and a Kubernetes Secret written as JSON,
on one line (`data: {key: ...}`) or as a template's default, and a number or a plain word (`changeme`) in one when the diff doesn't show its `data:` line. Backwards, in hex, in base64 or encoded for a URL such a value is hidden too; code or text that writes it in any other form (in pieces, letter by letter, in another
encoding) isn't caught. It is no replacement for a secret scanner. A pull request comment posted from a run without
an OS sandbox shows no values at all. On Linux the code is also limited in memory
(4 GB address space), file size and CPU time. It gets an environment built from an allowlist, so tokens and keys in your shell or CI job
are not passed on; `WITNESS_PASS_ENV` names extra variables a test suite needs. It may start other programs, which
inherit the same limits. The escape tests are `SandboxEscapeTest` in `tools/witness_review/test_detectors.py`.

On GitHub's Ubuntu 24.04 runners, which stop unprivileged user namespaces through AppArmor, the Action allows them for
that job (`sysctl kernel.apparmor_restrict_unprivileged_userns=0`; the runner is a throwaway VM) so bubblewrap works.
Without an OS sandbox (Linux without a working bubblewrap), Witness
skips the behaviour check and says so. `--allow-unsandboxed` (`run: force` in the Action) runs it anyway: the
replay of recorded inputs then has only an in-process guard, which code can get around, and the project's tests and the
AI's test runs have no guard at all, as when you run the tests yourself. Use it only on code you trust.

Code can find out that Witness is running it and behave well for as long as it does. The checks without AI are made for
honest mistakes, not as a security gate: changes in a folder it skips (`vendor`, `dist` and the like) that your base branch already has are named, not read, and a run without findings is no proof against an author who means harm, so keep a person's
review on code from people you don't trust. On a runner of your own that is reused, don't run the job as root.

A passing test is not proof. Code under review runs in the same process as the test runner, so it can make a test
pass. Witness reports what failed; it never treats a pass as evidence that a change is right.

## The job that holds your key

A workflow that installs the pull request's dependencies runs their install scripts in that job, outside Witness's
sandbox, and Witness's key is in the same job. GitHub gives no secrets to pull requests from forks, so this concerns
branches in your own repository. Keep other secrets out of that job, and install without scripts where the project
allows it (`npm ci --ignore-scripts`). `run: force` (`WITNESS_ALLOW_UNSANDBOXED`) goes further: it runs the pull request's
code itself with no sandbox next to that key. Use it only for code you trust; where bubblewrap can't work, give Witness a container image.

A tag can be moved. To fix the version of Witness that sees your key, use a commit: `uses: jaxxnitt/witness@<commit sha>`.
The reusable workflow (`uses: jaxxnitt/witness/.github/workflows/review.yml@<commit sha>`) runs the action of that same commit.
It installs nothing from a fork's pull request, never gives one the key, and refuses to run on `pull_request_target`. Pass it the
key by name, not with `secrets: inherit`.
What it installs for a branch of your own can run code (a source package's `setup.py`, a Yarn plugin in the repository). What that code
adds to `GITHUB_ENV` or `GITHUB_PATH` is dropped, and pnpm's `.pnpmfile.cjs` and Yarn's `yarnPath` are ignored. This is no wall: the
code runs as the same user on the same machine as the later step with the key, so it can change files that step uses, Witness included.

## Supported versions

Security fixes go into the main branch and the next release. Older releases are not patched.

## Running code on macOS

On macOS, Witness runs the project's code in the system sandbox: no network, no writes outside its own temporary
folder, and none of your home folder except the repository. One thing macOS can't hide: other programs' environment
variables. That is the same access the code has when you run its tests yourself, so for your own changes it adds no risk.
For pull requests from people you don't know:

- in CI, use a Linux runner (on a macOS runner Witness doesn't run the code unless `WITNESS_ALLOW_MACOS_RUN` is set);
- on a Mac, Witness doesn't run a change's code when its commits are by someone other than you (your git
  `user.email`), unless you set `WITNESS_CONTAINER_IMAGE` (an image with the project's dependencies: the code then runs
  in a container with no network, its own processes, your user rather than root, and the `.git` folder hidden) or
  `WITNESS_ALLOW_MACOS_RUN=1` if you trust it. This is a courtesy, not a security boundary: commit authors can be set to
  anything, so for a stranger's code use container mode or CI on Linux.

## Upgrading from 0.8 or older

Hooks keep the command they were installed with. Run `witness-review --install-hook` and the agent check's install command
again after upgrading, so they start Witness the way this page describes.

The commands `map`, `approve`, `check`, `verify`, `codemap`, `impact`, `context`, `contracts` and `workspace` are gone.
`witness-review --repo .` checks a change, and `pr-comments` reviews it.
