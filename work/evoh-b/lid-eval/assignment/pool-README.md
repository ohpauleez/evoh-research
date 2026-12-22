# Sealed prospective pool (lid-eval P2)

Created 2026-12-18. Manifest `pool-manifest.json` (`evoh.pool_manifest/v1`, sha256 `b9fe6dd4812ac352`); archive `pool.tar.zst` (sha256 `a6953a3f18988c2cec41007a3a7b59c9615815c075605dfa0946d23902e42730`, 1617199 bytes).

Public re-seal 2026-12-22 (host paths in bundle metadata replaced by logical roots; task content unchanged): [public-reseal-2026-12-22.json](public-reseal-2026-12-22.json). The sealed originals (manifest `58034170f448c826`, archive `028c85cfc8cb8de1`) are the ones Stage B's records name.


| Panel | Single | 2-fault | 3-fault |
|---|---:|---:|---:|
| pilot | 15 | 4 | 2 |
| confirmatory | 45 | 14 | 5 |

Split PROSPECTIVE; every row is `learning_eligible: false`. The archive holds task contents: extract it only to evaluate (an exposure row per run), never where a development agent can read it. The confirmatory panel stays unopened until the final evaluation; the pilot panel never merges into it.
