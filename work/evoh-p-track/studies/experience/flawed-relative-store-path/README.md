# Flawed first run of the learning arms (2026-12-06, 17:14–22:01)

`memory_exp` and `views_exp` ran with a relative `execStore` path (the study was started with a
relative `--out-dir`). The study runner consolidated lessons into the real per-arm stores
(`arms/`), but each run's sidecar resolved the relative path from its own working directory and
opened a new, empty store inside the run folder. No learning-arm run ever saw a lesson
(0 of 84 injected or recalled), so these runs test "memory profile with an empty store", not
experience. Kept as evidence; excluded from the analysis.

Fix: every path handed to the plugin is absolute, and a relative store path is refused
(`core/stream.py`, `core/p_studies.py`, regression test in `tests/test_stream.py`). The learning
arms were re-run from empty stores; the `stock` and `views` arms (no store) are unaffected and kept.

## Archiving (2026-12-06)

These runs serve as an **empty-store control** (`RESULTS.md`), which needs their outcomes and run
records only. Kept per run: assessment, T0 checks and logs, hidden-evaluation logs, event stream,
trajectory, `deliverable.diff`, `workspace.patch` (verified against the moved workspace before it
was deleted, `flawed_run_reconstruction.json`), sidecar data, `request_composition.json`. Removed:
their provider traffic (capture logs, response bodies, session exports, replay fixtures; 150 MB),
since nobody will replay or re-analyze it. `workspace_reconstruction.json` says "overwritten"
because the recorded workspace paths were reused by the re-run; `flawed_run_reconstruction.json`
is the authoritative record for these runs.
