"""Synthetic tests for conversion, provenance, exclusions and independent verification."""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sgod.preprocessing.interim import (
    HEADER, LABELS, convert_dataset, file_sha256, verify_dataset, verify_saved_manifest,
)
from sgod.preprocessing.raw_can import class_label, parse_frame

def json_write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")

def region(recording_id, filename, source_class, start, end, first, last, normal, attack):
    return {
        "recording_id": recording_id, "filename": filename,
        "attack_class_id_if_flag_T": source_class,
        "start_line_1based": start, "end_line_1based_inclusive": end,
        "first_timestamp": first, "last_timestamp": last,
        "normal_frames": normal, "attack_frames": attack,
        "frame_count": end - start + 1,
    }

def fixture():
    root = Path(tempfile.mkdtemp(prefix="sgod_interim_test_")).resolve()
    for relative in ("data/raw", "data/interim", "data/manifests", "reports/data_quality", "scripts"):
        (root / relative).mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/audit_raw_data.py", root / "scripts/audit_raw_data.py")
    sources = {
        "DoS_dataset.csv": (
            "1.0,0316,2,AA,00,R\n"
            "1.1,0000,0,T\n"
            "5.0,0010,1,FF,R\n"
        ),
        "Fuzzy_dataset.csv": (
            "2.0,0101,1,01,T\n"
            "2.1,02b0,5,ff,7f,00,05,49,R\n"
            "5.0,0010,1,FF,R\n"
        ),
        "normal_run_data.txt": (
            "Timestamp: 10.0 ID: 0350 000 DLC: 2 05 28\n"
            "Timestamp: 10.1\n"
        ),
    }
    for filename, text in sources.items():
        (root / "data/raw" / filename).write_bytes(text.encode())
    hashes = {filename: file_sha256(root / "data/raw" / filename) for filename in sources}
    audit = {"files": [
        {"filename": filename, "sha256": hashes[filename], "physical_lines": len(text.splitlines())}
        for filename, text in sources.items()
    ]}
    audit_path = root / "reports/data_quality/audit.json"
    json_write(audit_path, audit)
    dos = region("dos_primary", "DoS_dataset.csv", 1, 1, 2, 1.0, 1.1, 1, 1)
    shared = region("shared_normal", "DoS_dataset.csv", 1, 3, 3, 5.0, 5.0, 1, 0)
    fuzzy = region("fuzzy_primary", "Fuzzy_dataset.csv", 2, 1, 2, 2.0, 2.1, 1, 1)
    alias = region("fuzzy_duplicate", "Fuzzy_dataset.csv", 2, 3, 3, 5.0, 5.0, 1, 0)
    normal = region("normal_primary", "normal_run_data.txt", 0, 1, 1, 10.0, 10.0, 1, 0)
    plan = {
        "status": "verified_plan_only_not_applied",
        "raw_audit_summary": str(audit_path), "raw_audit_sha256": file_sha256(audit_path),
        "raw_file_sha256": hashes, "label_mapping": LABELS,
        "keep_regions": [dos, shared, fuzzy, normal],
        "duplicate_recording_groups": [{
            "all_rows_byte_identical_including_flags": True,
            "canonical_recording_id": shared["recording_id"],
            "regions": [shared, alias],
        }],
        "exclude_from_derived_data_only": {
            "redundant_recording_ids": [alias["recording_id"]],
            "invalid_raw_rows": [{"filename": "normal_run_data.txt", "line_1based": 2}],
        },
        "expected_counts": {
            "valid_raw_frames_including_duplicates": 7, "redundant_normal_copies": 1,
            "invalid_physical_lines": 1, "retained_frames": 6,
            "retained_class_counts": {"Normal": 4, "DoS": 1, "Fuzzy": 1, "Gear": 0, "RPM": 0},
            "all_attack_frames_preserved": True,
        },
    }
    plan_path = root / "data/manifests/plan.json"
    json_write(plan_path, plan)
    return root, plan_path, plan

