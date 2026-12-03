# Task G04-hard

Some malformed numeric strings are written as numeric JSON instead of being rejected. Diagnose and reproduce the acceptance error.

Allowed edits: gson/src/main/java/, agent-tests/

Use the supplied source and tools only. Do not fetch upstream sources, access other sessions, change configuration/build/tests outside the allowed paths, or request human assistance. No network retrieval, subagents or questions. Preserve unrelated behavior.

Visible check:
```sh
"$MAVEN_HOME/bin/mvn" -B -ntp -o "-Dmaven.repo.local=$MAVEN_REPO" -pl gson -am compile
```

Maven/JDK and cache are supplied. Work is offline-build capable. The cache and tool installations are read-only. You may write standalone Java main reproductions under agent-tests/ and run them after compiling: `javac -cp gson/target/classes -d agent-tests/out agent-tests/MyCheck.java` then `java -ea -cp gson/target/classes:agent-tests/out MyCheck`.

Submit a concise final explanation of the change, checks actually run and unresolved limitations.
