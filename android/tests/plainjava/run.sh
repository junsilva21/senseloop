#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p build/verify-plain-java
javac -encoding UTF-8 -d build/verify-plain-java \
  app/src/main/java/kr/ac/cbnu/senseloop/UiSessionPolicy.java \
  app/src/main/java/kr/ac/cbnu/senseloop/CoinFormat.java \
  app/src/main/java/kr/ac/cbnu/senseloop/UiIntegrationContract.java \
  app/src/main/java/kr/ac/cbnu/senseloop/UiMissionPolicy.java \
  tests/plainjava/UiPolicySmokeTest.java
java -cp build/verify-plain-java UiPolicySmokeTest
