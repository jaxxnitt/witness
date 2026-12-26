# Troubleshooting

Witness runs old and new code and reports where behaviour differs. Use this guide when a review does not start, produces no evidence, or reports a difference you cannot reproduce locally.

## Record the context first

- Note the Witness version or commit, Python version, operating system and whether you used the CLI, pre-commit hook or GitHub Action.
- Record the base and head commits, the configuration file and the command or workflow that ran.
- Remove API keys, private source code, prompts and customer data from logs before sharing them.
- Reduce the case to the smallest pull request, function or test input that still shows the problem.

## No review or no evidence is produced

- Confirm the action or hook is enabled for the branch and event you expected.
- Check that the workflow token has the permissions described in the README and that required secrets are present without printing their values.
- Verify the base commit can be fetched and that the changed files are included by your configuration.
- Look for an early setup, dependency or test collection error. Witness cannot compare behaviour if either side fails before the target code runs.

## A reported difference looks wrong

- Run the same inputs against the base and head commits locally and compare exit status, output and side effects.
- Check for time, randomness, network, filesystem and environment differences between the two runs.
- Confirm fixtures and generated files are identical, and state which result you expected and why.
- Attach a minimal example with the differing input and output, sanitised as needed.

## Reporting a problem

Include the version, run mode, base and head commits, configuration with secrets removed, expected behaviour, actual behaviour and first relevant error lines. Follow SECURITY.md for vulnerabilities or credential exposure.
