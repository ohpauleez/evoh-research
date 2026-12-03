#!/bin/bash
set -euo pipefail
mkdir -p out
"$JAVA_HOME/bin/javac" -d out *.java
"$JAVA_HOME/bin/java" -ea -Xverify:all -cp out Smoke
/openjml/openjml --esc --progress --code-math=safe --spec-math=bigint --prover=z3 --timeout=60 Reservation.java
/openjml/openjml --esc --progress --check-feasibility=all --code-math=safe --spec-math=bigint --prover=z3 --timeout=60 Reservation.java
