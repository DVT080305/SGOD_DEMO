"""Fixed-label confusion matrix; absent classes contribute zero to macro F1."""
import numpy as np


class ClassificationMetrics:
    def __init__(self, class_names):
        self.names = list(class_names)
        self.matrix = np.zeros((len(self.names), len(self.names)), dtype=np.int64)

    def update(self, targets, predictions):
        targets, predictions = np.asarray(targets), np.asarray(predictions)
        n = len(self.names)
        if targets.shape != predictions.shape or targets.ndim != 1:
            raise ValueError("Targets and predictions must be equally sized vectors")
        if np.any((targets < 0) | (targets >= n) | (predictions < 0) | (predictions >= n)):
            raise ValueError("Class index out of range")
        self.matrix += np.bincount(targets * n + predictions, minlength=n*n).reshape(n, n)

    def compute(self):
        support, predicted = self.matrix.sum(axis=1), self.matrix.sum(axis=0)
        tp = self.matrix.diagonal().astype(float)
        precision = np.divide(tp, predicted, out=np.zeros_like(tp), where=predicted != 0)
        recall = np.divide(tp, support, out=np.zeros_like(tp), where=support != 0)
        f1 = np.divide(2*tp, support+predicted, out=np.zeros_like(tp),
                       where=(support+predicted) != 0)
        total = int(support.sum())
        if not total:
            raise ValueError("Cannot evaluate an empty dataset")
        return {"samples": total, "accuracy": float(tp.sum()/total),
                "macro_precision": float(precision.mean()), "macro_recall": float(recall.mean()),
                "macro_f1": float(f1.mean()), "weighted_f1": float((f1*support).sum()/total),
                "confusion_matrix": self.matrix.tolist(),
                "confusion_matrix_axes": "rows=true, columns=predicted",
                "per_class": {name: {"precision": float(precision[i]), "recall": float(recall[i]),
                                     "f1": float(f1[i]), "support": int(support[i])}
                              for i, name in enumerate(self.names)}}
