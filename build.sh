#!/usr/bin/env bash
# Builds build/witness.jar with only the JDK and JUnit 4 (no Maven/Gradle needed).
set -euo pipefail
cd "$(dirname "$0")"
: "${WITNESS_JUNIT_CP:?set WITNESS_JUNIT_CP to junit-4.13.2.jar:hamcrest-core-1.3.jar}"
rm -rf build/classes build/test-classes
mkdir -p build/classes build/test-classes
javac --release 17 -nowarn -d build/classes -cp "$WITNESS_JUNIT_CP" $(find src/main/java -name '*.java')
jar --create --file build/witness.jar -C build/classes .
if [ -d src/test/java ]; then
  javac --release 17 -nowarn -d build/test-classes -cp "build/witness.jar:$WITNESS_JUNIT_CP" $(find src/test/java -name '*.java')
fi
echo "built build/witness.jar"
