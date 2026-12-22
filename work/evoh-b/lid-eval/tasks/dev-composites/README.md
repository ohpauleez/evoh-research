# DEV composites (lid-eval P2)

Ten DEV 2-fault composites of DEV fault primitives: the "primitive seen in DEV × composite" cell of the task
design ([plan](../../README.md), "Tasks"). They are evaluation material only: `learning_eligible: false`, withheld
from every learning stream.

Built 2026-12-17 with zero provider spend (local offline Maven in the kernel sandbox):

```
evoh pool dev-composites --out-dir work/evoh-b/lid-eval/tasks/dev-composites --count 10 \
  --addendum work/evoh-b/lid-eval/assignment/addendum-2026-12-17-dev-composites.json \
  --config work/evoh-b/evoh-research.toml
```

## Selection and validation

- Primitives: the DEV fault tasks of the frozen manifest (screen-excluded tasks and the constituents of the two
  earlier composites left out), each in at most one composite.
- Candidates: structurally composable pairs (distinct groups and methods, disjoint main and hidden test files, one
  base commit): 602. Ranked by HMAC-SHA256(seed `evoh-b.lid-eval.dev-composites.v1`, pair) and accepted greedily,
  in rank order, if valid and disjoint from the pairs accepted before.
- 21 candidates were validated; 14 passed, 10 were accepted, 7 failed the brief check: each paired one of the three
  `SqlTypesGsonTest` primitives (gson-fault-3da1e4137c, gson-fault-d839aa10c5, gson-fault-dc5dfcd391), whose own
  briefs show a hidden test name, so no composite can use them.
- Validation (`compositional_tasks.validate_composed_bundle`): the combined start fails both constituents' hidden
  tests and nothing else; each single fix still fails exactly the other constituent's tests; both fixes pass;
  the full module suite of the complete repair adds no failure; the brief shows each constituent's recorded symptom
  and no hidden test or fix-only name.

## Files

- `dev-composites.json` (`evoh.dev_composites/v1`): every composite of the output set with constituents, constituent
  groups, the per-constituent hidden-test map, content digest, validation checks and the addendum that routes it.
  It also lists the two earlier composites (`work/evoh-b/tasks/composed`, routed by
  `assignment/addendum-2026-12-08-evoh-b.json`), re-validated on temporary copies: both still valid.
- `dev-composites.tar.zst` (SHA-256 in `dev-composites.tar.zst.sha256`): the ten bundles. The bundle directories here
  are working copies (ignored by git); extract them from this directory with `tar --zstd -xf dev-composites.tar.zst`.
- `attempts.jsonl`, `compose-log.jsonl`: every validated candidate and its outcome, and the rejection reasons.
- `../../assignment/addendum-2026-12-17-dev-composites.json`: the forced-DEV addendum (rows: `cg_role:
  unseen_combination`, `learning_eligible: false`, `ancestry_group_ids`, `content_digest`). It is not next to the
  frozen manifest, so nothing loads it unless a configuration or evaluation spec lists it.

| Composite | Constituents |
|---|---|
| gson-composed-8d81692a80 | gson-fault-4a3a8e2586, gson-fault-f65e7a49f5 |
| gson-composed-2f0a960a6e | gson-fault-10475e739b, gson-fault-7b69895e5a |
| gson-composed-0b526ff649 | gson-fault-49942cef16, gson-fault-ae5bfb19ff |
| gson-composed-039eaebdb7 | gson-fault-1d5792b285, gson-fault-fc6c9f1d1e |
| gson-composed-a9e52dd5c7 | gson-fault-7ea8759c0b, gson-fault-eb67e85c79 |
| gson-composed-8ca5725dfc | gson-fault-afc6ace266, gson-fault-ddd4a2ff76 |
| gson-composed-c1b933f79e | gson-fault-b85756dcf0, gson-fault-bef8076fe8 |
| gson-composed-53016ee208 | gson-fault-b16a9bedb5, gson-fault-bb92ab28d4 |
| gson-composed-fc80aa56dd | gson-fault-056ea4f429, gson-fault-0db7779ff9 |
| gson-composed-d28fbd7ec7 | gson-fault-4c2073da75, gson-fault-af47589891 |
| gson-composed-7db520edce (earlier) | gson-fault-6294a2d4a6, gson-fault-835016b932 |
| gson-composed-8c20033f66 (earlier) | gson-fault-672a05c613, gson-fault-aee8cda558 |

## Streams

Composites must never run in a learning stream. `heldout_pool.stream_withheld_reason` names the rule (any
`unseen_combination`, constituent ancestry, `composed` source, or `learning_eligible: false` row), and
`heldout_pool.filter_stream_supply` applies it to a discovered task supply. The two earlier composites sit in a
configured task root and are DEV in a configured addendum, so stream discovery lists them until it applies the rule.
