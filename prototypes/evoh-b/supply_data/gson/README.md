# Gson supply data: log- and profiling-heavy task templates

`logprof_templates/` holds the hand-written templates of the logprof task stratum (RQ-A2), written for the
Gson repository (`google/gson`, Maven module `gson`). They are **Gson-specific supply data**, not part of the
generic harness in `core/`: every patch, hidden test, workload and brief names Gson classes and paths.

One subdirectory per template (`template.json`, `inject.patch`, `HiddenTest.java`, `brief.md`, optional
`Workload.java`); the format is documented in `core/logprof_tasks.py`. A template's identity
(`validation_summary.template_sha256` of the bundles it produced) is the hash of its files' names and bytes, so
the recorded P-track logprof bundles (`gson-logprof-<key>`) stay reproducible from this location.

Build the tasks from a pinned Gson checkout (zero spend, offline Maven):

```
python -m core.logprof_tasks --templates-dir supply_data/gson/logprof_templates \
  --repo <gson checkout> --repo-name gson --module gson --out <task root> --supply-dir <supply dir> [--config FILE]
```

Templates for another repository go in `supply_data/<repository>/logprof_templates/`.
