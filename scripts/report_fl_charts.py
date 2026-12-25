"""Create Validation plots from one accepted full FL run."""
from pathlib import Path
import argparse
import json
import numpy as np
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["Normal", "DoS", "Fuzzy", "Gear", "RPM"]

def read(path):
    return json.loads(path.read_text(encoding="utf-8"))

def export(run, root=ROOT):
    root, run = Path(root).resolve(), Path(run).resolve()
    if not run.is_relative_to(root/"experiments"):
        raise ValueError("Run must be inside experiments")
    acceptance = read(run/"acceptance.json")
    if acceptance["status"] != "passed" or acceptance["mode"] != "full":
        raise ValueError("An accepted full FL run is required")
    history = read(run/"server/history.json")
    rows = [row for row in history if row["round"] > 0]
    rounds = [row["round"] for row in rows]
    if rounds != list(range(1, acceptance["completed_rounds"]+1)):
        raise ValueError("FL round history is incomplete")
    metrics = read(run/"server/validation_metrics.json")
    matrix = np.asarray(metrics["confusion_matrix"], dtype=np.int64)
    if matrix.shape != (5, 5) or (matrix < 0).any() or matrix.sum() != metrics["samples"]:
        raise ValueError("Invalid validation confusion matrix")
    figures = root/"reports/figures"/run.name
    figures.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.5), layout="constrained")
    axes[0].plot(rounds, [row["validation"]["loss"] for row in rows], "o-")
    axes[0].set(title="Validation loss", xlabel="Federated round", ylabel="Loss")
    axes[1].plot(rounds, [100*row["validation"]["macro_f1"] for row in rows], "o-")
    axes[1].set(title="Validation Macro F1", xlabel="Federated round", ylabel="Macro F1 (%)")
    for ax in axes:
        ax.grid(alpha=.2)
    fig.suptitle("Federated CNN training")
    fig.savefig(figures/"federated_training.png", dpi=180)
    plt.close(fig)
    fig, ax = plt.subplots(figsize=(7.5, 6), layout="constrained")
    totals = matrix.sum(axis=1, keepdims=True)
    percentages = np.divide(matrix*100, totals, out=np.zeros_like(matrix, dtype=float), where=totals != 0)
    image = ax.imshow(percentages, cmap="Blues", vmin=0, vmax=100)
    for i in range(5):
        for j in range(5):
            ax.text(j, i, f"{matrix[i,j]:,}\\n{percentages[i,j]:.2f}%", ha="center", va="center",
                    color="white" if percentages[i,j] > 50 else "black", fontsize=9)
    ax.set_xticks(range(5), NAMES)
    ax.set_yticks(range(5), NAMES)
    ax.set(xlabel="Predicted class", ylabel="True class", title="Federated CNN - Validation")
    fig.colorbar(image, ax=ax, label="Percentage of true class (%)")
    fig.savefig(figures/"federated_confusion_matrix.png", dpi=180)
    plt.close(fig)
    print("FL Validation charts: "+str(figures), flush=True)
    return figures

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    args = parser.parse_args()
    path = Path(args.run)
    export(path if path.is_absolute() else ROOT/path)