class ParserTests(unittest.TestCase):
    def test_variable_dlc_and_padding(self):
        frame = parse_frame("1.0,02b0,2,FF,7f,T")
        self.assertEqual(frame[1:], (688, 2, (255, 127, 0, 0, 0, 0, 0, 0), "T"))
        self.assertEqual(parse_frame("1.0,0000,0,R")[3], (0,) * 8)
        self.assertEqual(parse_frame("1.0,02b0,2,FF,7f,,,,,,,R")[3], frame[3])

    def test_normal_format_and_labels(self):
        self.assertEqual(parse_frame("Timestamp: 10.0 ID: 0350 000 DLC: 2 05 28", normal=True)[1], 848)
        for source in (1, 2, 3, 4):
            self.assertEqual(class_label("R", source), 0)
            self.assertEqual(class_label("T", source), source)
        with self.assertRaises(ValueError):
            class_label("T", 0)

    def test_reject_malformed_records(self):
        for row in ("nan,0000,0,R", "1.0,0000,9,R", "1.0,0000,1,R",
                    "1.0,0000,1,gg,T", "1.0,0000,0,X", "1.0,0000,0,00,R"):
            with self.subTest(row=row), self.assertRaises(ValueError):
                parse_frame(row)

class ConversionTests(unittest.TestCase):
    def test_end_to_end_counts_values_and_provenance(self):
        root, plan_path, plan = fixture()
        manifest = convert_dataset(root, plan_path, run_id="fixture_run")
        self.assertEqual(manifest["status"], "verified")
        self.assertEqual(manifest["verification"]["verified_frames"], 6)
        self.assertEqual(manifest["verification"]["verified_class_counts"], plan["expected_counts"]["retained_class_counts"])
        self.assertEqual(len(manifest["recordings"]), 4)
        path = root / manifest["recordings"][0]["path"]
        with gzip.open(path, "rt", newline="") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(rows[0], HEADER)
        self.assertEqual(rows[1][1:11], ["790", "2", "170", "0", "0", "0", "0", "0", "0", "0"])
        self.assertEqual(rows[1][11:], ["R", "0", "DoS_dataset.csv", "1", "dos_primary"])
        self.assertEqual(rows[2][11:13], ["T", "1"])
        result = verify_saved_manifest(root, root / "data/manifests/fixture_run.json")
        self.assertEqual(result["verified_frames"], 6)
        for name, expected in plan["raw_file_sha256"].items():
            self.assertEqual(file_sha256(root / "data/raw" / name), expected)

    def test_changed_raw_rejected_before_creating_dataset(self):
        root, plan_path, _ = fixture()
        with (root / "data/raw/DoS_dataset.csv").open("ab") as handle:
            handle.write(b"unexpected")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            convert_dataset(root, plan_path, run_id="changed_raw")
        self.assertFalse((root / "data/interim/changed_raw").exists())

    def test_overlapping_plan_rejected(self):
        root, plan_path, plan = fixture()
        plan["keep_regions"][0]["end_line_1based_inclusive"] = 3
        plan["keep_regions"][0]["frame_count"] = 3
        plan["keep_regions"][0]["normal_frames"] = 2
        json_write(plan_path, plan)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            convert_dataset(root, plan_path, run_id="bad_plan")
        self.assertFalse((root / "data/interim/bad_plan").exists())

    def test_existing_run_is_preserved(self):
        root, plan_path, _ = fixture()
        target = root / "data/interim/existing"
        target.mkdir()
        marker = target / "keep.txt"
        marker.write_text("preserve me")
        with self.assertRaises(FileExistsError):
            convert_dataset(root, plan_path, run_id="existing")
        self.assertEqual(marker.read_text(), "preserve me")

    def test_row_provenance_corruption_detected_even_with_updated_file_hash(self):
        root, plan_path, plan = fixture()
        manifest = convert_dataset(root, plan_path, run_id="tamper_fixture")
        output = manifest["recordings"][0]
        path = root / output["path"]
        with gzip.open(path, "rt", newline="") as handle:
            rows = list(csv.reader(handle))
        rows[1][14] = "999"
        with gzip.open(path, "wt", newline="") as handle:
            csv.writer(handle, lineterminator="\n").writerows(rows)
        output["sha256"] = file_sha256(path)
        with self.assertRaisesRegex(ValueError, "differs from raw"):
            verify_dataset(root, manifest, plan)

if __name__ == "__main__":
    unittest.main()
