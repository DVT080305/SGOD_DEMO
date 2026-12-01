"""Reproducible stage-one pipeline: split, causal features, Train-only scaling and FL exports."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
import csv
import hashlib
import json
from pathlib import Path
import platform
import time
import numpy as np
import pandas as pd
from .features import FEATURE_NAMES, N_FEATURES, STANDARDIZE, Moments, causal_features, transform
from .dataset import CANSequenceDataset
from .interim import LABELS, file_sha256, project_file, write_json_new

SPLITS = ("train", "validation", "test")
BANGKOK = timezone(timedelta(hours=7))

def count_labels(y):
    return np.bincount(np.asarray(y, dtype=np.int64), minlength=5)

def named(cc):
    return {name: int(cc[i]) for name, i in LABELS.items()}

def require(condition, message):
    if not condition:
        raise ValueError(message)

def microseconds(t):
    t = np.asarray(t, dtype=np.float64)
    require(np.isfinite(t).all(), "Non-finite timestamp")
    us = np.rint(t * 1_000_000).astype(np.int64)
    require(np.all(np.diff(us) > 0), "Microsecond timestamps are not strictly increasing")
    require(np.max(np.abs(t - us / 1_000_000)) <= 0.000001, "Timestamp precision loss exceeds one microsecond")
    return us

def train_block_ranges(us, y, target_seconds):
    """Place temporal block boundaries in Normal gaps between inferred attack clusters."""
    n = len(y)
    if us[-1] - us[0] <= target_seconds * 1_000_000:
        return [(0, n)]
    active = np.flatnonzero(y > 0)
    if len(active):
        breaks = np.r_[0, np.flatnonzero(np.diff(us[active]) > 1_000_000) + 1, len(active)]
        firsts = us[active[breaks[:-1]]]
        lasts = us[active[breaks[1:] - 1]]
        candidates = (lasts[:-1] + firsts[1:]) // 2
    else:
        candidates = np.arange(us[0] + int(target_seconds * 1_000_000),
                               us[-1] - 1_000_000, int(target_seconds * 1_000_000))
    edges = [0]
    for target in np.arange(us[0] + target_seconds * 1_000_000,
                            us[-1] - 1_000_000, target_seconds * 1_000_000):
        available = candidates[(candidates > us[edges[-1]] + 1_000_000)
                               & (candidates < us[-1] - 1_000_000)]
        if not len(available):
            continue
        cut = int(available[np.argmin(np.abs(available - target))])
        idx = int(np.searchsorted(us, cut, side="left"))
        if edges[-1] < idx < n:
            edges.append(idx)
    edges.append(n)
    require(all(b > a for a, b in zip(edges[:-1], edges[1:])), "Invalid temporal blocks")
    return list(zip(edges[:-1], edges[1:]))

def assign_clients(blocks, n_clients, seed):
    rng = np.random.default_rng(seed)
    order = rng.permutation(len(blocks))
    order = sorted(order, key=lambda i: -blocks[i]["frame_count"])
    totals = np.sum([b["class_counts"] for b in blocks], axis=0).astype(float)
    goals = np.maximum(totals / n_clients, 1.0)
    frame_goal = totals.sum() / n_clients
    client_counts = np.zeros((n_clients, 5), dtype=float)
    sizes = np.zeros(n_clients)
    for idx in order:
        row = blocks[idx]
        cc = np.asarray(row["class_counts"], dtype=float)
        change = np.sum(
            ((client_counts + cc - goals) ** 2 - (client_counts - goals) ** 2) / goals ** 2,
            axis=1,
        )
        change += ((sizes + row["frame_count"] - frame_goal) ** 2
                   - (sizes - frame_goal) ** 2) / frame_goal ** 2
        chosen = int(np.argmin(change))
        row["client_id"] = chosen + 1
        client_counts[chosen] += cc
        sizes[chosen] += row["frame_count"]
    require(np.all(client_counts > 0), "A simulated client is missing a class")
    return client_counts.astype(np.int64)

def sequence_ends(us, window, stride, warmup_ms, max_span_ms):
    first = int(np.searchsorted(us, us[0] + int(warmup_ms * 1000), side="left"))
    starts = np.arange(first, len(us) - window + 1, stride, dtype=np.int64)
    ends = starts + window - 1
    good = us[ends] - us[starts] <= int(max_span_ms * 1000)
    return ends[good], {"warmup_frames": first, "long_span_sequences_rejected": int((~good).sum())}

def cluster_coverage(us, y, ends):
    active = np.flatnonzero(y > 0)
    if not len(active):
        return 0, 0
    starts = np.r_[0, np.flatnonzero(np.diff(us[active]) > 1_000_000) + 1]
    first_times = us[active[starts]]
    selected = ends[y[ends] > 0]
    seen = np.unique(np.searchsorted(first_times, us[selected], side="right") - 1)
    return len(first_times), len(seen)

def npy_new(path, dtype, shape):
    require(not path.exists(), f"Refusing to overwrite {path}")
    return np.lib.format.open_memmap(path, mode="w+", dtype=dtype, shape=shape)

def load_arrays(directory):
    return {name: np.load(directory / (name + ".npy"), mmap_mode="r")
            for name in ("X_raw", "X", "y", "timestamps_us", "frame_uids", "sequence_ends", "sequence_hashes")}

def write_dataset_meta(directory, cfg, frame_count, ends, labels, scope):
    meta = {
        "schema_version": 1, "status": "verified", "scope": scope,
        "frame_count": int(frame_count), "sequence_count": len(ends),
        "window_size": cfg["window_size"], "stride": cfg["stride"],
        "max_sequence_span_ms": cfg["max_sequence_span_ms"],
        "warmup_ms": cfg["warmup_ms"], "feature_names": FEATURE_NAMES,
        "label_mapping": LABELS, "label_rule": cfg["label_rule"],
        "sequence_class_counts": named(count_labels(labels[ends])),
        "arrays": {"features": "X.npy", "frame_labels": "y.npy", "sequence_endpoints": "sequence_ends.npy"},
    }
    write_json_new(directory / "dataset.json", meta)
    return meta

def build_features(root, interim, proposal, cfg, processed):
    arrays, blocks, cursors = {}, {s: [] for s in SPLITS}, dict.fromkeys(SPLITS, 0)
    for split in SPLITS:
        n = int(proposal["aggregate_counts"]["splits"][split]["frame_count"])
        directory = processed / split
        directory.mkdir()
        arrays[split] = {
            "X_raw": npy_new(directory / "X_raw.npy", np.float32, (n, N_FEATURES)),
            "y": npy_new(directory / "y.npy", np.int64, (n,)),
            "timestamps_us": npy_new(directory / "timestamps_us.npy", np.int64, (n,)),
            "frame_uids": npy_new(directory / "frame_uids.npy", np.uint64, (n,)),
        }
    source_files = list(dict.fromkeys(row["source_file"] for row in interim["recordings"]))
    source_codes = {filename: index for index, filename in enumerate(source_files)}
    interval_map = {row["recording_id"]: row for row in proposal["recording_intervals"]}
    feature_cols = ["timestamp", "can_id", "dlc", *[f"data_{i}" for i in range(8)], "label", "source_line"]
    for recording in interim["recordings"]:
        path = project_file(root, recording["path"])
        require(file_sha256(path) == recording["sha256"], f"Input changed: {path.name}")
        df = pd.read_csv(path, usecols=feature_cols, float_precision="round_trip")
        ts = microseconds(df["timestamp"].to_numpy())
        labels = df["label"].to_numpy(dtype=np.int64)
        require(count_labels(labels).tolist() == recording["class_counts"], "Interim class counts mismatch")
        source_lines = df["source_line"].to_numpy(dtype=np.int64)
        require(np.array_equal(source_lines, np.arange(
            recording["source_start_line_1based"], recording["source_end_line_1based_inclusive"] + 1
        )), "Broken raw provenance")
        require(source_lines.max() < 2 ** 32, "Source line does not fit frame UID")
        id_values = df["can_id"].to_numpy(dtype=np.int64, copy=True)
        dlc_values = df["dlc"].to_numpy(dtype=np.int64, copy=True)
        payload_values = df[[f"data_{i}" for i in range(8)]].to_numpy(copy=True)
        record_proposal = interval_map[recording["recording_id"]]
        for interval in record_proposal["splits"]:
            split = interval["split"]
            left, right = interval["start_index_0based"], interval["end_index_exclusive"]
            require(count_labels(labels[left:right]).tolist() ==
                    [interval["class_counts"][k] for k in LABELS], "Split proposal counts mismatch")
            expected_first = int(round(interval["first_timestamp"] * 1_000_000))
            expected_last = int(round(interval["last_timestamp"] * 1_000_000))
            require(ts[left] == expected_first and ts[right - 1] == expected_last, "Split timestamp mismatch")
            local_ranges = (train_block_ranges(ts[left:right], labels[left:right], cfg["train_block_seconds"])
                            if split == "train" else [(0, right - left)])
            for local_left, local_right in local_ranges:
                a, b = left + local_left, left + local_right
                offset = cursors[split]
                x = causal_features(
                    ts[a:b], id_values[a:b], dlc_values[a:b], payload_values[a:b],
                )
                n = b - a
                arrays[split]["X_raw"][offset:offset + n] = x
                arrays[split]["y"][offset:offset + n] = labels[a:b]
                arrays[split]["timestamps_us"][offset:offset + n] = ts[a:b]
                arrays[split]["frame_uids"][offset:offset + n] = (
                    np.uint64(source_codes[recording["source_file"]]) << np.uint64(32)
                ) | source_lines[a:b].astype(np.uint64)
                block = {
                    "block_id": f"{split}_{len(blocks[split]):04d}", "split": split,
                    "recording_id": recording["recording_id"], "source_file": recording["source_file"],
                    "input_start_index_0based": a, "input_end_index_exclusive": b,
                    "source_start_line_1based": int(source_lines[a]),
                    "source_end_line_1based_inclusive": int(source_lines[b - 1]),
                    "global_start": offset, "global_end": offset + n,
                    "first_timestamp_us": int(ts[a]), "last_timestamp_us": int(ts[b - 1]),
                    "frame_count": n, "class_counts": count_labels(labels[a:b]).tolist(),
                }
                if split == "train":
                    moment = Moments()
                    moment.update(x)
                    block["train_moments"] = moment.state()
                blocks[split].append(block)
                cursors[split] += n
                del x
        print(f"FEATURES {recording['recording_id']}: causal local contexts prepared", flush=True)
        del df, ts, labels, source_lines, id_values, dlc_values, payload_values
    for split in SPLITS:
        require(cursors[split] == len(arrays[split]["y"]), "Output allocation/count mismatch")
        for arr in arrays[split].values():
            arr.flush()
    return arrays, blocks, source_codes

def normalize_and_sequences(processed, arrays, blocks, cfg, scaler):
    metadata, coverage = {}, {}
    for split in SPLITS:
        directory = processed / split
        n = len(arrays[split]["y"])
        scaled = npy_new(directory / "X.npy", np.float32, (n, N_FEATURES))
        for a in range(0, n, 100_000):
            scaled[a:a + 100_000] = transform(arrays[split]["X_raw"][a:a + 100_000], scaler)
        scaled.flush()
        arrays[split]["X"] = scaled
        parts, cursor, total_clusters, seen_clusters = [], 0, 0, 0
        for block in blocks[split]:
            a, b = block["global_start"], block["global_end"]
            us = arrays[split]["timestamps_us"][a:b]
            ends, rejected = sequence_ends(us, cfg["window_size"], cfg["stride"],
                                            cfg["warmup_ms"], cfg["max_sequence_span_ms"])
            require(len(ends) > 0, f"No sequences in {block['block_id']}")
            total, seen = cluster_coverage(us, arrays[split]["y"][a:b], ends)
            require(total == seen, f"Endpoint sampling misses an attack cluster: {block['block_id']}")
            total_clusters += total
            seen_clusters += seen
            block.update(rejected)
            block["sequence_start"] = cursor
            block["sequence_end"] = cursor + len(ends)
            block["sequence_class_counts"] = count_labels(arrays[split]["y"][a:b][ends]).tolist()
            parts.append(ends + a)
            cursor += len(ends)
        ends = np.concatenate(parts).astype(np.int64)
        require(np.all(np.diff(ends) > 0), "Sequence endpoints are not unique and ordered")
        np.save(directory / "sequence_ends.npy", ends, allow_pickle=False)
        hashes = npy_new(directory / "sequence_hashes.npy", "V32", (len(ends),))
        for i, end in enumerate(ends):
            window = np.asarray(scaled[int(end) - cfg["window_size"] + 1:int(end) + 1])
            hashes[i] = np.void(hashlib.sha256(window.tobytes(order="C")).digest())
        hashes.flush()
        seq_counts = count_labels(arrays[split]["y"][ends])
        require(np.all(seq_counts >= cfg["minimum_sequences_per_class"]), f"Insufficient class support in {split}")
        metadata[split] = write_dataset_meta(directory, cfg, n, ends, arrays[split]["y"], split)
        coverage[split] = {"inferred_clusters": total_clusters, "covered_by_positive_endpoints": seen_clusters}
        write_json_new(directory / "blocks.json", blocks[split])
        arrays[split]["sequence_ends"] = ends
        arrays[split]["sequence_hashes"] = hashes
        print(f"SEQUENCES {split}: {len(ends):,}; class counts {seq_counts.tolist()}", flush=True)
    return metadata, coverage

def export_clients(root, client_root, arrays, blocks, cfg):
    train = arrays["train"]
    metadata = {}
    for cid in range(1, cfg["client_count"] + 1):
        chosen = [b for b in blocks["train"] if b["client_id"] == cid]
        n = sum(b["frame_count"] for b in chosen)
        ns = sum(b["sequence_end"] - b["sequence_start"] for b in chosen)
        directory = client_root / f"client_{cid}"
        directory.mkdir()
        output = {
            "X": npy_new(directory / "X.npy", np.float32, (n, N_FEATURES)),
            "y": npy_new(directory / "y.npy", np.int64, (n,)),
            "timestamps_us": npy_new(directory / "timestamps_us.npy", np.int64, (n,)),
            "frame_uids": npy_new(directory / "frame_uids.npy", np.uint64, (n,)),
        }
        local_ends, global_seq_ids, local_blocks, cursor = [], [], [], 0
        for block in chosen:
            a, b = block["global_start"], block["global_end"]
            for name, target in output.items():
                target[cursor:cursor + b - a] = train[name][a:b]
            sa, sb = block["sequence_start"], block["sequence_end"]
            local_ends.append(train["sequence_ends"][sa:sb] - a + cursor)
            global_seq_ids.append(np.arange(sa, sb, dtype=np.int64))
            local_blocks.append({
                **{k: v for k, v in block.items() if k != "train_moments"},
                "local_start": cursor, "local_end": cursor + b - a,
            })
            cursor += b - a
        for arr in output.values():
            arr.flush()
        ends = np.concatenate(local_ends).astype(np.int64)
        ids = np.concatenate(global_seq_ids).astype(np.int64)
        require(len(ends) == ns, "Client sequence count mismatch")
        np.save(directory / "sequence_ends.npy", ends, allow_pickle=False)
        np.save(directory / "global_sequence_ids.npy", ids, allow_pickle=False)
        write_json_new(directory / "blocks.json", local_blocks)
        meta = write_dataset_meta(directory, cfg, n, ends, output["y"], "train_client")
        require(all(v >= cfg["minimum_sequences_per_class"] for v in meta["sequence_class_counts"].values()),
                "A client has insufficient support for a class")
        metadata[str(cid)] = {**meta, "path": directory.relative_to(root).as_posix(),
                              "block_count": len(chosen)}
        print(f"CLIENT {cid}: {n:,} frames; {ns:,} exact Train-pool sequences", flush=True)
    return metadata

def independent_moments(raw):
    total = np.zeros(N_FEATURES, dtype=np.float64)
    squared = np.zeros(N_FEATURES, dtype=np.float64)
    for a in range(0, len(raw), 100_000):
        x = np.asarray(raw[a:a + 100_000], dtype=np.float64)
        total += x.sum(axis=0)
        squared += (x * x).sum(axis=0)
    mean = total / len(raw)
    return mean, np.maximum(squared / len(raw) - mean ** 2, 0)

def verify_artifacts(root, processed, client_root, cfg, scaler, blocks):
    arrays = {split: load_arrays(processed / split) for split in SPLITS}
    checks = {}
    for split, data in arrays.items():
        meta = json.loads((processed / split / "dataset.json").read_text())
        require(data["X"].shape == (len(data["y"]), N_FEATURES), "Feature shape mismatch")
        require(np.all(data["frame_uids"][1:] > data["frame_uids"][:-1]), "Frame UIDs must be ordered and unique")
        expected_counts = np.zeros(5, dtype=np.int64)
        for block in blocks[split]:
            a, b = block["global_start"], block["global_end"]
            us = data["timestamps_us"][a:b]
            require(np.all(np.diff(us) > 0), "Non-monotonic block")
            require(count_labels(data["y"][a:b]).tolist() == block["class_counts"], "Block labels changed")
            ids = data["frame_uids"][a:b]
            require(np.all(np.diff(ids) == 1), "Block is not continuous in raw source")
            ends = data["sequence_ends"][block["sequence_start"]:block["sequence_end"]]
            starts = ends - cfg["window_size"] + 1
            require(np.all(starts >= a) and np.all(ends < b), "Sequence crosses a block/client boundary")
            require(np.all(data["timestamps_us"][starts] - us[0] >= cfg["warmup_ms"] * 1000),
                    "Sequence feature context reaches outside its block")
            require(np.all(data["timestamps_us"][ends] - data["timestamps_us"][starts]
                           <= cfg["max_sequence_span_ms"] * 1000), "Sequence exceeds temporal context cap")
            expected_counts += count_labels(data["y"][ends])
        require(named(expected_counts) == meta["sequence_class_counts"], "Endpoint-label counts changed")
        for a in range(0, len(data["X"]), 100_000):
            x = np.asarray(data["X"][a:a + 100_000])
            require(np.isfinite(x).all(), "Non-finite processed values")
            require(np.isin(x[:, :11], (0, 1)).all(), "ID bits were altered by scaling")
            require(np.array_equal(x, transform(data["X_raw"][a:a + 100_000], scaler)),
                    "Saved normalized values differ from frozen Train scaler")
        ds = CANSequenceDataset(processed / split)
        bx, by = next(ds.batches(4))
        require(bx.shape == (4, cfg["window_size"], N_FEATURES) and by.shape == (4,), "Loader batch failure")
        checks[split + "_sequence_context_and_loader"] = True
    for i, left in enumerate(SPLITS):
        for right in SPLITS[i + 1:]:
            require(len(np.intersect1d(arrays[left]["frame_uids"], arrays[right]["frame_uids"],
                                      assume_unique=True)) == 0, "Cross-split raw-frame overlap")
            require(len(np.intersect1d(arrays[left]["sequence_hashes"], arrays[right]["sequence_hashes"])) == 0,
                    "Exact model-input sequence content duplicates exist across splits")
    checks["cross_split_frame_overlap_zero"] = True
    checks["cross_split_model_input_sequence_duplicates_zero"] = True
    m, v = independent_moments(arrays["train"]["X_raw"])
    require(np.allclose(m, scaler["observed_train_mean"], rtol=1e-10, atol=1e-9), "Train mean audit failed")
    require(np.allclose(v, scaler["observed_train_variance"], rtol=1e-9, atol=1e-7), "Train variance audit failed")
    normalized_mean, normalized_var = independent_moments(arrays["train"]["X"])
    active = STANDARDIZE & (np.asarray(scaler["observed_train_variance"]) > 0)
    require(np.max(np.abs(normalized_mean[active])) < 1e-5, "Train normalized means not centered")
    require(np.max(np.abs(normalized_var[active] - 1)) < 1e-4, "Train normalized variances incorrect")
    checks["scaler_fit_train_only_independent_statistics_verified"] = True
    client_ids, client_frames = [], []
    for cid in range(1, cfg["client_count"] + 1):
        directory = client_root / f"client_{cid}"
        x = np.load(directory / "X.npy", mmap_mode="r")
        y = np.load(directory / "y.npy", mmap_mode="r")
        uids = np.load(directory / "frame_uids.npy", mmap_mode="r")
        ends = np.load(directory / "sequence_ends.npy", mmap_mode="r")
        gids = np.load(directory / "global_sequence_ids.npy", mmap_mode="r")
        local_blocks = json.loads((directory / "blocks.json").read_text())
        for block in local_blocks:
            a, b, la, lb = block["global_start"], block["global_end"], block["local_start"], block["local_end"]
            require(np.array_equal(x[la:lb], arrays["train"]["X"][a:b]), "Client feature copy differs")
            require(np.array_equal(y[la:lb], arrays["train"]["y"][a:b]), "Client labels differ")
            require(np.array_equal(uids[la:lb], arrays["train"]["frame_uids"][a:b]), "Client provenance differs")
        require(np.array_equal(uids[ends], arrays["train"]["frame_uids"][arrays["train"]["sequence_ends"][gids]]),
                "Client sequence endpoint mapping differs")
        require(np.array_equal(y[ends], arrays["train"]["y"][arrays["train"]["sequence_ends"][gids]]),
                "Client endpoint labels differ")
        ds = CANSequenceDataset(directory)
        require(len(ds) == len(gids) and ds[0][0].shape == (cfg["window_size"], N_FEATURES),
                "Client loader failure")
        client_ids.append(np.asarray(gids))
        client_frames.append(np.asarray(uids))
    require(np.array_equal(np.sort(np.concatenate(client_ids)),
                           np.arange(len(arrays["train"]["sequence_ends"]))), "FL sequence pool differs from Baseline")
    require(np.array_equal(np.sort(np.concatenate(client_frames)), arrays["train"]["frame_uids"]),
            "Client raw-frame partitions overlap or omit Train frames")
    checks["client_frames_disjoint_and_train_union_exact"] = True
    checks["baseline_fl_sequence_pool_identical"] = True
    checks["client_export_features_and_labels_verified"] = True
    return {
        "status": "passed", "checks": checks, "feature_count": N_FEATURES,
        "sequence_shape": [cfg["window_size"], N_FEATURES],
        "max_numeric_train_mean_abs": float(np.max(np.abs(normalized_mean[active]))),
        "max_numeric_train_variance_deviation": float(np.max(np.abs(normalized_var[active] - 1))),
    }

def build_phase1(project_root, config_path, *, run_id=None):
    root = Path(project_root).resolve(strict=True)
    config_path = Path(config_path).resolve(strict=True)
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    input_path = project_file(root, cfg["input_manifest"])
    proposal_path = project_file(root, cfg["split_proposal"])
    interim = json.loads(input_path.read_text(encoding="utf-8"))
    proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
    require(interim["status"] == "verified", "Verified intermediate data required")
    require(file_sha256(input_path) == proposal["input_manifest_sha256"], "Split proposal refers to another dataset")
    require(cfg["feature_lookback_ms"] == 100 and cfg["warmup_ms"] >= cfg["feature_lookback_ms"],
            "Causal warmup/context configuration invalid")
    require((cfg["feature_lookback_ms"] + cfg["max_sequence_span_ms"]) / 1000
            < cfg["guard_seconds_each_side"], "Guard is shorter than maximum modeled context")
    require(proposal["parameters"]["guard_seconds_each_side_of_boundary"] == cfg["guard_seconds_each_side"],
            "Guard differs from analyzed split")
    require(cfg["window_size"] >= 2 and 1 <= cfg["stride"] <= cfg["window_size"], "Invalid sequence settings")
    for filename, sha in interim["raw_file_sha256"].items():
        require(file_sha256(root / "data/raw" / filename) == sha, "Raw file SHA changed")
    started = datetime.now(BANGKOK)
    timer = time.perf_counter()
    run_id = run_id or started.strftime("phase1_%Y%m%dT%H%M%S_%f")
    require(run_id.replace("_", "").isalnum(), "Invalid run ID")
    processed = project_file(root, f"data/processed/{run_id}")
    client_root = project_file(root, f"data/clients/{run_id}")
    report_dir = project_file(root, f"reports/data_quality/{run_id}")
    for path in (processed, client_root, report_dir):
        path.mkdir(exist_ok=False)
    try:
        write_json_new(processed / "config.json", cfg)
        write_json_new(processed / "feature_schema.json", {
            "feature_names": FEATURE_NAMES, "n_features": N_FEATURES,
            "standardize_mask": STANDARDIZE.tolist(),
            "excluded_from_model_inputs": ["timestamp", "flag", "label", "source_file", "source_line", "recording_id"],
            "feature_lookback_ms": 100, "causal": True,
            "same_id_and_global_delta_caps_ms": 100,
        })
        arrays, blocks, source_codes = build_features(root, interim, proposal, cfg, processed)
        client_frame_counts = assign_clients(blocks["train"], cfg["client_count"], cfg["seed"])
        client_moments = [Moments() for _ in range(cfg["client_count"])]
        for block in blocks["train"]:
            state = block["train_moments"]
            client_moments[block["client_id"] - 1].merge(state["n"], state["mean"], state["m2"])
        global_moments = Moments()
        for state in client_moments:
            global_moments.merge(state.n, state.mean, state.m2)
        scaler = global_moments.scaler()
        require(scaler["n_frames"] == len(arrays["train"]["y"]), "Scaler includes non-Train or missing frames")
        scaler["fit_method"] = "Merge sufficient statistics of Train-only client blocks; ddof=0"
        scaler["client_sufficient_statistics"] = [m.state() for m in client_moments]
        scaler_path = root / "data/scalers" / (run_id + ".json")
        write_json_new(scaler_path, scaler)
        split_meta, coverage = normalize_and_sequences(processed, arrays, blocks, cfg, scaler)
        clients = export_clients(root, client_root, arrays, blocks, cfg)
        acceptance = verify_artifacts(root, processed, client_root, cfg, scaler, blocks)
        expected_clusters = sum(proposal["aggregate_counts"]["inferred_attack_cluster_counts"].values())
        require(sum(v["inferred_clusters"] for v in coverage.values()) == expected_clusters,
                "Inferred attack cluster loss or duplication")
        acceptance["checks"]["all_inferred_attack_clusters_have_positive_sequence_endpoints"] = True
        for filename, sha in interim["raw_file_sha256"].items():
            require(file_sha256(root / "data/raw" / filename) == sha, "Raw changed while building")
        require(file_sha256(input_path) == proposal["input_manifest_sha256"], "Input manifest changed")
        acceptance["checks"]["raw_inputs_unchanged"] = True
        source_files = [
            Path(__file__), Path(__file__).with_name("features.py"),
            Path(__file__).with_name("dataset.py"),
        ]
        manifest = {
            "schema_version": 1, "status": "verified", "stage": "phase1",
            "run_id": run_id, "created_at": started.isoformat(),
            "finished_at": datetime.now(BANGKOK).isoformat(),
            "elapsed_seconds": round(time.perf_counter() - timer, 3),
            "python_version": platform.python_version(), "numpy_version": np.__version__, "pandas_version": pd.__version__,
            "config": cfg, "config_path": str(config_path), "config_sha256": file_sha256(config_path),
            "input_manifest": str(input_path), "input_manifest_sha256": file_sha256(input_path),
            "split_proposal": str(proposal_path), "split_proposal_sha256": file_sha256(proposal_path),
            "source_code_sha256": {p.name: file_sha256(p) for p in source_files},
            "raw_file_sha256": interim["raw_file_sha256"],
            "feature_names": FEATURE_NAMES, "feature_count": N_FEATURES,
            "scaler_path": scaler_path.relative_to(root).as_posix(), "scaler_sha256": file_sha256(scaler_path),
            "source_file_codes_for_frame_uids": source_codes,
            "frame_uid_formula": "(source_file_code << 32) | one_based_raw_source_line",
            "splits": {
                s: {**split_meta[s], "path": (processed / s).relative_to(root).as_posix(),
                    "frame_class_counts": named(count_labels(arrays[s]["y"]))}
                for s in SPLITS
            },
            "clients": clients, "client_frame_class_counts": client_frame_counts.tolist(),
            "attack_cluster_coverage": coverage,
            "excluded_boundary_frames": proposal["aggregate_counts"]["excluded_frame_count"],
            "split_protocol": "chronological 70/15/15 by duration, boundaries adjusted into Normal gaps, 1-second purge on each side",
            "client_protocol": "3 simulated clients; disjoint complete temporal blocks, train-label/size balancing; not distinct physical vehicles",
            "baseline_fl_fairness": "Same global Train sequence IDs, local causal feature definitions and shared Train-only scaler",
            "acceptance": acceptance,
            "limitations": [
                "No IDS model, Flower training or blockchain system has been trained or implemented in phase 1.",
                "Inference is current-frame classification from causal context, not whole-window any-attack detection.",
                "Held-out intervals belong to the same collection recordings; no claim of generalization to unseen vehicles.",
                "Cross-split exact normalized sequence hashes are checked; arbitrary time-shifted near-duplicates are not certified absent.",
                "Dataset authenticity is recorded by local SHA-256; no official release checksum was supplied.",
                "Federated preprocessing sufficient statistics are not a differential-privacy guarantee.",
            ],
        }
        split_rows = []
        for split in SPLITS:
            for b in blocks[split]:
                split_rows.append({k: v for k, v in b.items() if k != "train_moments"})
        write_json_new(processed / "split_blocks.json", split_rows)
        files = {}
        for directory in (processed, client_root):
            for path in sorted(directory.rglob("*")):
                if path.is_file():
                    files[path.relative_to(root).as_posix()] = {
                        "sha256": file_sha256(path), "size_bytes": path.stat().st_size
                    }
        manifest["artifact_files"] = files
        write_json_new(report_dir / "acceptance.json", acceptance)
        write_json_new(report_dir / "dataset_summary.json", {
            "run_id": run_id, "splits": manifest["splits"], "clients": clients,
            "coverage": coverage, "acceptance": acceptance, "limitations": manifest["limitations"],
        })
        write_json_new(processed / "manifest.json", manifest)
        write_json_new(root / "data/manifests" / (run_id + ".json"), manifest)
        print("PHASE1_MANIFEST", processed / "manifest.json", flush=True)
        print("PHASE1_REPORT", report_dir / "dataset_summary.json", flush=True)
        return manifest
    except Exception as exc:
        write_json_new(processed / "FAILED.json", {"status": "failed", "error": str(exc)})
        raise

def verify_phase1(project_root, manifest_path):
    root = Path(project_root).resolve(strict=True)
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    require(manifest["status"] == "verified", "Run is not accepted")
    for filename, sha in manifest["raw_file_sha256"].items():
        require(file_sha256(root / "data/raw" / filename) == sha, "Raw SHA mismatch")
    for relative, item in manifest["artifact_files"].items():
        require(file_sha256(project_file(root, relative)) == item["sha256"], f"Artifact hash mismatch: {relative}")
    scaler_path = project_file(root, manifest["scaler_path"])
    require(file_sha256(scaler_path) == manifest["scaler_sha256"], "Scaler hash mismatch")
    processed = root / "data/processed" / manifest["run_id"]
    client_root = root / "data/clients" / manifest["run_id"]
    blocks = {s: json.loads((processed / s / "blocks.json").read_text()) for s in SPLITS}
    return verify_artifacts(root, processed, client_root, manifest["config"],
                            json.loads(scaler_path.read_text()), blocks)
