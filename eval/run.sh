#!/usr/bin/env bash
# Reproduces every number in the README: the demo VBE and the mutation-sensitivity experiment.
set -euo pipefail
cd "$(dirname "$0")/.."
./build.sh
D=demo
./witness analyze --base $D/order-service-base --head $D/order-service-head \
  --extra-src $D/spring-stubs/src/main/java --tests --trace $D/agent-trace.jsonl --out examples/demo-vbe
./witness mutate --base $D/order-service-base --head $D/order-service-head \
  --extra-src $D/spring-stubs/src/main/java --out eval/results
rm -rf eval/results/reference
