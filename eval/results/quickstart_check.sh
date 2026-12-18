#!/bin/sh
# The README's quick start, verbatim, from a freshly built wheel in a clean virtualenv (what pipx gives a user).
# Run from the repository root:  sh eval/results/quickstart_check.sh
set -e
T=$(mktemp -d "${TMPDIR:-/tmp}/witness-quickstart.XXXXXX")
python3 -m venv "$T/venv"   # as pipx does; a bare system pip 21 can build an UNKNOWN-0.0.0 wheel instead
"$T/venv/bin/pip" wheel --quiet --no-deps -w "$T/dist" . 2>/dev/null
ls "$T"/dist/witness_review-*.whl >/dev/null || { echo "quick start: the wheel did not build"; exit 1; }
"$T/venv/bin/pip" install --quiet "$T"/dist/witness_review-*.whl 2>/dev/null
export PATH="$T/venv/bin:$PATH"
cd "$T"
witness-review --version
out=$(witness-review demo 2>&1)
echo "$out" | tail -12
echo "$out" | grep -q "D-S2" || { echo "quick start: the demo found no secret"; exit 1; }
echo "$out" | grep -q "D-T1" || { echo "quick start: the demo found no deleted test"; exit 1; }
echo "$out" | grep -q "^Witness: Behaviour check\|behaviour check" || { echo "quick start: no behaviour check line"; exit 1; }
echo "$out" | grep -q "pipx inject witness-review pytest" || { echo "quick start: no hint when pytest is missing"; exit 1; }
# the README's next step: add pytest, and the behaviour check runs
"$T/venv/bin/pip" install --quiet pytest 2>/dev/null
out=$(witness-review demo 2>&1)
echo "$out" | grep "^Witness: Behaviour"
echo "$out" | grep -q "D-B1" || { echo "quick start: with pytest, the demo found no behaviour change"; exit 1; }
echo "quick start OK"
