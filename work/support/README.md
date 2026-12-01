# Shared research evidence support

`provenance.py` is the reusable substrate extracted from the VEK runner and verifier: deterministic
input/tree identities, source-closure capture, atomic JSON publication, bounded process groups,
sealing/read-only inventory checks and logical tool-root identities. Domain-specific proof methods,
fault definitions and scoring remain in each adapter. Legacy sealed runs retain their own scripts.

`verified-event-kernel-stateful-calibration` is the first consumer. Its qualification includes
integrity and relocation controls. Baseline design should reuse this module for the Java repository
and algorithm adapters, with an explicit schema/migration policy, rather than create another runner.
