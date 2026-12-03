#!/bin/bash
set -euo pipefail
mkdir -p out
"$JAVA_HOME/bin/javac" -d out *.java
"$JAVA_HOME/bin/java" -ea -Xverify:all -cp out Smoke
/openjml/openjml --esc --progress --show-not-implemented --show-skipped --code-math=safe --spec-math=bigint --prover=z3 --timeout=60 --timeout-method=120 Reservation.java
/openjml/openjml --esc --progress --show-not-implemented --show-skipped --check-feasibility=all --code-math=safe --spec-math=bigint --prover=z3 --timeout=60 --timeout-method=120 Reservation.java
