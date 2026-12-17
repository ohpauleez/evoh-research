"""One-archive migration, immutable originals, witnessed catalog metadata and safe extraction."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from refresh_public_evidence import EvidenceError, sha256
from readdress_public_snapshots import object_graph, tree_identity
from repair_public_snapshot_archive import read_archive, repair_archive, store_objects, write_archive


class SnapshotArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root, self.originals, self.scratch = (base / name for name in ("repo", "originals", "scratch"))
        for path in (self.root, self.originals, self.scratch):
            path.mkdir()
        subprocess.check_call(["git", "init", "-q"], cwd=self.root)

    def write(self, name, raw):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def fixture(self):
        blob = sha256(b"original path")
        files = {"ReleaseProcess.md": blob}
        record = {"format": "canonical-delta-v1", "base": None, "changed": files,
                  "deleted": [], "tree_sha256": tree_identity(files)}
        base_raw = json.dumps(record, sort_keys=True).encode()
        base = sha256(base_raw)
        delta = {**record, "base": base, "changed": {}}
        delta_raw = json.dumps(delta, sort_keys=True).encode()
        original_files = {"store/blobs/" + blob: b"original path",
                          "store/records/" + base: base_raw,
                          "store/records/" + sha256(delta_raw): delta_raw}
        public_files = {**original_files, "store/blobs/" + blob: b"public path"}
        objects = store_objects(public_files)
        mapping, _, _ = object_graph(objects["blobs"], objects["records"], {blob: sha256(b"public path")})
        self.map_name = "work/public-object-map.json"
        self.write(self.map_name, json.dumps(mapping).encode())
        self.archive_name = "work/archives/selected.tar.gz"
        self.other_name = "work/archives/other.tar.gz"
        self.catalog_name = "work/archives/catalog.json"
        original_sets = {self.archive_name: original_files,
                         self.other_name: {"outcome.json": b'{"pass":true,"elapsed_s":12.5,"path":"original"}\n'}}
        public_sets = {self.archive_name: public_files,
                       self.other_name: {"outcome.json": b'{"pass":true,"elapsed_s":12.5,"path":"public"}\n'}}
        rows = []
        for i, (name, members) in enumerate(original_sets.items()):
            modes = {key: 0o644 for key in members}
            packed = self.scratch / (str(i) + "-original.tar.gz")
            write_archive(packed, members, modes)
            backup = self.originals / name
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(packed.read_bytes())
            self.write(name, packed.read_bytes())
            inventory = {key: sha256(raw) for key, raw in members.items()}
            rows.append({"id": str(i), "archive": name, "source_root": "historical/source",
                         "archive_sha256": sha256(packed.read_bytes()), "files": inventory,
                         "source_tree_sha256": tree_identity(inventory),
                         "observations": {"pass": True, "elapsed_s": 12.5, "request_size": 400}})
        self.write(self.catalog_name, (json.dumps({"archives": rows}, indent=2) + "\n").encode())
        subprocess.check_call(["git", "add", "."], cwd=self.root)
        subprocess.check_call(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                               "commit", "-qm", "fixture"], cwd=self.root)
        for i, (name, members) in enumerate(public_sets.items()):
            packed = self.scratch / (str(i) + "-public.tar.gz")
            write_archive(packed, members, {key: 0o644 for key in members})
            self.write(name, packed.read_bytes())
        return rows

    def repair(self, apply=False):
        return repair_archive(self.root, self.originals, self.scratch, self.archive_name,
                              self.catalog_name, self.map_name, apply=apply)

    def test_one_archive_readdress_catalog_witnesses_and_repeat(self):
        rows = self.fixture()
        other_before = (self.root / self.other_name).read_bytes()
        archive_before = (self.root / self.archive_name).read_bytes()
        catalog_before = (self.root / self.catalog_name).read_bytes()
        original_before = (self.originals / self.archive_name).read_bytes()
        dry = self.repair()
        self.assertTrue(dry["archive_repacked"])
        self.assertEqual(len(dry["catalog_rows_refreshed"]), 2)
        self.assertEqual((self.root / self.archive_name).read_bytes(), archive_before)
        self.assertEqual((self.root / self.catalog_name).read_bytes(), catalog_before)
        applied = self.repair(apply=True)
        self.assertEqual(applied["archive_public_sha256"], dry["archive_public_sha256"])
        self.assertEqual((self.root / self.other_name).read_bytes(), other_before)
        self.assertEqual((self.originals / self.archive_name).read_bytes(), original_before)
        catalog = json.loads((self.root / self.catalog_name).read_bytes())
        for old, row in zip(rows, catalog["archives"]):
            self.assertEqual(old["observations"], row["observations"])
            self.assertEqual(old["source_root"], row["source_root"])
            path = self.root / row["archive"]
            members, _ = read_archive(path)
            inventory = {key: sha256(raw) for key, raw in members.items()}
            self.assertEqual(row["archive_sha256"], sha256(path.read_bytes()))
            self.assertEqual(row["files"], inventory)
            self.assertEqual(row["source_tree_sha256"], tree_identity(inventory))
        objects = store_objects(read_archive(self.root / self.archive_name)[0])
        mapping, _, _ = object_graph(objects["blobs"], objects["records"], {})
        self.assertFalse(mapping["blobs"] or mapping["records"])
        self.assertFalse(self.repair(apply=True)["archive_repacked"])
        self.assertEqual(self.repair()["catalog_rows_refreshed"], [])

    def test_invalid_catalog_control_digest_is_not_blessed(self):
        self.fixture()
        catalog_path = self.root / self.catalog_name
        catalog = json.loads(catalog_path.read_bytes())
        catalog["archives"][1]["archive_sha256"] = "0" * 64
        catalog_path.write_text(json.dumps(catalog))
        before = (self.root / self.archive_name).read_bytes()
        with self.assertRaises(EvidenceError):
            self.repair(apply=True)
        self.assertEqual((self.root / self.archive_name).read_bytes(), before)
        self.assertEqual(json.loads(catalog_path.read_bytes())["archives"][1]["archive_sha256"], "0" * 64)

    def test_traversal_links_and_duplicate_members_rejected(self):
        for case in ("../escape", "/absolute", "a/../escape", "a//b", "symlink", "hardlink", "duplicate"):
            with self.subTest(case=case):
                path = self.scratch / (sha256(case.encode()) + ".tar.gz")
                destination = self.scratch / sha256(case.encode())
                destination.mkdir()
                with tarfile.open(path, "w:gz") as archive:
                    member = tarfile.TarInfo(case if case not in {"symlink", "hardlink", "duplicate"} else "safe")
                    if case in {"symlink", "hardlink"}:
                        member.type = tarfile.SYMTYPE if case == "symlink" else tarfile.LNKTYPE
                        member.linkname = "../escape"
                        archive.addfile(member)
                    else:
                        member.size = 1
                        archive.addfile(member, io.BytesIO(b"x"))
                        if case == "duplicate":
                            archive.addfile(member, io.BytesIO(b"x"))
                with self.assertRaises(EvidenceError):
                    read_archive(path, destination)
                self.assertFalse((self.scratch / "escape").exists())


if __name__ == "__main__":
    unittest.main()
