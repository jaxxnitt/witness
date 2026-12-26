# Rolling out Witness

Witness compares behaviour before and after a pull request. A staged rollout helps a team learn which findings are useful before the check becomes a merge gate.

## Stage 1: advisory checks

- Add the workflow to one repository with active pull requests.
- Keep the result advisory while reviewers learn how to read the report.
- Record false positives, missed behaviour changes and runs that take too long.
- Confirm that secrets stay in repository or organisation secret storage and are never printed in logs.

## Stage 2: tune the signal

Review the first set of reports with the maintainers. Agree which differences need a code change, which need a test update and which are expected. Adjust path filters or configuration only after you can explain the pattern you are trying to remove.

## Stage 3: make it required

Make Witness a required check only when the workflow is stable, the report is understandable to new contributors and there is a clear route for urgent fixes. Document who can bypass the check, how long a bypass may last and how the follow-up work is tracked.

## Ongoing review

Revisit the rollout after major model, prompt or workflow changes. Keep a small set of known good and known bad pull requests so you can tell whether a change improves the signal or only makes the report quieter.
