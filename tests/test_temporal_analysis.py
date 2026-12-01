"""Tests for temporal analysis, safe boundaries and read-only dataset handling."""
from pathlib import Path
import csv
import importlib.util
import json
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from sgod.preprocessing.interim import HEADER, LABELS, file_sha256

spec = importlib.util.spec_from_file_location(
    "sgod_temporal_analysis", ROOT / "scripts/analyze_temporal_distribution.py"
)
analyzer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analyzer)

def example(class_id=1, offset=0.0):
    t = np.arange(1001, dtype=np.float64) / 10 + offset
    y = np.zeros(len(t), dtype=np.int64)
    if class_id:
        local = t - offset
        for left, right in ((10, 12), (30, 32), (68, 72), (84, 86), (95, 97)):
            y[(local >= left) & (local <= right)] = class_id
    row = {
        "recording_id": f"rec_{class_id}", "source_file": f"raw_{class_id}.csv",
        "source_start_line_1based": 1, "source_end_line_1based_inclusive": len(t),
        "frame_count": len(t), "class_counts": analyzer.counts(y).tolist(),
    }
    return t, y, row

class TemporalAnalysisTests(unittest.TestCase):
    def test_safe_pair_avoids_attack_clusters_and_preserves_attack_frames(self):
        t, y, row = example()
        before_t, before_y = t.copy(), y.copy()
        profile, bins, clusters, candidates = analyzer.analyze_arrays(
            row, t, y, bin_seconds=10, max_shift_fraction=0.20
        )
        naive = candidates["unadjusted_chronological_no_guard"]
        safe = candidates["proposed_normal_gap_boundaries_with_guard"]
        self.assertEqual(profile["inferred_attack_cluster_count"], 5)
        self.assertEqual(len(clusters), 5)
        self.assertEqual(naive["inferred_attack_clusters_crossing_retained_splits"], 2)
        self.assertEqual(safe["inferred_attack_clusters_crossing_retained_splits"], 0)
        self.assertEqual(safe["excluded_class_counts"]["DoS"], 0)
        self.assertGreater(safe["cut_timestamps"][1] - safe["cut_timestamps"][0], 2)
        self.assertEqual(sum(b["frame_count"] for b in bins), len(y))
        self.assertEqual(
            sum(s["frame_count"] for s in safe["splits"]) + safe["excluded_frame_count"], len(y)
        )
        self.assertTrue(np.array_equal(before_t, t))
        self.assertTrue(np.array_equal(before_y, y))

    def test_all_normal_recording_and_exact_source_line_boundaries(self):
        t, y, row = example(class_id=0)
        row["source_start_line_1based"] = 101
        row["source_end_line_1based_inclusive"] = 1101
        profile, _, clusters, candidates = analyzer.analyze_arrays(row, t, y)
        self.assertEqual(profile["inferred_attack_cluster_count"], 0)
        self.assertEqual(clusters, [])
        safe = candidates["proposed_normal_gap_boundaries_with_guard"]
        self.assertEqual(safe["cut_timestamps"], [70.0, 85.0])
        self.assertEqual(safe["splits"][0]["source_start_line_1based"], 101)
        self.assertEqual(safe["splits"][-1]["source_end_line_1based_inclusive"], 1101)
        self.assertEqual(safe["excluded_frame_count"], 40)

    def test_declared_maximum_shift_is_enforced(self):
        t, y, _ = example()
        clusters = analyzer.attack_clusters(t, y, 1.0)
        with self.assertRaisesRegex(ValueError, "maximum adjustment"):
            analyzer.choose_safe_cuts(t, clusters, (0.70, 0.85), 1.0, 0.001)

    def test_nonmonotonic_timestamps_and_wrong_class_counts_are_rejected(self):
        t, y, row = example()
        invalid_t = t.copy()
        invalid_t[1] = invalid_t[0]
        with self.assertRaisesRegex(ValueError, "increase"):
            analyzer.analyze_arrays(row, invalid_t, y, max_shift_fraction=0.20)
        wrong = dict(row)
        wrong["class_counts"] = [1001, 0, 0, 0, 0]
        with self.assertRaisesRegex(ValueError, "Class counts"):
            analyzer.analyze_arrays(wrong, t, y, max_shift_fraction=0.20)

    def test_full_analysis_writes_only_reports_and_reconciles_five_classes(self):
        root = Path(tempfile.mkdtemp(prefix="sgod_temporal_test_")).resolve()
        for rel in ("data/interim/test_run", "data/manifests", "reports/data_quality"):
            (root / rel).mkdir(parents=True)
        manifest = {
            "status": "verified", "label_mapping": LABELS, "recordings": [],
            "verification": {},
        }
        total = np.zeros(5, dtype=np.int64)
        for class_id in range(5):
            t, y, row = example(class_id=class_id, offset=class_id * 1000.0)
            path = root / "data/interim/test_run" / (row["recording_id"] + ".csv")
            with path.open("x", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow(HEADER)
                for index, (ts, label) in enumerate(zip(t, y), 1):
                    writer.writerow([
                        ts, 1, 8, *([0] * 8), "T" if label else "R", int(label),
                        row["source_file"], index, row["recording_id"],
                    ])
            row["path"] = path.relative_to(root).as_posix()
            row["sha256"] = file_sha256(path)
            manifest["recordings"].append(row)
            total += analyzer.counts(y)
        manifest["verification"] = {
            "verified_frames": int(total.sum()),
            "verified_class_counts": analyzer.named(total),
        }
        manifest_path = root / "data/manifests/input.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        original_manifest_hash = file_sha256(manifest_path)
        before_files = sorted(p.relative_to(root).as_posix() for p in (root / "data").rglob("*") if p.is_file())
        summary, proposal = analyzer.analyze_dataset(
            root, manifest_path, bin_seconds=10, max_shift_fraction=0.20
        )
        self.assertEqual(summary["analyzed_frames"], 5005)
        self.assertEqual(proposal["status"], "analysis_only_not_applied")
        self.assertTrue(all(v["all_five_classes_present"] for v in proposal["aggregate_counts"]["splits"].values()))
        self.assertEqual(proposal["aggregate_counts"]["inferred_attack_clusters_crossing_retained_splits"], 0)
        self.assertEqual(file_sha256(manifest_path), original_manifest_hash)
        self.assertEqual(
            sorted(p.relative_to(root).as_posix() for p in (root / "data").rglob("*") if p.is_file()),
            before_files,
        )
        for row in manifest["recordings"]:
            self.assertEqual(file_sha256(root / row["path"]), row["sha256"])
        self.assertEqual(len(list((root / "reports/data_quality").rglob("summary.json"))), 1)

if __name__ == "__main__":
    unittest.main()
