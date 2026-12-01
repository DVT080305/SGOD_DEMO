"""Role-local data validation and reproducible model exchange."""
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import os
import numpy as np
import torch
from sgod.models.cnn_1d import CANConv1D
from sgod.preprocessing.dataset import CANSequenceDataset
from sgod.preprocessing.features import FEATURE_NAMES


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4*1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix+".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    temporary.replace(path)


def state_digest(state):
    digest = hashlib.sha256()
    for name, tensor in sorted(state.items()):
        array = tensor.detach().cpu().contiguous().numpy()
        digest.update(json.dumps([name, str(array.dtype), list(array.shape)]).encode())
        digest.update(array.tobytes())
    return digest.hexdigest()


def validate_state(state, reference):
    if set(state) != set(reference):
        raise ValueError("Model parameter keys do not match")
    for name, expected in reference.items():
        value = state[name]
        if value.shape != expected.shape or value.dtype != expected.dtype:
            raise ValueError(f"Invalid parameter schema: {name}")
        if not torch.isfinite(value).all():
            raise ValueError(f"Non-finite parameter: {name}")


def tensor_bytes(state):
    return sum(value.numel()*value.element_size() for value in state.values())


def load_data(config):
    directory = Path(config["dataset_directory"])
    for filename, expected in config["artifacts"].items():
        path = directory/filename
        if path.stat().st_size != expected["size_bytes"] or sha256(path) != expected["sha256"]:
            raise ValueError(f"Local data integrity mismatch: {filename}")
    data = CANSequenceDataset(directory)
    metadata = config["dataset_metadata"]
    for key in ("feature_names", "window_size", "label_mapping", "sequence_count",
                "sequence_class_counts", "scope"):
        if data.metadata[key] != metadata[key]:
            raise ValueError(f"Local dataset metadata mismatch: {key}")
    names = config["class_names"]
    if (data.metadata["feature_names"] != list(FEATURE_NAMES) or data.window_size != 64 or
            data.metadata["label_mapping"] != {name:i for i,name in enumerate(names)} or
            names != ["Normal", "DoS", "Fuzzy", "Gear", "RPM"] or
            data.X.dtype != np.float32 or data.y.dtype != np.int64):
        raise ValueError("Unexpected local dataset schema")
    labels = np.asarray(data.y[data.ends])
    if np.any((labels < 0) | (labels >= 5)):
        raise ValueError("Local label out of range")
    counts = np.bincount(labels, minlength=5).tolist()
    if len(data) != metadata["sequence_count"] or counts != [
            metadata["sequence_class_counts"][name] for name in names]:
        raise ValueError("Local sequence counts differ from verified Phase 1")
    return data


@lru_cache(maxsize=1)
def local_context():
    config = read_json(os.environ["SGOD_NODE_CONFIG"])
    expected_scope = "validation" if config["role"] == "server" else "train_client"
    if config["dataset_metadata"]["scope"] != expected_scope:
        raise ValueError("Dataset is mounted for the wrong role")
    return config, load_data(config)
