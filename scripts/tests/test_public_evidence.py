"""Synthetic byte witnesses and local Git fixtures; no real captures or providers."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from refresh_public_evidence import EvidenceError, refresh, sha256
from readdress_public_snapshots import object_graph, repair, tree_identity


class PublicEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "repo"
        self.root.mkdir()
        self.originals = base / "originals"
        self.originals.mkdir()
        self.report = base / "normalization.json"
        self.rows = []
        self.git("init", "-q")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.PIPE)

    def write(self, name, raw):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def manifest(self, name, value):
        return self.write(name, (json.dumps(value, indent=2) + "\n").encode())

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "fixture")

    def normalize(self, name, public=b"public bytes\n", backup=True):
        path = self.root / name
        original = path.read_bytes()
        if backup:
            target = self.originals / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(original)
        path.write_bytes(public)
        self.rows.append({"path": name, "original_sha256": sha256(original),
                          "public_sha256": sha256(public)})

    def run_refresh(self, apply=False, **kwargs):
        self.report.write_text(json.dumps({"applied": True, "files": self.rows}))
        return refresh(self.root, self.originals, self.report, apply=apply, **kwargs)

    def test_both_path_layouts_preserve_format_and_observations(self):
        observation = b'{"code_version":"original-id","request_size":1024,"measurement":0.75}\n'
        self.write("work/run/result.json", observation)
        old = sha256(observation)
        local = self.write("work/run/evidence-manifest.json",
                           ('{ "result.json" : "' + old + '" }\n').encode())
        repo = self.manifest("docs/evidence-manifest.json",
                             [{"path": "work/run/result.json", "sha256": old}])
        self.commit()
        public = observation.replace(b"original-id", b"public-id")
        self.normalize("work/run/result.json", public)
        result = self.run_refresh(apply=True)
        self.assertEqual(result["counts"]["entries_refreshed"], 2)
        self.assertEqual(local.read_bytes(), ('{ "result.json" : "' + sha256(public) + '" }\n').encode())
        self.assertEqual(json.loads(repo.read_bytes())[0]["sha256"], sha256(public))
        self.assertEqual((self.root / "work/run/result.json").read_bytes(), public)
        self.assertIn(b'"request_size":1024,"measurement":0.75', public)

    def test_deepest_first_dry_run_and_repeat_are_consistent(self):
        self.write("work/run/child/log.txt", b"original")
        child = self.manifest("work/run/child/evidence-manifest.json", {"log.txt": sha256(b"original")})
        parent = self.manifest("work/run/evidence-manifest.json",
                               {"child/evidence-manifest.json": sha256(child.read_bytes())})
        self.commit()
        originals = {p: p.read_bytes() for p in (child, parent)}
        self.normalize("work/run/child/log.txt")
        dry = self.run_refresh()
        self.assertEqual(dry["counts"]["manifests_changed"], 2)
        for path, raw in originals.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertFalse((self.originals / "work/run/evidence-manifest.json").exists())
        applied = self.run_refresh(apply=True)
        self.assertEqual(dry["changed_manifests"], applied["changed_manifests"])
        self.assertEqual(json.loads(parent.read_bytes())["child/evidence-manifest.json"], sha256(child.read_bytes()))
        for path, raw in originals.items():
            self.assertEqual((self.originals / path.relative_to(self.root)).read_bytes(), raw)
        repeated = self.run_refresh(apply=True)
        self.assertEqual(repeated["changed_manifests"], [])

    def test_invalid_control_and_unreported_modification_are_not_resealed(self):
        self.write("work/run/control.txt", b"original")
        self.write("work/run/other.txt", b"other")
        path = self.manifest("work/run/evidence-manifest.json",
                             {"control.txt": "0" * 64, "other.txt": sha256(b"other")})
        self.commit()
        self.normalize("work/run/control.txt")
        self.write("work/run/other.txt", b"unrelated user edit")
        before = path.read_bytes()
        result = self.run_refresh(apply=True)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(result["counts"]["original_mismatch"], 1)
        self.assertEqual(result["counts"]["unverified_transformation"], 1)

    def test_report_hashes_are_not_a_substitute_for_original_byte_witness(self):
        self.write("work/run/log.txt", b"original")
        path = self.manifest("work/run/evidence-manifest.json", {"log.txt": sha256(b"original")})
        self.commit()
        self.normalize("work/run/log.txt")
        (self.originals / "work/run/log.txt").write_bytes(b"not the original")
        before = path.read_bytes()
        result = self.run_refresh(apply=True)
        self.assertEqual(result["counts"]["original_mismatch"], 1)
        self.assertEqual(path.read_bytes(), before)

    def test_head_fallback_and_existing_manifest_backup_preserved(self):
        self.write("work/run/log.txt", b"original")
        path = self.manifest("work/run/evidence-manifest.json", {"log.txt": sha256(b"original")})
        self.commit()
        self.normalize("work/run/log.txt", backup=False)
        backup = self.originals / "work/run/evidence-manifest.json"
        backup.parent.mkdir(parents=True)
        original = path.read_bytes()
        backup.write_bytes(original)
        result = self.run_refresh(apply=True)
        self.assertEqual(result["counts"]["entries_refreshed"], 1)
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(json.loads(path.read_bytes())["log.txt"], sha256(b"public bytes\n"))

    def test_hash_named_sources_are_flagged_without_digest_or_filename_rewrite(self):
        old = sha256(b"original")
        name = "work/run/" + old + "-source.py"
        self.write(name, b"original")
        path = self.manifest("work/run/evidence-manifest.json", {Path(name).name: old})
        self.commit()
        self.normalize(name)
        before = path.read_bytes()
        result = self.run_refresh(apply=True)
        self.assertEqual(result["counts"]["content_addressed_source"], 1)
        self.assertEqual(result["counts"]["content_addressed_entry"], 1)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue((self.root / name).is_file())

    def test_source_identifier_opt_in_refreshes_adapter_seal_not_observations(self):
        old = sha256(b"original")
        name = "work/run/adapters/" + old + "-common.py"
        self.write(name, b"original")
        path = self.manifest("work/run/evidence-manifest.json", {"adapters/" + Path(name).name: old})
        observation = self.manifest("work/run/observations.json", {"code_version": old, "request_size": 42})
        self.commit()
        unchanged = observation.read_bytes()
        self.normalize(name)
        result = self.run_refresh(apply=True, original_source_identifiers=True)
        self.assertEqual(result["counts"]["entries_refreshed"], 1)
        self.assertNotIn("content_addressed_source", result["counts"])
        self.assertEqual(result["source_name_identity_convention"]["names"], [name])
        self.assertEqual(json.loads(path.read_bytes())["adapters/" + Path(name).name], sha256(b"public bytes\n"))
        self.assertEqual(observation.read_bytes(), unchanged)
        self.assertTrue((self.root / name).exists())
        self.assertEqual(self.run_refresh(original_source_identifiers=True)["changed_manifests"], [])

    def test_source_identifier_opt_in_never_reseals_store_blobs_or_records(self):
        old = sha256(b"original")
        entries = {}
        for category in ("blobs", "records"):
            entry = "adapters/store/" + category + "/" + old + "-fake.py"
            self.write("work/run/" + entry, b"original")
            entries[entry] = old
        path = self.manifest("work/run/evidence-manifest.json", entries)
        self.commit()
        for entry in entries:
            self.normalize("work/run/" + entry)
        before = path.read_bytes()
        result = self.run_refresh(apply=True, original_source_identifiers=True)
        self.assertEqual(result["counts"]["content_addressed_entry"], 2)
        self.assertEqual(path.read_bytes(), before)

    def test_source_identifier_opt_in_still_requires_report_and_original_witness(self):
        old = sha256(b"original")
        name = "work/run/adapters/" + old + "-common.py"
        self.write(name, b"original")
        path = self.manifest("work/run/evidence-manifest.json", {"adapters/" + Path(name).name: old})
        self.commit()
        self.normalize(name)
        (self.originals / name).write_bytes(b"not original")
        before = path.read_bytes()
        result = self.run_refresh(apply=True, original_source_identifiers=True)
        self.assertEqual(result["counts"]["original_mismatch"], 1)
        self.assertEqual(path.read_bytes(), before)

    def test_source_history_names_use_same_opt_in_convention(self):
        old = sha256(b"original")
        name = "work/run/adapter-source-history/" + old + "-common.py"
        self.write(name, b"original")
        self.commit()
        self.normalize(name)
        result = self.run_refresh(original_source_identifiers=True)
        self.assertEqual(result["source_name_identity_convention"]["names"], [name])
        self.assertNotIn("content_addressed_source", result["counts"])

    def test_unsafe_ambiguous_and_missing_entries_are_preserved(self):
        self.write("work/run/file.txt", b"original")
        self.write("file.txt", b"original")
        (self.root / "work/run/link.txt").symlink_to(self.root.parent / "outside.txt")
        (self.root.parent / "outside.txt").write_bytes(b"original")
        path = self.manifest("work/run/evidence-manifest.json", {
            "../outside.txt": sha256(b"original"), "/outside.txt": sha256(b"original"),
            "link.txt": sha256(b"original"), "file.txt": sha256(b"original"),
            "missing.txt": sha256(b"original")})
        self.commit()
        before = path.read_bytes()
        result = self.run_refresh(apply=True)
        self.assertEqual(result["counts"]["unsafe_entry"], 3)
        self.assertEqual(result["counts"]["ambiguous_entry"], 1)
        self.assertEqual(result["counts"]["missing_entry"], 1)
        self.assertEqual(path.read_bytes(), before)

    def test_unknown_metadata_duplicate_keys_and_untracked_manifests_untouched(self):
        self.write("work/run/log.txt", b"original")
        metadata = self.manifest("work/run/evidence-manifest.json",
                                 {"code_version": {"sha256": sha256(b"original")}})
        duplicate = self.write("work/dup/evidence-manifest.json", b'{"a":"x","a":"y"}')
        self.commit()
        untracked = self.manifest("work/untracked/evidence-manifest.json", {})
        before = {p: p.read_bytes() for p in (metadata, duplicate, untracked)}
        self.normalize("work/run/log.txt")
        result = self.run_refresh(apply=True)
        self.assertEqual(result["counts"]["unsupported_manifest"], 2)
        self.assertEqual(result["counts"]["manifests_scanned"], 2)
        for path, raw in before.items():
            self.assertEqual(path.read_bytes(), raw)

    def test_current_bytes_must_match_applied_report(self):
        self.write("work/run/log.txt", b"original")
        self.manifest("work/run/evidence-manifest.json", {"log.txt": sha256(b"original")})
        self.commit()
        self.normalize("work/run/log.txt")
        self.write("work/run/log.txt", b"later unrelated edit")
        result = self.run_refresh(apply=True)
        self.assertEqual(result["counts"]["unverified_transformation"], 1)
        self.assertEqual(result["changed_manifests"], [])

    def test_private_backups_cannot_be_inside_repo(self):
        self.originals = self.root / "private"
        with self.assertRaises(EvidenceError):
            self.run_refresh()

    def test_explicit_historical_snapshot_is_preserved_in_full(self):
        self.write("work/run/log.txt", b"original")
        old = sha256(b"original")
        current = self.manifest("work/run/evidence-manifest.json", {"log.txt": old})
        name = "work/prior/evidence-manifest.json"
        prior = self.manifest(name, [{"path": "work/run/log.txt", "sha256": old}])
        self.commit()
        before = prior.read_bytes()
        self.normalize("work/run/log.txt")
        result = self.run_refresh(apply=True, historical_manifests=[name])
        self.assertEqual(result["counts"]["historical_manifest_preserved"], 1)
        self.assertEqual(prior.read_bytes(), before)
        self.assertEqual(json.loads(current.read_bytes())["log.txt"], sha256(b"public bytes\n"))

    def test_unrelated_child_manifest_edit_is_not_blessed_by_parent(self):
        self.write("work/run/child/log.txt", b"original")
        child = self.manifest("work/run/child/evidence-manifest.json", {"log.txt": sha256(b"original")})
        parent = self.manifest("work/run/evidence-manifest.json",
                               {"child/evidence-manifest.json": sha256(child.read_bytes())})
        self.commit()
        child.write_bytes(child.read_bytes() + b"\n")
        before = {p: p.read_bytes() for p in (child, parent)}
        self.normalize("work/run/child/log.txt")
        result = self.run_refresh(apply=True)
        self.assertEqual(result["changed_manifests"], [])
        self.assertEqual(result["counts"]["unverified_manifest_bytes"], 1)
        for path, raw in before.items():
            self.assertEqual(path.read_bytes(), raw)

    def snapshot_fixture(self):
        store = "work/fixture/store"
        controls = "work/fixture/snapshot-controls.json"
        public_map = "work/fixture/public-object-map.json"
        def blob(raw):
            key = sha256(raw)
            self.write(store + "/blobs/" + key, raw)
            return key
        private, keep, extra = blob(b"original"), blob(b"keep"), blob(b"extra")
        def record(base, changed, deleted, files):
            raw = json.dumps({"base": base, "changed": changed, "deleted": deleted,
                              "format": "canonical-delta-v1", "tree_sha256": tree_identity(files)}, sort_keys=True).encode()
            key = sha256(raw)
            self.write(store + "/records/" + key, raw)
            return key
        initial = {"ReleaseProcess.md": private, "keep.txt": keep}
        second = {"ReleaseProcess.md": private, "extra.txt": extra}
        base = record(None, initial, [], initial)
        child = record(base, {"extra.txt": extra}, ["keep.txt"], second)
        grandchild = record(child, {}, [], second)
        rows = []
        for i, (key, files) in enumerate(((base, initial), (child, second), (grandchild, second))):
            source = "work/source/" + str(i)
            for name, value in files.items():
                self.write(source + "/" + name, (self.root / store / "blobs" / value).read_bytes())
            rows.append({"source": source, "snapshot_id": key, "files": files,
                         "candidate_identity": tree_identity(files)})
        self.manifest(controls, {"store": store, "records": rows, "pass": True,
                                 "compact_store_bytes": 12345, "snapshots": 3})
        self.commit()
        self.normalize(store + "/blobs/" + private)
        for row in rows:
            self.normalize(row["source"] + "/ReleaseProcess.md")
        self.report.write_text(json.dumps({"applied": True, "files": self.rows}))
        return store, controls, public_map, private

    def test_snapshot_readdress_is_transitive_witnessed_and_idempotent(self):
        store, controls, public_map, private = self.snapshot_fixture()
        before = {p: p.read_bytes() for p in (self.root / store).rglob("*") if p.is_file()}
        control_before = json.loads((self.root / controls).read_bytes())
        dry = repair(self.root, self.originals, self.report, store, controls, public_map)
        self.assertEqual(dry["objects_readdressed"], {"blobs": 1, "records": 3, "trees": 2})
        for path, raw in before.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertFalse((self.root / public_map).exists())
        result = repair(self.root, self.originals, self.report, store, controls, public_map, apply=True)
        self.assertEqual(result["mapping"], dry["mapping"])
        self.assertEqual(result["replay_rows_changed"], 3)
        mapping_bytes = (self.root / public_map).read_bytes()
        self.assertNotIn(str(self.root).encode(), mapping_bytes)
        for category in ("blobs", "records"):
            for old, new in result["mapping"][category].items():
                self.assertFalse((self.root / store / category / old).exists())
                self.assertEqual(sha256((self.root / store / category / new).read_bytes()), new)
                self.assertEqual(sha256((self.originals / store / category / old).read_bytes()), old)
        control_after = json.loads((self.root / controls).read_bytes())
        self.assertEqual({k: v for k, v in control_before.items() if k != "records"},
                         {k: v for k, v in control_after.items() if k != "records"})
        repeated = repair(self.root, self.originals, self.report, store, controls, public_map, apply=True)
        self.assertEqual(repeated["objects_readdressed"], {"blobs": 0, "records": 0, "trees": 0})
        self.assertEqual((self.root / public_map).read_bytes(), mapping_bytes)
        # The seal helper recognizes the moved normalization target without
        # treating an absent corrupt alias as an unresolved content address.
        refreshed = self.run_refresh(original_source_identifiers=True)
        self.assertEqual(refreshed["counts"]["readdressed_object"], 1)
        self.assertNotIn("content_addressed_source", refreshed["counts"])

    def test_snapshot_readdress_rejects_unwitnessed_blob_without_writes(self):
        store, controls, public_map, private = self.snapshot_fixture()
        self.rows[0]["public_sha256"] = "0" * 64
        self.report.write_text(json.dumps({"applied": True, "files": self.rows}))
        before = {p: p.read_bytes() for p in (self.root / "work").rglob("*") if p.is_file()}
        with self.assertRaises(EvidenceError):
            repair(self.root, self.originals, self.report, store, controls, public_map, apply=True)
        for path, raw in before.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertFalse((self.root / public_map).exists())

    def test_snapshot_readdress_rejects_tree_corruption_and_unsafe_names(self):
        blob = sha256(b"original")
        for changed, tree in (({"safe.txt": blob}, "0" * 64), ({"../escape": blob}, "0" * 64)):
            raw = json.dumps({"base": None, "changed": changed, "deleted": [],
                              "format": "canonical-delta-v1", "tree_sha256": tree}, sort_keys=True).encode()
            with self.assertRaises(EvidenceError):
                object_graph({blob: b"original"}, {sha256(raw): raw}, {})

    def test_snapshot_readdress_rejects_source_mismatch_without_writes(self):
        store, controls, public_map, private = self.snapshot_fixture()
        self.write("work/source/0/keep.txt", b"unrelated edit")
        with self.assertRaises(EvidenceError):
            repair(self.root, self.originals, self.report, store, controls, public_map, apply=True)
        self.assertTrue((self.root / store / "blobs" / private).exists())
        self.assertFalse((self.root / public_map).exists())


if __name__ == "__main__":
    unittest.main()
