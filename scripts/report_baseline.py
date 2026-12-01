"""Export curves and per-class results from an accepted baseline run (no data/model reload)."""
from pathlib import Path
from datetime import datetime, timezone, timedelta
import argparse
import csv
import hashlib
import json
import sys
import numpy as np
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt

ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4*1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def export_report(root, run):
    root, run = Path(root).resolve(), Path(run).resolve()
    if not run.is_relative_to(root/"experiments"):
        raise ValueError("Run must be in the project's experiments directory")
    acceptance = read_json(run/"acceptance.json")
    if acceptance["status"] != "passed" or acceptance["mode"] != "full":
        raise ValueError("Expected an accepted full baseline run")
    config, provenance = read_json(run/"config.json"), read_json(run/"provenance.json")
    history, metrics = read_json(run/"history.json"), read_json(run/"validation_metrics.json")
    if metrics["split"] != "validation" or metrics["mode"] != "full":
        raise ValueError("Expected full Validation metrics")
    best_epoch = acceptance["best_epoch"]
    if best_epoch != max(history, key=lambda row: row["validation"]["macro_f1"])["epoch"]:
        raise ValueError("Best epoch does not match Macro F1 selection")
    if sha256(run/"best.pt") != metrics["checkpoint_sha256"]:
        raise ValueError("Best checkpoint changed since evaluation")
    source_unchanged = all(sha256(root/name) == digest
                           for name, digest in provenance["source_sha256"].items())
    if not source_unchanged:
        raise ValueError("Training source/configuration has changed since this run")
    names = provenance["class_names"]
    matrix = np.asarray(metrics["confusion_matrix"], dtype=np.int64)
    if matrix.sum() != provenance["validation_samples"]:
        raise ValueError("Validation sample count mismatch")
    # Recompute metrics independently from saved confusion counts.
    support, predicted = matrix.sum(1), matrix.sum(0)
    tp = matrix.diagonal()
    f1 = np.divide(2*tp, support+predicted, out=np.zeros(len(names)), where=support+predicted != 0)
    if not np.isclose(f1.mean(), metrics["macro_f1"], rtol=0, atol=1e-12):
        raise ValueError("Confusion matrix does not reproduce Macro F1")
    with (run/"history.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["epoch", "train_ce_loss", "validation_ce_loss", "train_objective_loss",
                         "validation_objective_loss", "train_accuracy", "validation_accuracy",
                         "train_macro_f1", "validation_macro_f1", "train_seconds", "validation_seconds"])
        for row in history:
            t, v = row["train"], row["validation"]
            writer.writerow([row["epoch"], t["loss"], v["loss"], t["objective_loss"], v["objective_loss"],
                             t["accuracy"], v["accuracy"], t["macro_f1"], v["macro_f1"],
                             t["elapsed_seconds"], v["elapsed_seconds"]])
    with (run/"per_class_metrics.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["class", "precision", "recall", "f1", "support"])
        for name in names:
            row = metrics["per_class"][name]
            writer.writerow([name, row["precision"], row["recall"], row["f1"], row["support"]])
    figure_dir = root/"reports/figures"/run.name
    figure_dir.mkdir(parents=True, exist_ok=True)
    epochs = [row["epoch"] for row in history]
    fig, axes = plt.subplots(1, 2, figsize=(11, 4), layout="constrained")
    for split, label in (("train", "Train (online)"), ("validation", "Validation")):
        axes[0].plot(epochs, [row[split]["loss"] for row in history], marker="o", label=label)
        axes[1].plot(epochs, [row[split]["macro_f1"]*100 for row in history], marker="o", label=label)
    axes[0].set(ylabel="Unweighted cross-entropy", title="Loss by epoch")
    axes[1].set(ylabel="Macro F1 (%)", title="Macro F1 by epoch")
    for ax in axes:
        ax.set_xlabel("Epoch")
        ax.set_xticks(epochs)
        ax.axvline(best_epoch, color="gray", linestyle="--", linewidth=1, label="Selected epoch")
        ax.grid(alpha=0.2)
        ax.legend(fontsize=8)
    fig.suptitle("CNN baseline: full Train / temporal Validation")
    fig.savefig(figure_dir/"learning_curves.png", dpi=180)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(7.5, 6), layout="constrained")
    normalized = matrix/support[:, None]*100
    color = ax.imshow(normalized, cmap="Blues", vmin=0, vmax=100)
    for i in range(len(names)):
        for j in range(len(names)):
            ax.text(j, i, f"{matrix[i,j]:,}\n{normalized[i,j]:.2f}%", ha="center", va="center",
                    color="white" if normalized[i,j] > 50 else "black", fontsize=9)
    ax.set_xticks(range(len(names)), names)
    ax.set_yticks(range(len(names)), names)
    ax.set(xlabel="Predicted class", ylabel="True class",
           title=f"Validation confusion matrix - selected epoch {best_epoch}")
    fig.colorbar(color, ax=ax, label="Percentage of true class (%)")
    fig.savefig(figure_dir/"validation_confusion_matrix.png", dpi=180)
    plt.close(fig)

    normal = names.index("Normal")
    binary_tp = int(matrix[1:, 1:].sum())
    binary_fn = int(matrix[1:, normal].sum())
    binary_fp = int(matrix[normal, 1:].sum())
    ranked = sorted([(int(matrix[i,j]), names[i], names[j])
                     for i in range(len(names)) for j in range(len(names)) if i != j], reverse=True)
    report = {
        "status": "passed", "stage": "phase2_cnn_baseline_full",
        "completed_at": datetime.now(timezone(timedelta(hours=7))).isoformat(),
        "run": run.relative_to(root).as_posix(), "device": provenance["device"],
        "train_sequences": provenance["train_samples"], "validation_sequences": metrics["samples"],
        "completed_epochs": len(history), "best_epoch": best_epoch,
        "stop_reason": "maximum_epochs" if len(history) == config["epochs"] else "early_stopping",
        "epoch_training_seconds_sum": sum(row["train"]["elapsed_seconds"] for row in history),
        "epoch_validation_seconds_sum": sum(row["validation"]["elapsed_seconds"] for row in history),
        "accuracy": metrics["accuracy"], "macro_precision": metrics["macro_precision"],
        "macro_recall": metrics["macro_recall"], "macro_f1": metrics["macro_f1"],
        "per_class": metrics["per_class"],
        "misclassified_sequences": int(matrix.sum()-tp.sum()),
        "largest_confusions": [{"count": count, "true": true, "predicted": pred}
                               for count, true, pred in ranked[:5] if count],
        "binary_any_attack": {
            "note": "Aggregate multiclass predictions: any attack versus Normal; includes wrong attack types as detected.",
            "true_positives": binary_tp, "false_negatives": binary_fn, "false_positives": binary_fp,
            "attack_recall": binary_tp/(binary_tp+binary_fn),
            "normal_false_positive_rate": binary_fp/int(support[normal])},
        "majority_normal_reference": {
            "accuracy": float(support[normal]/support.sum()),
            "macro_f1": float((2*support[normal]/(support.sum()+support[normal]))/len(names))},
        "checkpoint": (run/"best.pt").relative_to(root).as_posix(),
        "checkpoint_sha256": sha256(run/"best.pt"),
        "training_source_and_config_unchanged": source_unchanged,
        "phase1_manifest_unchanged": acceptance["phase1_manifest_unchanged"],
        "checkpoint_reload_reproduced_validation": acceptance["checkpoint_reload_reproduced_validation"],
        "test_arrays_read": False, "figure_directory": figure_dir.relative_to(root).as_posix(),
        "report_script_sha256": sha256(__file__),
        "matplotlib_version": matplotlib.__version__,
        "interpretation": "Single-seed temporal Validation on this dataset; model selection used Validation. "
                          "No claim of independent Test performance or deployment generalization. "
                          "Training metrics are measured online during optimization."}
    (run/"baseline_summary.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    (root/"reports/phase2_baseline_completion.json").write_text(
        json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, help="Accepted full run directory")
    args = parser.parse_args()
    run = Path(args.run)
    export_report(ROOT, run if run.is_absolute() else ROOT/run)
