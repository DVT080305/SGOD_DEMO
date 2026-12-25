"""Reject misleading phase-3 comparisons before producing any charts."""
from pathlib import Path
import importlib.util
import json
import tempfile
import unittest
spec = importlib.util.spec_from_file_location("phase3_report",Path(__file__).resolve().parents[1]/"scripts/report_phase3.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.old_root = report.ROOT
        self.addCleanup(setattr,report,"ROOT",self.old_root)
        report.ROOT = Path(self.temporary.name)
        self.results_path = report.ROOT/"results.json"

    def fixtures(self):
        labels = ("control_full","honest_full","honest_smoke","tamper_after_commit","replay",
                  "forged_signature","missing_commit","poison_before_commit")
        results = {}
        cfg = dict(seed=2026,batch_size=128,threads=2,rounds=10,local_epochs=1,learning_rate=.001,
                   weight_decay=.0001,initial_state_sha256="a",phase1_sha256="b",
                   client_sequence_counts={"1":1,"2":2,"3":3},schema_hash="c")
        for label in labels:
            directory = report.ROOT/"experiments"/label
            directory.mkdir(parents=True)
            (directory/"run.json").write_text(json.dumps(dict(config=cfg,source_sha256={"code":"same"})))
            (directory/"acceptance.json").write_text(json.dumps(dict(status="passed",image_id="same")))
            results[label] = directory.relative_to(report.ROOT).as_posix()
        self.results_path.write_text(json.dumps(results))

    def test_incomplete_attack_suite_is_rejected(self):
        self.results_path.write_text("{}")
        with self.assertRaisesRegex(ValueError,"all attack"):
            report.export(self.results_path)

    def test_different_training_budget_is_rejected(self):
        self.fixtures()
        path = report.ROOT/"experiments/honest_full/run.json"
        run = json.loads(path.read_text())
        run["config"]["rounds"] = 1
        path.write_text(json.dumps(run))
        with self.assertRaisesRegex(ValueError,"rounds"):
            report.export(self.results_path)

    def test_different_sources_are_rejected(self):
        self.fixtures()
        path = report.ROOT/"experiments/honest_full/run.json"
        run = json.loads(path.read_text())
        run["source_sha256"]["code"] = "changed"
        path.write_text(json.dumps(run))
        with self.assertRaisesRegex(ValueError,"identical frozen sources"):
            report.export(self.results_path)

    def test_different_image_is_rejected(self):
        self.fixtures()
        path = report.ROOT/"experiments/honest_full/acceptance.json"
        accepted = json.loads(path.read_text())
        accepted["image_id"] = "another"
        path.write_text(json.dumps(accepted))
        with self.assertRaisesRegex(ValueError,"identical training images"):
            report.export(self.results_path)
