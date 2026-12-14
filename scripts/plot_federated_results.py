import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def load_json(path):
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def save_plot(output_dir, filename):
    path = output_dir / filename
    plt.tight_layout()
    plt.savefig(path, dpi=180, bbox_inches="tight")
    plt.close()
    print(f"Created: {path}")


def plot_training_history(history, output_dir):
    rounds = []
    accuracy = []
    macro_f1 = []
    losses = []

    for item in history:
        validation = item.get("validation", {})
        if not validation:
            continue

        rounds.append(item["round"])
        accuracy.append(validation.get("accuracy"))
        macro_f1.append(validation.get("macro_f1"))
        losses.append(validation.get("loss"))

    if not rounds:
        raise ValueError("No validation history found.")

    # Chart 1: Accuracy and Macro F1
    plt.figure(figsize=(10, 6))

    plt.plot(
        rounds,
        [v * 100 if v is not None else None for v in accuracy],
        marker="o",
        linewidth=2,
        label="Validation Accuracy",
    )

    plt.plot(
        rounds,
        [v * 100 if v is not None else None for v in macro_f1],
        marker="s",
        linewidth=2,
        label="Validation Macro F1",
    )

    plt.xlabel("Federated Round")
    plt.ylabel("Score (%)")
    plt.title("Federated Learning - Validation Performance")
    plt.xticks(rounds)
    plt.ylim(0, 105)
    plt.grid(True, alpha=0.3)
    plt.legend()

    save_plot(output_dir, "01_validation_performance.png")

    # Chart 2: Validation Loss
    if any(value is not None for value in losses):
        plt.figure(figsize=(10, 6))

        plt.plot(
            rounds,
            losses,
            marker="o",
            linewidth=2,
            label="Validation Loss",
        )

        plt.xlabel("Federated Round")
        plt.ylabel("Loss")
        plt.title("Federated Learning - Validation Loss")
        plt.xticks(rounds)
        plt.grid(True, alpha=0.3)
        plt.legend()

        save_plot(output_dir, "02_validation_loss.png")


def plot_confusion_matrix(metrics, output_dir):
    matrix = metrics["confusion_matrix"]
    classes = list(metrics["per_class"].keys())

    if len(matrix) != len(classes):
        raise ValueError("Confusion matrix and class labels do not match.")

    # Normalize each row to percentages.
    normalized = []

    for row in matrix:
        total = sum(row)
        normalized.append([
            value / total * 100 if total else 0
            for value in row
        ])

    plt.figure(figsize=(9, 7))
    plt.imshow(normalized, cmap="Blues", vmin=0, vmax=100)
    plt.colorbar(label="Percentage (%)")

    plt.xticks(range(len(classes)), classes, rotation=30)
    plt.yticks(range(len(classes)), classes)

    for i, row in enumerate(normalized):
        for j, value in enumerate(row):
            color = "white" if value > 55 else "black"
            plt.text(
                j,
                i,
                f"{value:.2f}%",
                ha="center",
                va="center",
                color=color,
                fontsize=9,
            )

    plt.xlabel("Predicted Label")
    plt.ylabel("True Label")
    plt.title("Validation Confusion Matrix (Row Normalized)")

    save_plot(output_dir, "03_confusion_matrix.png")


def plot_per_class(metrics, output_dir):
    per_class = metrics["per_class"]
    classes = list(per_class.keys())

    precision = [per_class[name]["precision"] * 100 for name in classes]
    recall = [per_class[name]["recall"] * 100 for name in classes]
    f1 = [per_class[name]["f1"] * 100 for name in classes]

    positions = list(range(len(classes)))
    width = 0.24

    plt.figure(figsize=(11, 6))

    plt.bar(
        [p - width for p in positions],
        precision,
        width,
        label="Precision",
    )

    plt.bar(
        positions,
        recall,
        width,
        label="Recall",
    )

    plt.bar(
        [p + width for p in positions],
        f1,
        width,
        label="F1-score",
    )

    plt.xlabel("Class")
    plt.ylabel("Score (%)")
    plt.title("Validation Metrics by Class")
    plt.xticks(positions, classes)
    plt.ylim(0, 105)
    plt.grid(axis="y", alpha=0.3)
    plt.legend()

    save_plot(output_dir, "04_per_class_metrics.png")


def plot_summary(metrics, output_dir):
    names = [
        "Accuracy",
        "Macro Precision",
        "Macro Recall",
        "Macro F1",
        "Weighted F1",
    ]

    keys = [
        "accuracy",
        "macro_precision",
        "macro_recall",
        "macro_f1",
        "weighted_f1",
    ]

    values = [metrics[key] * 100 for key in keys]

    plt.figure(figsize=(10, 6))
    bars = plt.bar(names, values)

    plt.ylabel("Score (%)")
    plt.title("Overall Validation Metrics")
    plt.ylim(0, 105)
    plt.xticks(rotation=15)
    plt.grid(axis="y", alpha=0.3)

    for bar, value in zip(bars, values):
        plt.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 0.5,
            f"{value:.3f}%",
            ha="center",
            fontsize=9,
        )

    save_plot(output_dir, "05_overall_metrics.png")


def main():
    parser = argparse.ArgumentParser(
        description="Generate Federated Learning result plots."
    )

    parser.add_argument(
        "--run",
        required=True,
        help="Path to the federated experiment directory.",
    )

    args = parser.parse_args()

    run_dir = Path(args.run).resolve()
    server_dir = run_dir / "server"

    history_path = server_dir / "history.json"
    metrics_path = server_dir / "validation_metrics.json"

    if not history_path.exists():
        raise FileNotFoundError(history_path)

    if not metrics_path.exists():
        raise FileNotFoundError(metrics_path)

    history = load_json(history_path)
    metrics = load_json(metrics_path)

    output_dir = run_dir / "plots"
    output_dir.mkdir(parents=True, exist_ok=True)

    plot_training_history(history, output_dir)
    plot_confusion_matrix(metrics, output_dir)
    plot_per_class(metrics, output_dir)
    plot_summary(metrics, output_dir)

    print("\nAll plots generated successfully.")
    print(f"Output directory: {output_dir}")


if __name__ == "__main__":
    main()
