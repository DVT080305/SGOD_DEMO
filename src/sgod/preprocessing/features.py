"""Causal CAN features and mergeable Train-only population statistics."""
from __future__ import annotations
import numpy as np

FEATURE_NAMES = (
    [f"can_id_bit_{i}" for i in range(11)]
    + ["dlc"] + [f"data_{i}" for i in range(8)]
    + ["delta_t_ms_capped100", "frame_count_100ms", "same_id_count_100ms", "same_id_delta_ms_capped100"]
)
N_FEATURES = len(FEATURE_NAMES)
STANDARDIZE = np.array([False] * 11 + [True] * 13)

def causal_features(timestamps_us, can_ids, dlc, payload, lookback_us=100_000):
    ts = np.asarray(timestamps_us, dtype=np.int64)
    ids = np.asarray(can_ids, dtype=np.int64)
    dlc = np.asarray(dlc, dtype=np.int64)
    data = np.asarray(payload)
    n = len(ts)
    if not n or ids.shape != (n,) or dlc.shape != (n,) or data.shape != (n, 8):
        raise ValueError("Invalid aligned CAN arrays")
    if np.any(np.diff(ts) <= 0) or np.any((ids < 0) | (ids >= 2048)):
        raise ValueError("Expected increasing microsecond timestamps and 11-bit CAN IDs")
    if np.any((dlc < 0) | (dlc > 8)) or np.any((data < 0) | (data > 255)):
        raise ValueError("Invalid DLC or payload")
    if lookback_us != 100_000:
        raise ValueError("This schema fixes the rolling window and caps at 100 ms")
    out = np.empty((n, N_FEATURES), dtype=np.float32)
    out[:, :11] = (ids[:, None] >> np.arange(11)) & 1
    out[:, 11] = dlc
    out[:, 12:20] = data
    out[0, 20] = 0.0
    out[1:, 20] = np.minimum(np.diff(ts), lookback_us) / 1000.0
    left = np.searchsorted(ts, ts - lookback_us, side="left")
    out[:, 21] = np.arange(n) - left + 1
    order = np.argsort(ids, kind="stable")
    cuts = np.r_[0, np.flatnonzero(np.diff(ids[order])) + 1, n]
    for a, b in zip(cuts[:-1], cuts[1:]):
        indices = order[a:b]
        times = ts[indices]
        out[indices, 22] = np.arange(b - a) - np.searchsorted(times, times - lookback_us, side="left") + 1
        gaps = np.r_[lookback_us, np.minimum(np.diff(times), lookback_us)]
        out[indices, 23] = gaps / 1000.0
    if not np.isfinite(out).all():
        raise ValueError("Non-finite feature")
    return out

class Moments:
    def __init__(self):
        self.n = 0
        self.mean = np.zeros(N_FEATURES, dtype=np.float64)
        self.m2 = np.zeros(N_FEATURES, dtype=np.float64)

    def merge(self, n, mean, m2):
        if not n:
            return
        mean, m2 = np.asarray(mean, dtype=np.float64), np.asarray(m2, dtype=np.float64)
        if not self.n:
            self.n, self.mean, self.m2 = int(n), mean.copy(), m2.copy()
            return
        total = self.n + n
        delta = mean - self.mean
        self.m2 += m2 + delta * delta * (self.n * n / total)
        self.mean += delta * (n / total)
        self.n = int(total)

    def update(self, values):
        x = np.asarray(values, dtype=np.float64)
        mean = x.mean(axis=0)
        self.merge(len(x), mean, np.sum((x - mean) ** 2, axis=0))

    def state(self):
        return {"n": self.n, "mean": self.mean.tolist(), "m2": self.m2.tolist()}

    def scaler(self):
        if not self.n:
            raise ValueError("Cannot fit on empty Train")
        variance = np.maximum(self.m2 / self.n, 0)
        mean = np.where(STANDARDIZE, self.mean, 0.0)
        scale = np.where(STANDARDIZE & (variance > 0), np.sqrt(variance), 1.0)
        return {
            "fit_split": "train", "n_frames": self.n, "ddof": 0,
            "feature_names": FEATURE_NAMES, "standardize_mask": STANDARDIZE.tolist(),
            "observed_train_mean": self.mean.tolist(), "observed_train_variance": variance.tolist(),
            "mean": mean.tolist(), "scale": scale.tolist(),
            "constant_numeric_features": [
                FEATURE_NAMES[i] for i in range(N_FEATURES) if STANDARDIZE[i] and variance[i] == 0
            ],
        }

def transform(values, scaler):
    return ((np.asarray(values, dtype=np.float64) - np.asarray(scaler["mean"]))
            / np.asarray(scaler["scale"])).astype(np.float32)
