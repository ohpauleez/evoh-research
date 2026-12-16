# Vendored: harness-cg RLM REPL worker

`worker.py` is a verbatim copy (byte-identical) of `src/rlm_train/worker.py` from harness-cg
(<https://github.com/alexzhang13/harness-cg>, commit `5272afd`, "Language Model Harnesses can be Compositional
Generalizers: code release"), Copyright (c) 2026 az, distributed under the MIT License (see `LICENSE` in this
directory, copied from the same commit).

EvoH runs it as the stdlib-only JSONL REPL worker of `rlm_query` and the B1 harness-cg runtime
(`core/rlm_runtime.py` `HarnessCGRuntime`): a temporary copy is started inside Bubblewrap, so the package never
depends on a checkout of the reference repository. `[toolchain] rlm_worker` in an evoh.toml layer selects
another copy. Do not edit `worker.py`; replace it with a newer upstream copy and update the commit above.
