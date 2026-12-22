# External language

Use `asta evolve init TASK --template external --language rust --json` (also C,
Go or Java). Keep compiler commands and the fixed harness in trusted build inputs.
Build offline in execute, run the binary under limits, and let score recompute
the reference from seeded inputs. For Java/Go runtimes that reserve large address
spaces, `memory_mb = 0` disables the address-space limit; use container memory
limits for containment instead. Set `file_bytes` large enough for build outputs.

For another language, adapt the explicit build step and interface rather than
assuming a template exists. Pin the compiler/image; bubblewrap mounts system
tools, not arbitrary home-directory toolchains. Validate a compile failure and a
wrong-answer control; absent compilers are evaluator infrastructure errors.
