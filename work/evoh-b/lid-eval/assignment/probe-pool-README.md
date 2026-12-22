# Sealed probe-only panel (lid-eval)

Created 2026-12-19. Manifest `probe-pool-manifest.json` (`evoh.pool_manifest/v1`, panel `probe_only`, sha256 `e670fa08a449cca1`); archive `probe-pool.tar.zst` (sha256 `313f71355d5a8ac0a12bd747c611808acbb2168acaab216f16522961437a4960`, 1216508 bytes). Addendum of `pool-manifest.json` (sha256 `b9fe6dd4812ac352`), which is unchanged.

Public re-seal 2026-12-22 (host paths in bundle metadata replaced by logical roots; task content unchanged): [public-reseal-2026-12-22.json](public-reseal-2026-12-22.json). The sealed originals (manifest `f78b27438ac077c6`, archive `b9912c143b6e0f0b`) are the ones Stage B's records name.


40 single faults, each its own group, and 19 disjoint pairs of them (a pair is one cluster with its two singles); split PROSPECTIVE, `learning_eligible: false`; measured in probe mode only, never in an executor run. List both manifests as the evaluation's `pool_manifests`. Extract the archive only to evaluate, never where a development agent can read it.
