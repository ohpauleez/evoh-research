# Accessing audit evidence

Active qualification, regrade, lifecycle and snapshot receipts remain directly readable. The
earlier synthetic controller and snapshot fixtures from developing this audit are retained as
byte-preserving gzip/tar archives under `data/archives/`. `catalog.json` records original root,
every member hash, whole-tree identity and archive hash. Initial/follow-up review references to an
older fixture root can be resolved through that catalog.

Verify all archived bytes without modifying the workspace:

```sh
python3 work/concurrency-grader-audit/archive_history.py verify
```

For inspection, extract a selected archive into a fresh private directory under `/tmp/opencode`
using Python `tarfile.extractall(..., filter='data')`, then check its directory identity against
the catalog's `source_tree_sha256`. Expanded copies were removed only after archive verification
and an actual byte-exact extraction round trip. The original pilot/frontier model runs, graders,
protocols and accepted Sol baseline remain protected by `data/input-manifest.json`.

This compaction concerns synthetic fixtures created by this audit. It does not convert the old
Gson candidate/checkpoint layout. The future checkpoint codec and its measured savings are
documented separately in `data/snapshot-controls.json` and `daily-memory-handoff.md`.
