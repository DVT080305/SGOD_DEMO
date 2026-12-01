"""CNN, metrics, manifest integrity, and synthetic end-to-end training checks."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
import numpy as np
import torch
from torch.nn import functional as F
from torch.utils.data import DataLoader, TensorDataset
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src"))
from sgod.models.cnn_1d import CANConv1D, CausalConv1d
from sgod.evaluation.metrics import ClassificationMetrics
from sgod.preprocessing.features import FEATURE_NAMES
from sgod.training.engine import run_epoch, seed_everything, class_weights
from sgod.training.baseline import (train_baseline, evaluate_checkpoint, load_checkpoint,
                                    sha256, write_json, read_json, same_state)


class CNNTests(unittest.TestCase):
    def setUp(self):
        seed_everything(2026)

    def test_shapes_and_reject_transposed_input(self):
        model = CANConv1D()
        logits = model(torch.randn(3, 64, 24))
        self.assertEqual(tuple(logits.shape), (3, 5))
        with self.assertRaises(ValueError):
            model(torch.randn(3, 24, 64))

    def test_causal_convolution_does_not_see_future(self):
        layer = CausalConv1d(3, 7, 5, dilation=2)
        x = torch.randn(2, 3, 40)
        changed = x.clone()
        changed[:, :, 17:] += 100
        self.assertTrue(torch.equal(layer(x)[:, :, :17], layer(changed)[:, :, :17]))
        self.assertEqual(layer(x).shape[-1], 40)

    def test_finite_gradient_and_optimizer_update(self):
        model = CANConv1D()
        optimizer = torch.optim.AdamW(model.parameters(), lr=0.001)
        initial = {k: v.clone() for k, v in model.state_dict().items()}
        loader = DataLoader(TensorDataset(torch.randn(8, 64, 24), torch.arange(8)%5), batch_size=5)
        result = run_epoch(model, loader, "cpu", class_weights([100, 20, 20, 10, 10]),
                           list("ABCDE"), optimizer)
        self.assertFalse(same_state(initial, model.state_dict()))
        self.assertGreater(result["max_gradient_norm_before_clipping"], 0)
        self.assertTrue(np.isfinite(result["objective_loss"]))
        self.assertEqual(result["samples"], 8)

    def test_weighted_loss_aggregates_sample_weights_across_batches(self):
        x = torch.tensor([[1., 2., 3., 4., 5.], [2., 1., 0., -1., -2.],
                          [3., 2., 1., 4., 5.]])
        y = torch.tensor([0, 1, 4])
        weights = torch.tensor([1., 2., 3., 4., 5.])
        loader = DataLoader(TensorDataset(x, y), batch_size=2)
        result = run_epoch(torch.nn.Identity(), loader, "cpu", weights, list("ABCDE"))
        ce = F.cross_entropy(x, y, reduction="none").double()
        expected = (ce*weights[y]).sum()/weights[y].sum()
        self.assertAlmostEqual(result["objective_loss"], float(expected), places=7)
        self.assertAlmostEqual(result["loss"], float(ce.mean()), places=7)

    def test_confusion_matrix_fixed_labels_and_zero_division(self):
        metrics = ClassificationMetrics(list("ABCDE"))
        metrics.update(np.array([0]*10 + [1]*10), np.array([0]*8+[1]*2+[0]+[1]*9))
        result = metrics.compute()
        self.assertEqual(result["accuracy"], 0.85)
        self.assertAlmostEqual(result["macro_f1"], (16/19+18/21)/5)
        self.assertEqual(result["per_class"]["C"]["f1"], 0.0)
        self.assertEqual(result["confusion_matrix"][0], [8, 2, 0, 0, 0])

    def test_weights_only_depend_on_positive_train_counts(self):
        weights = class_weights([100, 25, 25, 25, 25])
        self.assertAlmostEqual(float(weights.mean()), 1.0)
        self.assertAlmostEqual(float(weights[1]/weights[0]), 2.0)
        with self.assertRaises(ValueError):
            class_weights([10, 0])


class IntegrationTests(unittest.TestCase):
    def fixture(self, root):
        names = ["Normal", "DoS", "Fuzzy", "Gear", "RPM"]
        manifest = dict(status="verified", splits={}, artifact_files={})
        rng = np.random.default_rng(7)
        for split in ("train", "validation"):
            relative = f"data/processed/fixture/{split}"
            directory = root/relative
            directory.mkdir(parents=True)
            ends = np.arange(63, 1280, 64, dtype=np.int64)
            x = rng.normal(size=(1280, 24)).astype(np.float32)
            y = np.zeros(1280, dtype=np.int64)
            y[ends] = np.arange(len(ends))%5
            metadata = dict(scope=split, feature_names=list(FEATURE_NAMES), window_size=64,
                            sequence_count=len(ends), label_mapping={n:i for i,n in enumerate(names)},
                            sequence_class_counts={n:4 for n in names})
            for filename, data in (("X.npy", x), ("y.npy", y), ("sequence_ends.npy", ends)):
                np.save(directory/filename, data)
            write_json(directory/"dataset.json", metadata)
            manifest["splits"][split] = dict(metadata, path=relative)
            for p in directory.iterdir():
                manifest["artifact_files"][p.relative_to(root).as_posix()] = dict(
                    sha256=sha256(p), size_bytes=p.stat().st_size)
        # No Test split/files exist: any accidental Test access must fail.
        (root/"data/manifests").mkdir()
        write_json(root/"data/manifests/fixture.json", manifest)
        write_json(root/"data/manifests/current.json", dict(status="verified",
                   manifest="data/manifests/fixture.json",
                   manifest_sha256=sha256(root/"data/manifests/fixture.json")))
        cfg = dict(phase1_pointer="data/manifests/current.json", output_dir="experiments",
                   seed=2026, threads=2, device="cpu", batch_size=4, epochs=2, patience=1,
                   learning_rate=0.001, weight_decay=0.0001,
                   smoke_train_per_class=2, smoke_validation_per_class=1)
        path = root/"config.json"
        write_json(path, cfg)
        return path

    def test_smoke_reproducible_checkpoint_and_no_test_access(self):
        with tempfile.TemporaryDirectory(prefix="sgod_cnn_test_") as temporary:
            root = Path(temporary).resolve()
            config = self.fixture(root)
            original = sha256(root/"data/manifests/fixture.json")
            first = train_baseline(root, config)
            second = train_baseline(root, config)
            self.assertNotEqual(first, second)
            acceptance = read_json(first/"acceptance.json")
            self.assertEqual(acceptance["status"], "passed")
            self.assertFalse(acceptance["test_arrays_read"])
            self.assertEqual(acceptance["train_batches"], 3)
            model, checkpoint = load_checkpoint(first/"best.pt")
            other, _ = load_checkpoint(second/"best.pt")
            self.assertTrue(same_state(model.state_dict(), other.state_dict()))
            self.assertEqual(checkpoint["mode"], "smoke")
            self.assertEqual(sha256(root/"data/manifests/fixture.json"), original)
            a = evaluate_checkpoint(root, first/"best.pt")
            b = read_json(first/"validation_metrics.json")
            self.assertEqual(a["confusion_matrix"], b["confusion_matrix"])
            with self.assertRaisesRegex(ValueError, "do not evaluate Test"):
                evaluate_checkpoint(root, first/"best.pt", "test")

    def test_full_mode_uses_all_train_validation_samples(self):
        with tempfile.TemporaryDirectory(prefix="sgod_cnn_test_") as temporary:
            root = Path(temporary).resolve()
            config = self.fixture(root)
            directory = train_baseline(root, config, "full")
            provenance = read_json(directory/"provenance.json")
            self.assertEqual(provenance["train_samples"], 20)
            self.assertEqual(provenance["validation_samples"], 20)
            _, checkpoint = load_checkpoint(directory/"best.pt")
            self.assertIsNone(checkpoint["validation_indices"])

    def test_tampered_artifact_rejected_before_training(self):
        with tempfile.TemporaryDirectory(prefix="sgod_cnn_test_") as temporary:
            root = Path(temporary).resolve()
            config = self.fixture(root)
            with (root/"data/processed/fixture/train/X.npy").open("ab") as stream:
                stream.write(b"corrupt")
            with self.assertRaisesRegex(ValueError, "artifact mismatch"):
                train_baseline(root, config)
            self.assertFalse((root/"experiments").exists())


if __name__ == "__main__":
    unittest.main()
