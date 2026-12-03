#!/usr/bin/env bash
# Runs Witness's own unit tests.
set -euo pipefail
cd "$(dirname "$0")"
./build.sh
java -cp "build/witness.jar:build/test-classes:$WITNESS_JUNIT_CP" org.junit.runner.JUnitCore dev.witness.WitnessTest
