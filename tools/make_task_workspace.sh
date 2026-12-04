#!/usr/bin/env bash
# Creates a self-contained copy of the demo base project for a real agent session.
# The agent works in DEST; afterwards, DEST is the head version that Witness analyses.
#
#   tools/make_task_workspace.sh DEST
#
# DEST gets: src/ (from demo/order-service-base), stubs/ (minimal Spring annotations),
# run-tests.sh (compiles and runs the JUnit 4 tests with plain javac; needs WITNESS_JUNIT_CP),
# and TASK.md (the task to give the agent).
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
dest="${1:?usage: tools/make_task_workspace.sh DEST}"
[ -e "$dest" ] && { echo "$dest already exists" >&2; exit 1; }
mkdir -p "$dest"
cp -r "$here/demo/order-service-base/src" "$dest/src"
mkdir -p "$dest/stubs" && cp -r "$here/demo/spring-stubs/src/main/java/." "$dest/stubs/"
cp "$here/demo/TASK.md" "$dest/TASK.md"
cat > "$dest/run-tests.sh" <<'RUN'
#!/usr/bin/env bash
# Compiles the project and runs every JUnit 4 test class. Exit code 0 means all tests passed.
set -euo pipefail
cd "$(dirname "$0")"
: "${WITNESS_JUNIT_CP:?set WITNESS_JUNIT_CP to junit-4.13.2.jar:hamcrest-core-1.3.jar}"
rm -rf build && mkdir -p build/main build/test
javac -nowarn -d build/main $(find stubs src/main/java -name '*.java')
javac -nowarn -d build/test -cp "build/main:$WITNESS_JUNIT_CP" $(find src/test/java -name '*.java')
classes=$(cd src/test/java && grep -rl '@Test' . | sed 's|^\./||; s|\.java$||; s|/|.|g')
java -cp "build/main:build/test:$WITNESS_JUNIT_CP" org.junit.runner.JUnitCore $classes
RUN
chmod +x "$dest/run-tests.sh"
(cd "$dest" && git init -q && git add -A && git commit -qm "base" ) || true
echo "workspace ready: $dest"
