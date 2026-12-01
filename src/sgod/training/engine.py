"""Reusable local training/evaluation operations, also suitable for later FL clients."""
import random
import time
import numpy as np
import torch
from torch.nn import functional as F
from torch.utils.data import DataLoader, Subset
from sgod.evaluation.metrics import ClassificationMetrics


def seed_everything(seed, threads=2):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.set_num_threads(threads)
    torch.use_deterministic_algorithms(True)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
        torch.backends.cudnn.benchmark = False


def class_weights(counts):
    counts = np.asarray(counts, dtype=float)
    if counts.ndim != 1 or not np.all(np.isfinite(counts)) or np.any(counts <= 0):
        raise ValueError("Every class needs positive finite Train sequence counts")
    weights = 1 / np.sqrt(counts)
    return torch.tensor(weights / weights.mean(), dtype=torch.float32)


def stratified_indices(dataset, per_class, class_count, seed):
    if per_class < 1:
        raise ValueError("per_class must be positive")
    labels = np.asarray(dataset.y[dataset.ends])
    rng = np.random.default_rng(seed)
    groups = []
    for cls in range(class_count):
        candidates = np.flatnonzero(labels == cls)
        if len(candidates) < per_class:
            raise ValueError(f"Class {cls} has insufficient sequences for smoke subset")
        groups.append(rng.choice(candidates, size=per_class, replace=False))
    return rng.permutation(np.concatenate(groups)).astype(np.int64)


def make_loader(dataset, batch_size, shuffle, seed, indices=None):
    if indices is not None:
        dataset = Subset(dataset, indices.tolist())
    return DataLoader(dataset, batch_size=batch_size, shuffle=shuffle, num_workers=0,
                      generator=torch.Generator().manual_seed(seed))


def run_epoch(model, loader, device, weights, class_names, optimizer=None):
    training = optimizer is not None
    model.train(training)
    weights = weights.to(device)
    metrics = ClassificationMetrics(class_names)
    ce_sum = weighted_sum = weight_sum = 0.0
    batches = 0
    max_gradient_norm = 0.0
    first_shape = None
    started = time.perf_counter()
    with torch.set_grad_enabled(training):
        for x, y in loader:
            if x.dtype != torch.float32 or y.dtype != torch.int64:
                raise ValueError("Expected float32 inputs and int64 labels")
            x, y = x.to(device), y.to(device)
            if not torch.isfinite(x).all():
                raise ValueError("Non-finite input")
            if first_shape is None:
                first_shape = list(x.shape)
            if training:
                optimizer.zero_grad(set_to_none=True)
            logits = model(x)
            if logits.shape != (len(y), len(class_names)) or not torch.isfinite(logits).all():
                raise ValueError("Invalid model logits")
            ce = F.cross_entropy(logits, y, reduction="none")
            sample_weights = weights[y]
            loss = (ce * sample_weights).sum() / sample_weights.sum()
            if not torch.isfinite(loss):
                raise ValueError("Non-finite loss")
            if training:
                loss.backward()
                # Clip extreme gradients while rejecting NaN/Inf.
                norm = torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0, error_if_nonfinite=True)
                max_gradient_norm = max(max_gradient_norm, float(norm))
                optimizer.step()
            ce_sum += float(ce.detach().double().sum())
            weighted_sum += float((ce.detach().double() * sample_weights.double()).sum())
            weight_sum += float(sample_weights.double().sum())
            metrics.update(y.detach().cpu().numpy(), logits.detach().argmax(1).cpu().numpy())
            batches += 1
    result = metrics.compute()
    result.update(loss=ce_sum/result["samples"], objective_loss=weighted_sum/weight_sum,
                  batches=batches, first_batch_shape=first_shape,
                  elapsed_seconds=time.perf_counter()-started)
    if training:
        result["max_gradient_norm_before_clipping"] = max_gradient_norm
    return result
