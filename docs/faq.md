# Frequently asked questions

Witness is an AI pull request reviewer that runs old and new code and shows where the results differ. This page answers common questions. For setup problems, see the troubleshooting guide in this folder.

## What does Witness check?

Witness focuses on behavioural differences between the base and head versions of a change. It helps reviewers see where outputs, errors or side effects changed, rather than only reading the diff.

## Does Witness replace tests or human review?

No. It adds evidence for review. Existing tests, type checks and maintainer judgement still matter, especially for design, security and product decisions.

## How do I add Witness to a repository?

Follow the GitHub Action setup in the README and action.yml. Start with the default configuration on a test pull request, then tune paths, commands and permissions for the repository.

## Which pull requests benefit most?

Changes to parsing, calculations, APIs, data transforms, error handling and other behaviour with observable outputs benefit most. Pure documentation or formatting changes usually produce little useful signal.

## Why did Witness report a difference that looks harmless?

Some differences are expected, such as timestamps, ordering, generated identifiers or improved error messages. Review the old and new outputs and decide whether the change is intentional. If it is, explain it in the pull request.

## Why did Witness report no difference?

The exercised inputs may not cover the changed behaviour, the change may be internal only, or the outputs may genuinely match. Check the examples and evaluation guidance for ways to widen coverage.

## How should I report a false positive or false negative?

Open an issue with the pull request or a minimal repository example, the Witness version or commit, configuration used, expected result, actual result and the relevant old and new outputs. Remove secrets and private code before posting.

## Where do security concerns go?

Follow SECURITY.md for vulnerabilities. Do not post tokens, private repository contents or exploit details in a public issue.
