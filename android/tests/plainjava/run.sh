#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
output=build/verify-plain-java
mkdir -p "$output"
mapfile -d '' -t core_sources < <(find core/src/main/java -name '*.java' -print0)
javac --release 17 -encoding UTF-8 -d "$output" \
  "${core_sources[@]}" \
  app/src/main/java/kr/ac/cbnu/senseloop/UiSessionPolicy.java \
  app/src/main/java/kr/ac/cbnu/senseloop/CoinFormat.java \
  app/src/main/java/kr/ac/cbnu/senseloop/UiIntegrationContract.java \
  app/src/main/java/kr/ac/cbnu/senseloop/UiMissionPolicy.java \
  app/src/main/java/kr/ac/cbnu/senseloop/corebridge/GameEconomyActions.java \
  tests/plainjava/UiPolicySmokeTest.java \
  tests/plainjava/GameEconomySmokeTest.java
java -cp "$output" UiPolicySmokeTest
java -cp "$output" kr.ac.cbnu.senseloop.corebridge.GameEconomySmokeTest
