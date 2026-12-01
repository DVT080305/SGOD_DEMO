"""Verify format conversion preserves content and supports existing pipeline checks."""
from pathlib import Path
import gzip
import importlib.util
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from sgod.preprocessing.interim import convert_dataset, file_sha256, verify_saved_manifest
from test_interim_conversion import fixture

spec = importlib.util.spec_from_file_location(
    "sgod_decompress_interim", ROOT / "scripts/decompress_interim.py"
)
converter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(converter)

class CSVDecompressionTests(unittest.TestCase):
    def test_plain_csv_matches_gzip_and_existing_verifier(self):
        root, plan_path, _ = fixture()
        original = convert_dataset(root, plan_path, run_id="plain_fixture")
        path = root / "data/manifests/plain_fixture.json"
        original_bytes = path.read_bytes()
        converted = converter.decompress_dataset(root, path)
        self.assertEqual(converted["verification"]["verified_frames"], 6)
        self.assertTrue(converted["format_conversion"]["gzip_originals_retained"])
        for before, after in zip(original["recordings"], converted["recordings"]):
            source, target = root / before["path"], root / after["path"]
            self.assertEqual(file_sha256(source), before["sha256"])
            with gzip.open(source, "rb") as handle:
                self.assertEqual(handle.read(), target.read_bytes())
            self.assertEqual(file_sha256(target), after["sha256"])
            self.assertTrue(target.name.endswith(".csv"))
            self.assertEqual(before["class_counts"], after["class_counts"])
        self.assertEqual(
            json.loads((root / "data/interim/plain_fixture/manifest.json").read_text()),
            converted,
        )
        backup = root / converted["format_conversion"]["original_manifest_backup"]
        self.assertEqual(backup.read_bytes(), original_bytes)
        self.assertEqual(verify_saved_manifest(root, path)["verified_frames"], 6)

    def test_existing_different_csv_is_never_overwritten(self):
        root, plan_path, _ = fixture()
        manifest = convert_dataset(root, plan_path, run_id="conflicting_csv")
        path = root / "data/manifests/conflicting_csv.json"
        previous = path.read_bytes()
        target = (root / manifest["recordings"][0]["path"]).with_suffix("")
        target.write_bytes(b"unrelated existing data\n")
        with self.assertRaisesRegex(ValueError, "differs from gzip"):
            converter.decompress_dataset(root, path)
        self.assertEqual(target.read_bytes(), b"unrelated existing data\n")
        self.assertEqual(path.read_bytes(), previous)

    def test_modified_gzip_is_rejected_before_csv_creation(self):
        root, plan_path, _ = fixture()
        manifest = convert_dataset(root, plan_path, run_id="changed_gzip")
        path = root / "data/manifests/changed_gzip.json"
        previous = path.read_bytes()
        source = root / manifest["recordings"][0]["path"]
        with source.open("ab") as handle:
            handle.write(b"tampered")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            converter.decompress_dataset(root, path)
        self.assertFalse(source.with_suffix("").exists())
        self.assertEqual(path.read_bytes(), previous)

if __name__ == "__main__":
    unittest.main()
