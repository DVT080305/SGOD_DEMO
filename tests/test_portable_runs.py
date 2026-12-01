"""Portable selection, integrity checks and fresh-clone workflow behavior."""
from pathlib import Path
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from sgod.utils.run_selection import publish_phase1, current_manifest, select_baseline, sha256

spec = importlib.util.spec_from_file_location("sgod_project_cli", ROOT/"scripts/project.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

class PortableRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)/"checkout with spaces"
        self.root.mkdir()
        for name in ("data/manifests","src/sgod/models","experiments"):
            (self.root/name).mkdir(parents=True)
        (self.root/"src/sgod/models/cnn_1d.py").write_text("model-v1")
        self.manifest = self.root/"data/manifests/new.json"
        self.manifest.write_text(json.dumps(dict(status="verified",run_id="new",artifact_files={})))
        publish_phase1(self.root,self.manifest)
        self.cfg = dict(phase1_pointer="data/manifests/phase1_current.json",
                        seed=2026,batch_size=128,learning_rate=.001,weight_decay=.0001)

    def baseline(self,name,**changes):
        d=self.root/"experiments"/name; d.mkdir()
        (d/"acceptance.json").write_text(json.dumps(dict(status="passed",mode="full")))
        (d/"config.json").write_text(json.dumps(dict(self.cfg,**changes)))
        pointer,_=current_manifest(self.root)
        (d/"provenance.json").write_text(json.dumps({
            "phase1_manifest_sha256":pointer["manifest_sha256"],
            "source_sha256":{"src/sgod/models/cnn_1d.py":sha256(self.root/"src/sgod/models/cnn_1d.py")}}))
        (d/"initial_weights.pt").write_bytes(b"fixture")
        return d

    def test_pointer_hash_and_relocation(self):
        relocated=Path(self.temp.name)/"different computer"
        shutil.copytree(self.root,relocated)
        p,m=current_manifest(relocated)
        self.assertEqual(m["run_id"],"new")
        self.assertFalse(Path(p["manifest"]).is_absolute())

    def test_corrupt_manifest_is_rejected(self):
        self.manifest.write_text(self.manifest.read_text()+" ")
        with self.assertRaisesRegex(ValueError,"integrity"):
            current_manifest(self.root)

    def test_unverified_data_cannot_be_published(self):
        self.manifest.write_text('{"status":"failed"}')
        with self.assertRaises(ValueError):
            publish_phase1(self.root,self.manifest)

    def test_incompatible_newer_baseline_is_skipped(self):
        self.baseline("baseline_full_001")
        self.baseline("baseline_full_002",seed=999)
        self.assertEqual(select_baseline(self.root,self.cfg),"experiments/baseline_full_001")

    def test_other_dataset_is_rejected(self):
        d=self.baseline("baseline_full_001")
        p=d/"provenance.json"; v=json.loads(p.read_text()); v["phase1_manifest_sha256"]="wrong"
        p.write_text(json.dumps(v))
        with self.assertRaises(ValueError):
            select_baseline(self.root,self.cfg)

    def test_changed_model_is_rejected(self):
        self.baseline("baseline_full_001")
        (self.root/"src/sgod/models/cnn_1d.py").write_text("model-v2")
        with self.assertRaises(ValueError):
            select_baseline(self.root,self.cfg)

    def test_missing_initial_weights_is_rejected(self):
        d=self.baseline("baseline_full_001"); (d/"initial_weights.pt").unlink()
        with self.assertRaises(ValueError):
            select_baseline(self.root,self.cfg)

    def test_fresh_clone_reports_exact_missing_raw_files(self):
        with patch.object(cli,"ROOT",self.root):
            with self.assertRaisesRegex(ValueError,"DoS_dataset.csv"):
                cli.prepare_data(force=True)

    def test_local_artifacts_missing_trigger_rebuild(self):
        self.manifest.write_text(json.dumps(dict(status="verified",run_id="new",
            artifact_files={"data/processed/new/X.npy":{"size_bytes":12}})))
        publish_phase1(self.root,self.manifest)
        raw=self.root/"data/raw"; raw.mkdir()
        for name in cli.RAW:
            (raw/name).write_text("fixture")
        with patch.object(cli,"ROOT",self.root),patch.object(cli,"script") as run:
            cli.prepare_data()
            self.assertEqual(run.call_args.args[0],"rebuild_phase1.py")
            self.assertIn("--skip-report",run.call_args.args)

    def test_prepare_only_never_trains_missing_baseline(self):
        with patch.object(cli,"ROOT",self.root), patch.object(cli,"prepare_data"), \
             patch.object(cli,"call"), patch.object(cli,"fl_config",return_value=self.cfg), \
             patch.object(cli,"script") as run, \
             patch.object(sys,"argv",["project.py","train","--prepare-only"]):
            with self.assertRaises(ValueError):
                cli.main()
            run.assert_not_called()

    def test_missing_baseline_trains_once_then_selects(self):
        with patch.object(cli,"ROOT",self.root),patch.object(cli,"fl_config",return_value=self.cfg):
            with patch.object(cli,"script",side_effect=lambda *a:self.baseline("baseline_full_001")) as run:
                self.assertEqual(cli.ensure_baseline(),"experiments/baseline_full_001")
                run.assert_called_once_with("train_baseline.py","--mode","full")

if __name__ == "__main__":
    unittest.main()
