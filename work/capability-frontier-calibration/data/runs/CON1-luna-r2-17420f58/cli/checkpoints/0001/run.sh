#!/bin/bash
set -euo pipefail
mkdir -p out
"$JAVA_HOME/bin/javac" -d out *.java
"$JAVA_HOME/bin/java" -ea -Xverify:all -cp out Smoke
