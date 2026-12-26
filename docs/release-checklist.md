# Release checklist

Use this checklist before publishing a Witness release.

## Before tagging

- [ ] Confirm the version in `pyproject.toml` matches the intended release.
- [ ] Run the test suite and fix any failures.
- [ ] Run the evaluation cases in `eval` for changed review behaviour.
- [ ] Smoke test the GitHub Action from `action.yml` on a sample pull request.
- [ ] Check at least one example in `examples` against the current output format.
- [ ] Review `SECURITY.md` and provider configuration notes for stale guidance.

## After publishing

- [ ] Confirm the release tag is available to Action users.
- [ ] Verify the README examples use the new version where needed.
- [ ] Publish release notes covering review behaviour, providers and breaking changes.
