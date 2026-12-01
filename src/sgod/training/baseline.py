"""Manifest-pinned CNN baseline. Smoke runs never read Test arrays."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import csv
import hashlib
import json
import platform
import torch
import numpy as np
from sgod.models.cnn_1d import CANConv1D
from sgod.preprocessing.dataset import CANSequenceDataset
from sgod.preprocessing.features import FEATURE_NAMES
from sgod.training.engine import (seed_everything, class_weights, stratified_indices,
                                  make_loader, run_epoch)


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4*1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False)+"\n",
                          encoding="utf-8")


def project_path(root, relative):
    root = Path(root).resolve()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("Project path must remain inside the project")
    return candidate


def load_manifest(root, reference, expected_hash):
    path = project_path(root, reference)
    if sha256(path) != expected_hash:
        raise ValueError("Phase 1 manifest SHA256 mismatch")
    manifest = read_json(path)
    if manifest["status"] != "verified":
        raise ValueError("Phase 1 has not been verified")
    return manifest


def load_split(root, manifest, split):
    info = manifest["splits"][split]
    directory = project_path(root, info["path"])
    for filename in ("X.npy", "y.npy", "sequence_ends.npy", "dataset.json"):
        path = directory / filename
        relative = path.relative_to(Path(root).resolve()).as_posix()
        artifact = manifest["artifact_files"][relative]
        if path.stat().st_size != artifact["size_bytes"] or sha256(path) != artifact["sha256"]:
            raise ValueError(f"Dataset artifact mismatch: {relative}")
    data = CANSequenceDataset(directory)
    for key in ("feature_names", "label_mapping", "window_size", "sequence_count",
                "sequence_class_counts", "scope"):
        if data.metadata[key] != info[key]:
            raise ValueError(f"Metadata mismatch: {key}")
    if (data.metadata["feature_names"] != list(FEATURE_NAMES) or
            data.window_size != 64 or len(data) != info["sequence_count"] or
            info["scope"] != split):
        raise ValueError("Unexpected phase 1 schema")
    mapping = data.metadata["label_mapping"]
    if mapping != {"Normal": 0, "DoS": 1, "Fuzzy": 2, "Gear": 3, "RPM": 4}:
        raise ValueError("Unexpected label mapping")
    names = sorted(mapping, key=mapping.get)
    labels = np.asarray(data.y[data.ends])
    if np.any((labels < 0) | (labels >= len(names))):
        raise ValueError("Invalid endpoint labels")
    counts = np.bincount(labels, minlength=len(names))
    if counts.tolist() != [info["sequence_class_counts"][name] for name in names]:
        raise ValueError("Sequence label counts mismatch")
    if data.X.dtype != np.float32 or data.y.dtype != np.int64:
        raise ValueError("Unexpected dataset dtype")
    return data, names, counts


def save_confusion(path, metrics, names):
    with Path(path).open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["true/predicted", *names])
        for name, row in zip(names, metrics["confusion_matrix"]):
            writer.writerow([name, *row])


def snapshot(model):
    return {key: value.detach().cpu().clone() for key, value in model.state_dict().items()}


def same_state(left, right):
    return left.keys() == right.keys() and all(torch.equal(left[k], right[k]) for k in left)


def load_checkpoint(path):
    checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    if checkpoint.get("schema_version") != 1:
        raise ValueError("Unsupported checkpoint schema")
    model = CANConv1D(**checkpoint["model_config"])
    model.load_state_dict(checkpoint["model_state_dict"], strict=True)
    return model, checkpoint


def evaluate_checkpoint(root, checkpoint_path, split="validation", output=None):
    if split not in ("validation", "test"):
        raise ValueError("Evaluation split must be validation or test")
    model, checkpoint = load_checkpoint(checkpoint_path)
    if checkpoint["mode"] == "smoke" and split == "test":
        raise ValueError("Smoke checkpoints are only for code validation; do not evaluate Test")
    cfg = checkpoint["config"]
    seed_everything(cfg["seed"], cfg["threads"])
    manifest = load_manifest(root, checkpoint["phase1_manifest"], checkpoint["phase1_sha256"])
    data, names, _ = load_split(root, manifest, split)
    if names != checkpoint["class_names"]:
        raise ValueError("Checkpoint label order mismatch")
    indices = checkpoint["validation_indices"] if split == "validation" else None
    indices = None if indices is None else np.array(indices, dtype=np.int64)
    loader = make_loader(data, cfg["batch_size"], False, cfg["seed"], indices)
    device = torch.device(cfg["device"])
    model.to(device)
    before = snapshot(model)
    result = run_epoch(model, loader, device,
                       torch.tensor(checkpoint["class_weights"]), names)
    if not same_state(before, snapshot(model)):
        raise AssertionError("Evaluation modified model weights")
    result.update(split=split, mode=checkpoint["mode"],
                  checkpoint_sha256=sha256(checkpoint_path),
                  phase1_manifest_sha256=checkpoint["phase1_sha256"],
                  evaluation_kept_weights_unchanged=True)
    if output is not None:
        write_json(output, result)
        save_confusion(Path(output).with_suffix(".csv"), result, names)
    return result


def train_baseline(root, config_path, mode="smoke"):
    root = Path(root).resolve()
    cfg = read_json(config_path)
    if mode not in ("smoke", "full"):
        raise ValueError("mode must be smoke or full")
    for key in ("batch_size", "threads", "epochs", "patience"):
        if not isinstance(cfg[key], int) or cfg[key] < 1:
            raise ValueError(f"{key} must be a positive integer")
    if cfg["learning_rate"] <= 0 or cfg["weight_decay"] < 0:
        raise ValueError("Invalid optimizer configuration")
    seed_everything(cfg["seed"], cfg["threads"])
    device = torch.device(cfg["device"])
    pointer = read_json(project_path(root, cfg["phase1_pointer"]))
    if pointer["status"] != "verified":
        raise ValueError("Current Phase 1 pointer is not verified")
    reference, digest = pointer["manifest"], pointer["manifest_sha256"]
    print("Verifying Train/Validation artifacts...", flush=True)
    manifest = load_manifest(root, reference, digest)
    train, names, counts = load_split(root, manifest, "train")
    validation, validation_names, _ = load_split(root, manifest, "validation")
    if names != validation_names:
        raise ValueError("Train/Validation class order mismatch")
    train_indices = validation_indices = None
    if mode == "smoke":
        train_indices = stratified_indices(train, cfg["smoke_train_per_class"], len(names), cfg["seed"])
        validation_indices = stratified_indices(validation, cfg["smoke_validation_per_class"],
                                               len(names), cfg["seed"]+1)
    run_id = "baseline_" + mode + "_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    directory = project_path(root, cfg["output_dir"]) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    write_json(directory/"config.json", dict(cfg, mode=mode))
    if train_indices is not None:
        np.save(directory/"train_indices.npy", train_indices)
        np.save(directory/"validation_indices.npy", validation_indices)
    model = CANConv1D().to(device)
    weights = class_weights(counts)
    optimizer = torch.optim.AdamW(model.parameters(), lr=cfg["learning_rate"],
                                  weight_decay=cfg["weight_decay"])
    initial = snapshot(model)
    torch.save(initial, directory/"initial_weights.pt")
    source_paths = [*root.glob("src/sgod/models/*.py"), *root.glob("src/sgod/training/*.py"),
                    *root.glob("src/sgod/evaluation/*.py"), root/"src/sgod/preprocessing/dataset.py",
                    root/"src/sgod/preprocessing/features.py", root/"scripts/train_baseline.py",
                    root/"scripts/evaluate_baseline.py", Path(config_path),
                    root/"requirements-training-lock.txt"]
    provenance = {
        "run_id": run_id, "mode": mode, "python_version": platform.python_version(),
        "torch_version": str(torch.__version__), "numpy_version": str(np.__version__),
        "device": str(device), "parameter_count": sum(p.numel() for p in model.parameters()),
        "phase1_manifest": reference, "phase1_manifest_sha256": digest,
        "feature_names": list(FEATURE_NAMES), "class_names": names,
        "train_sequence_counts_for_weights": counts.tolist(), "class_weights": weights.tolist(),
        "weight_rule": "inverse square root of full Train endpoint-label counts, mean normalized",
        "train_samples": len(train_indices) if train_indices is not None else len(train),
        "validation_samples": len(validation_indices) if validation_indices is not None else len(validation),
        "test_arrays_read": False,
        "source_sha256": {p.relative_to(root).as_posix(): sha256(p) for p in source_paths
                          if p.is_file() and p.is_relative_to(root)},
        "metric_scope": "stratified diagnostic subset; not a performance estimate" if mode == "smoke"
                        else "full temporal Validation; Test reserved for final evaluation"}
    write_json(directory/"provenance.json", provenance)
    train_loader = make_loader(train, cfg["batch_size"], True, cfg["seed"], train_indices)
    val_loader = make_loader(validation, cfg["batch_size"], False, cfg["seed"], validation_indices)
    history, best, stale = [], -1.0, 0
    for epoch in range(1, (1 if mode == "smoke" else cfg["epochs"])+1):
        train_metrics = run_epoch(model, train_loader, device, weights, names, optimizer)
        before_evaluation = snapshot(model)
        val_metrics = run_epoch(model, val_loader, device, weights, names)
        if not same_state(before_evaluation, snapshot(model)):
            raise AssertionError("Validation modified weights")
        history.append(dict(epoch=epoch, train=train_metrics, validation=val_metrics))
        checkpoint = {
            "schema_version": 1, "epoch": epoch, "mode": mode, "config": deepcopy(cfg),
            "model_config": model.config, "model_state_dict": snapshot(model),
            "optimizer_state_dict": optimizer.state_dict(),
            "validation_macro_f1": val_metrics["macro_f1"],
            "phase1_manifest": reference, "phase1_sha256": digest,
            "class_names": names, "class_weights": weights.tolist(),
            "validation_indices": None if validation_indices is None else validation_indices.tolist()}
        torch.save(checkpoint, directory/"last.pt")
        if val_metrics["macro_f1"] > best:
            best, stale = val_metrics["macro_f1"], 0
            torch.save(checkpoint, directory/"best.pt")
        else:
            stale += 1
        write_json(directory/"history.json", history)
        print(f"Epoch {epoch}: train={train_metrics['samples']} / {train_metrics['batches']} batches; "
              f"validation={val_metrics['samples']} / {val_metrics['batches']} batches; "
              f"macro F1={val_metrics['macro_f1']:.6f}", flush=True)
        if mode == "full" and stale >= cfg["patience"]:
            break
    changed = not same_state(initial, snapshot(model))
    if not changed:
        raise AssertionError("Optimizer did not update any model weight")
    # Evaluate the selected checkpoint after a fresh, strict, weights-only reload.
    reloaded = evaluate_checkpoint(root, directory/"best.pt", output=directory/"validation_metrics.json")
    best_epoch = max(history, key=lambda row: row["validation"]["macro_f1"])
    expected = best_epoch["validation"]
    if reloaded["confusion_matrix"] != expected["confusion_matrix"] or not np.isclose(
            reloaded["objective_loss"], expected["objective_loss"], rtol=1e-6, atol=1e-7):
        raise AssertionError("Checkpoint reload did not reproduce Validation")
    if sha256(project_path(root, reference)) != digest:
        raise AssertionError("Phase 1 manifest changed during training")
    acceptance = dict(status="passed", mode=mode, weights_updated=changed,
                      finite_loss_and_gradients=True, evaluation_kept_weights_unchanged=True,
                      checkpoint_reload_reproduced_validation=True, phase1_manifest_unchanged=True,
                      test_arrays_read=False, completed_epochs=len(history),
                      train_batches=sum(row["train"]["batches"] for row in history),
                      validation_batches_per_pass=reloaded["batches"],
                      validation_passes=len(history)+1,
                      best_epoch=best_epoch["epoch"])
    write_json(directory/"acceptance.json", acceptance)
    print(f"Run completed: {directory}", flush=True)
    return directory
