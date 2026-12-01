"""Memory-mapped sequence dataset; NumPy outputs also work with PyTorch default collation."""
from pathlib import Path
import json
import numpy as np

class CANSequenceDataset:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.metadata = json.loads((self.directory / "dataset.json").read_text(encoding="utf-8"))
        self.window_size = int(self.metadata["window_size"])
        self.X = np.load(self.directory / "X.npy", mmap_mode="r")
        self.y = np.load(self.directory / "y.npy", mmap_mode="r")
        self.ends = np.load(self.directory / "sequence_ends.npy", mmap_mode="r")
        if self.X.shape != (len(self.y), len(self.metadata["feature_names"])):
            raise ValueError("Dataset shape mismatch")
        if not len(self.ends) or int(self.ends.min()) < self.window_size - 1 or int(self.ends.max()) >= len(self.y):
            raise ValueError("Invalid sequence endpoints")

    def __len__(self):
        return len(self.ends)

    def __getitem__(self, index):
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        end = int(self.ends[index])
        return np.array(self.X[end - self.window_size + 1:end + 1], dtype=np.float32, copy=True), int(self.y[end])

    def batches(self, batch_size=64, shuffle=False, seed=2026):
        if batch_size <= 0:
            raise ValueError("Batch size must be positive")
        indices = np.arange(len(self))
        if shuffle:
            np.random.default_rng(seed).shuffle(indices)
        for offset in range(0, len(indices), batch_size):
            samples = [self[int(i)] for i in indices[offset:offset + batch_size]]
            yield np.stack([x for x, _ in samples]), np.array([y for _, y in samples], dtype=np.int64)
