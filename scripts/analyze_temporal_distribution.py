"""Analyze CAN labels over time and propose, but never apply, chronological splits."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import csv
import hashlib
import json
from pathlib import Path
import platform
import sys
import time

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from sgod.preprocessing.interim import LABELS, file_sha256, project_file, write_json_new

BANGKOK = timezone(timedelta(hours=7))
SPLITS = ("train", "validation", "test")

def counts(values):
    return np.bincount(values.astype(np.int64, copy=False), minlength=5).astype(np.int64)

def named(values):
    return {name: int(values[class_id]) for name, class_id in LABELS.items()}

def attack_clusters(timestamps, labels, gap_seconds):
    """An operational grouping of injected frames, not ground-truth intrusion IDs."""
    if gap_seconds <= 0:
        raise ValueError("Attack cluster gap must be positive")
    indices = np.flatnonzero(labels > 0)
    if not len(indices):
        return []
    breaks = np.flatnonzero(np.diff(timestamps[indices]) > gap_seconds) + 1
    firsts = np.r_[0, breaks]
    ends = np.r_[breaks, len(indices)]
    return [
        {
            "start_index": int(indices[left]),
            "end_index_exclusive": int(indices[right - 1] + 1),
            "first_timestamp": float(timestamps[indices[left]]),
            "last_timestamp": float(timestamps[indices[right - 1]]),
            "attack_frames": int(right - left),
        }
        for left, right in zip(firsts, ends)
    ]

def choose_safe_cuts(timestamps, clusters, fractions, guard, max_shift_fraction):
    first, last = float(timestamps[0]), float(timestamps[-1])
    duration = last - first
    if duration <= 0:
        raise ValueError("Recording has no usable time span")
    if len(fractions) != 2 or not 0 < fractions[0] < fractions[1] < 1:
        raise ValueError("Expected two ordered cut fractions")
    if guard <= 0 or not 0 < max_shift_fraction < 1:
        raise ValueError("Invalid guard or maximum cut shift")
    normal_gaps = []
    left = first
    for cluster in clusters:
        normal_gaps.append((left, cluster["first_timestamp"]))
        left = cluster["last_timestamp"]
    normal_gaps.append((left, last))
    # Strictly more than 2*guard keeps injected frames outside the purge intervals.
    available = [(a, b) for a, b in normal_gaps if b - a > 2 * guard]
    if not available:
        raise ValueError("No Normal interval wide enough for the proposed guard")
    choices = []
    for fraction in fractions:
        nominal = first + fraction * duration
        candidates = []
        for left, right in available:
            if left + guard < nominal < right - guard:
                candidate = nominal
            else:
                candidate = (left + right) / 2
            if abs(candidate - nominal) <= max_shift_fraction * duration:
                candidates.append((abs(candidate - nominal), candidate, left, right, nominal))
        if not candidates:
            raise ValueError("No safe boundary within the declared maximum adjustment")
        choices.append(candidates)
    # Select the pair jointly so two nominal cuts cannot collapse to one gap midpoint.
    pairs = [
        (a[0] + b[0], a[0], a, b)
        for a in choices[0] for b in choices[1] if b[1] - a[1] > 2 * guard
    ]
    if not pairs:
        raise ValueError("No ordered pair of safe boundaries leaves a validation interval")
    _, _, left_choice, right_choice = min(pairs)
    cuts = [left_choice[1], right_choice[1]]
    details = []
    for _, cut, left, right, nominal in (left_choice, right_choice):
        details.append({
            "nominal_cut_timestamp": nominal,
            "proposed_cut_timestamp": cut,
            "shift_seconds": cut - nominal,
            "normal_gap_start_timestamp": left,
            "normal_gap_end_timestamp": right,
            "distance_to_left_gap_edge_seconds": cut - left,
            "distance_to_right_gap_edge_seconds": right - cut,
        })
    return cuts, details

def summarize_candidate(recording, timestamps, labels, clusters, cuts, guard):
    n = len(labels)
    start = int(recording["source_start_line_1based"])
    ranges = [
        (0, int(np.searchsorted(timestamps, cuts[0] - guard, side="left"))),
        (int(np.searchsorted(timestamps, cuts[0] + guard, side="left")),
         int(np.searchsorted(timestamps, cuts[1] - guard, side="left"))),
        (int(np.searchsorted(timestamps, cuts[1] + guard, side="left")), n),
    ]
    split_rows = []
    total = np.zeros(5, dtype=np.int64)
    for name, (left, right) in zip(SPLITS, ranges):
        if not 0 <= left < right <= n:
            raise ValueError(f"Empty or invalid {name} interval")
        cc = counts(labels[left:right])
        total += cc
        split_rows.append({
            "split": name,
            "recording_id": recording["recording_id"],
            "start_index_0based": left,
            "end_index_exclusive": right,
            "source_start_line_1based": start + left,
            "source_end_line_1based_inclusive": start + right - 1,
            "first_timestamp": float(timestamps[left]),
            "last_timestamp": float(timestamps[right - 1]),
            "frame_count": right - left,
            "class_counts": named(cc),
            "fraction_of_original_frames": (right - left) / n,
        })
    crossing = 0
    cluster_counts = dict.fromkeys(SPLITS, 0)
    for cluster in clusters:
        touched = [
            name for name, (left, right) in zip(SPLITS, ranges)
            if max(left, cluster["start_index"]) < min(right, cluster["end_index_exclusive"])
        ]
        if len(touched) > 1:
            crossing += 1
        if len(touched) == 1:
            cluster_counts[touched[0]] += 1
    excluded = counts(labels) - total
    return {
        "recording_id": recording["recording_id"],
        "cut_timestamps": [float(value) for value in cuts],
        "guard_seconds_each_side": guard,
        "splits": split_rows,
        "excluded_frame_count": int(excluded.sum()),
        "excluded_class_counts": named(excluded),
        "inferred_attack_clusters_crossing_retained_splits": crossing,
        "inferred_attack_cluster_counts": cluster_counts,
    }

def analyze_arrays(recording, timestamps, labels, bin_seconds=30.0, episode_gap=1.0,
                   guard=1.0, max_shift_fraction=0.05):
    timestamps = np.asarray(timestamps, dtype=np.float64)
    labels = np.asarray(labels, dtype=np.int64)
    if not len(timestamps) or len(timestamps) != len(labels):
        raise ValueError("Nonempty aligned timestamp and label arrays are required")
    if bin_seconds <= 0 or not np.isfinite(timestamps).all():
        raise ValueError("Invalid time-bin width or timestamps")
    if np.any(np.diff(timestamps) <= 0) or np.any((labels < 0) | (labels > 4)):
        raise ValueError("Timestamps must increase and labels must be in 0..4")
    if counts(labels).tolist() != recording["class_counts"]:
        raise ValueError("Class counts differ from verified manifest")
    first, last = float(timestamps[0]), float(timestamps[-1])
    duration = last - first
    if duration <= 4 * guard:
        raise ValueError("Recording is too short for the proposed guarded split")
    relative = timestamps - first
    bin_ids = np.floor(relative / bin_seconds).astype(np.int64)
    n_bins = int(bin_ids[-1]) + 1
    hist = np.bincount(bin_ids * 5 + labels, minlength=n_bins * 5).reshape(n_bins, 5)
    bins = []
    for index, cc in enumerate(hist):
        frames = int(cc.sum())
        bins.append({
            "recording_id": recording["recording_id"],
            "bin_index": index,
            "start_elapsed_seconds": index * bin_seconds,
            "end_elapsed_seconds": min((index + 1) * bin_seconds, duration),
            "frame_count": frames,
            **named(cc),
            "attack_fraction": float(cc[1:].sum() / frames) if frames else None,
        })
    normalized_ids = np.minimum(np.floor(relative / duration * 20).astype(np.int64), 19)
    normalized_hist = np.bincount(
        normalized_ids * 5 + labels, minlength=20 * 5
    ).reshape(20, 5)
    active = np.flatnonzero(labels > 0)
    clusters = attack_clusters(timestamps, labels, episode_gap)
    sensitivity = {
        str(gap): len(attack_clusters(timestamps, labels, gap))
        for gap in sorted(set((0.5, episode_gap, 2.0)))
    }
    nominal = [first + duration * fraction for fraction in (0.70, 0.85)]
    naive = summarize_candidate(recording, timestamps, labels, clusters, nominal, 0.0)
    ordinary_guarded = summarize_candidate(recording, timestamps, labels, clusters, nominal, guard)
    safe_cuts, safe_details = choose_safe_cuts(
        timestamps, clusters, (0.70, 0.85), guard, max_shift_fraction
    )
    proposed = summarize_candidate(recording, timestamps, labels, clusters, safe_cuts, guard)
    if proposed["inferred_attack_clusters_crossing_retained_splits"]:
        raise ValueError("Proposed cuts still split an inferred attack cluster")
    if any(proposed["excluded_class_counts"][name] for name in LABELS if name != "Normal"):
        raise ValueError("Proposed guard would remove attack frames")
    proposed["boundary_adjustments"] = safe_details
    profile = {
        "recording_id": recording["recording_id"],
        "source_file": recording["source_file"],
        "frame_count": len(labels),
        "class_counts": named(counts(labels)),
        "first_timestamp": first, "last_timestamp": last,
        "duration_seconds": duration,
        "normal_fraction": float(np.mean(labels == 0)),
        "first_attack_elapsed_seconds": float(relative[active[0]]) if len(active) else None,
        "last_attack_elapsed_seconds": float(relative[active[-1]]) if len(active) else None,
        "first_attack_source_line": int(recording["source_start_line_1based"] + active[0]) if len(active) else None,
        "last_attack_source_line": int(recording["source_start_line_1based"] + active[-1]) if len(active) else None,
        "inferred_attack_cluster_count": len(clusters),
        "cluster_count_by_gap_seconds": sensitivity,
        "normalized_5percent_time_bins": [
            {"time_percent_start": index * 5, "time_percent_end": (index + 1) * 5,
             "frame_count": int(cc.sum()), **named(cc)}
            for index, cc in enumerate(normalized_hist)
        ],
    }
    cluster_rows = [
        {
            "recording_id": recording["recording_id"], "cluster_index": index,
            "source_start_line_1based": int(recording["source_start_line_1based"] + row["start_index"]),
            "source_end_line_1based_inclusive": int(recording["source_start_line_1based"] + row["end_index_exclusive"] - 1),
            "first_elapsed_seconds": row["first_timestamp"] - first,
            "last_elapsed_seconds": row["last_timestamp"] - first,
            "duration_seconds": row["last_timestamp"] - row["first_timestamp"],
            "attack_frames": row["attack_frames"],
        }
        for index, row in enumerate(clusters, 1)
    ]
    return profile, bins, cluster_rows, {
        "unadjusted_chronological_no_guard": naive,
        "unadjusted_chronological_with_guard": ordinary_guarded,
        "proposed_normal_gap_boundaries_with_guard": proposed,
    }

def aggregate_candidate(recordings):
    totals = {name: np.zeros(5, dtype=np.int64) for name in SPLITS}
    excluded = np.zeros(5, dtype=np.int64)
    crossings = 0
    cluster_counts = dict.fromkeys(SPLITS, 0)
    for recording in recordings:
        for split in recording["splits"]:
            totals[split["split"]] += np.array(list(split["class_counts"].values()), dtype=np.int64)
        excluded += np.array(list(recording["excluded_class_counts"].values()), dtype=np.int64)
        crossings += recording["inferred_attack_clusters_crossing_retained_splits"]
        for name in SPLITS:
            cluster_counts[name] += recording["inferred_attack_cluster_counts"][name]
    kept = sum(int(cc.sum()) for cc in totals.values())
    return {
        "splits": {
            name: {
                "frame_count": int(cc.sum()), "class_counts": named(cc),
                "all_five_classes_present": bool(np.all(cc > 0)),
                "fraction_of_retained_frames": float(cc.sum() / kept) if kept else 0.0,
            }
            for name, cc in totals.items()
        },
        "excluded_frame_count": int(excluded.sum()),
        "excluded_class_counts": named(excluded),
        "inferred_attack_clusters_crossing_retained_splits": crossings,
        "inferred_attack_cluster_counts": cluster_counts,
        "retained_frames": kept,
    }

def read_recording(root, recording):
    path = project_file(root, recording["path"])
    before = path.stat()
    if file_sha256(path) != recording["sha256"]:
        raise ValueError(f"Input SHA-256 mismatch: {path.name}")
    ts_parts, label_parts = [], []
    expected_line = int(recording["source_start_line_1based"])
    for chunk in pd.read_csv(
        path,
        usecols=["timestamp", "label", "source_line"],
        dtype={"timestamp": "float64", "label": "int64", "source_line": "int64"},
        float_precision="round_trip", chunksize=250_000,
    ):
        source_lines = chunk["source_line"].to_numpy()
        if not np.array_equal(source_lines, np.arange(expected_line, expected_line + len(chunk))):
            raise ValueError("Source-line order differs from the verified recording")
        expected_line += len(chunk)
        ts_parts.append(chunk["timestamp"].to_numpy(copy=True))
        label_parts.append(chunk["label"].to_numpy(copy=True))
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("Input changed during analysis")
    if expected_line != recording["source_end_line_1based_inclusive"] + 1:
        raise ValueError("Recording length differs from manifest")
    return np.concatenate(ts_parts), np.concatenate(label_parts)

def write_csv(path, rows, columns):
    with path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

def analyze_dataset(root, manifest_path, *, bin_seconds=30.0, episode_gap=1.0,
                    guard=1.0, max_shift_fraction=0.05):
    root = Path(root).resolve(strict=True)
    manifest_path = Path(manifest_path).resolve(strict=True)
    initial_manifest_hash = file_sha256(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["status"] != "verified" or manifest["label_mapping"] != LABELS:
        raise ValueError("A verified five-class manifest is required")
    started = datetime.now(BANGKOK)
    timer = time.perf_counter()
    profiles, all_bins, all_clusters = [], [], []
    candidate_recordings = {}
    for recording in manifest["recordings"]:
        timestamps, labels = read_recording(root, recording)
        profile, bins, clusters, candidates = analyze_arrays(
            recording, timestamps, labels, bin_seconds, episode_gap, guard, max_shift_fraction
        )
        profiles.append(profile)
        all_bins.extend(bins)
        all_clusters.extend(clusters)
        for key, candidate in candidates.items():
            candidate_recordings.setdefault(key, []).append(candidate)
        print(
            f"ANALYZED {recording['recording_id']}: {len(labels):,} frames, "
            f"{profile['inferred_attack_cluster_count']} inferred attack clusters",
            flush=True,
        )
        del timestamps, labels
    totals = np.sum(
        [np.array(list(row["class_counts"].values()), dtype=np.int64) for row in profiles], axis=0
    )
    if int(totals.sum()) != manifest["verification"]["verified_frames"]:
        raise ValueError("Analyzed frame total differs from verified input")
    if named(totals) != manifest["verification"]["verified_class_counts"]:
        raise ValueError("Analyzed class counts differ from verified input")
    if file_sha256(manifest_path) != initial_manifest_hash:
        raise ValueError("Manifest changed during analysis")
    aggregates = {key: aggregate_candidate(value) for key, value in candidate_recordings.items()}
    proposed_key = "proposed_normal_gap_boundaries_with_guard"
    proposed = aggregates[proposed_key]
    if not all(row["all_five_classes_present"] for row in proposed["splits"].values()):
        raise ValueError("Proposed split is missing a class")
    if proposed["retained_frames"] + proposed["excluded_frame_count"] != int(totals.sum()):
        raise ValueError("Proposal frame accounting failed")
    if proposed["excluded_class_counts"]["Normal"] != proposed["excluded_frame_count"]:
        raise ValueError("Proposed exclusions include attack frames")
    run_id = started.strftime("temporal_analysis_%Y%m%dT%H%M%S_%f")
    output_dir = root / "reports/data_quality" / run_id
    output_dir.mkdir(exist_ok=False)
    parameters = {
        "time_bin_seconds": bin_seconds,
        "nominal_time_fractions": {"train": 0.70, "validation": 0.15, "test": 0.15},
        "attack_cluster_gap_seconds": episode_gap,
        "guard_seconds_each_side_of_boundary": guard,
        "maximum_boundary_shift_fraction_of_recording_duration": max_shift_fraction,
        "boundary_selection": "Nearest eligible Normal gap, using its midpoint if the nominal cut is not safely inside it.",
        "status": "Engineering proposal; these values are not prescribed by the project document.",
    }
    limitations = [
        "No input files or dataset manifests were modified and no split files were produced.",
        "Cluster IDs are inferred from gaps between injected frames, not supplied physical intrusion IDs.",
        "The proposed 1-second guard is provisional: feature lookback and sequence context must be specified and checked before applying the split.",
        "Counts are frame counts; sequence counts will differ after context warmup and window selection.",
        "Evaluation would hold out later time intervals within recordings, not unseen vehicles or independent collection sessions.",
        "This analysis does not detect near-duplicate content with shifted timestamps.",
        "Label information is used only for split design and avoiding cluster cuts; no model or test performance is used.",
    ]
    proposal = {
        "status": "analysis_only_not_applied",
        "input_manifest": str(manifest_path), "input_manifest_sha256": initial_manifest_hash,
        "parameters": parameters,
        "aggregate_counts": proposed,
        "recording_intervals": candidate_recordings[proposed_key],
        "acceptance_checks": {
            "all_five_classes_in_each_split": True,
            "no_inferred_attack_cluster_shared_between_retained_splits": proposed["inferred_attack_clusters_crossing_retained_splits"] == 0,
            "all_attack_frames_preserved": True,
            "all_frame_counts_reconcile": True,
        },
        "required_before_applying": [
            "Review and freeze the protocol before training.",
            "Specify maximum feature lookback and sequence context; re-evaluate guard and boundary warmup as needed.",
            "Generate explicit split interval manifests and verify source-frame disjointness.",
            "Generate sequences only within each retained recording interval.",
        ],
        "limitations": limitations,
    }
    summary = {
        "analysis_id": run_id,
        "started_at": started.isoformat(), "finished_at": datetime.now(BANGKOK).isoformat(),
        "elapsed_seconds": round(time.perf_counter() - timer, 3),
        "python_version": platform.python_version(),
        "numpy_version": np.__version__, "pandas_version": pd.__version__,
        "script_sha256": file_sha256(Path(__file__)),
        "input_manifest": str(manifest_path), "input_manifest_sha256": initial_manifest_hash,
        "analyzed_frames": int(totals.sum()), "class_counts": named(totals),
        "normal_fraction": float(totals[0] / totals.sum()),
        "parameters": parameters,
        "recording_profiles": profiles,
        "candidate_comparisons": aggregates,
        "recommendation": {
            "candidate": proposed_key,
            "reason": "Chronological holdout with all classes, no inferred attack cluster shared across retained splits, and guards excluding only Normal frames.",
            "status": "proposal_only_not_applied",
        },
        "limitations": limitations,
    }
    write_json_new(output_dir / "summary.json", summary)
    write_json_new(output_dir / "split_proposal.json", proposal)
    write_csv(output_dir / "time_bins.csv", all_bins, [
        "recording_id", "bin_index", "start_elapsed_seconds", "end_elapsed_seconds",
        "frame_count", *LABELS, "attack_fraction",
    ])
    write_csv(output_dir / "attack_clusters.csv", all_clusters, [
        "recording_id", "cluster_index", "source_start_line_1based",
        "source_end_line_1based_inclusive", "first_elapsed_seconds",
        "last_elapsed_seconds", "duration_seconds", "attack_frames",
    ])
    split_rows = []
    for key, result in aggregates.items():
        for split, value in result["splits"].items():
            split_rows.append({
                "candidate": key, "split": split, "frame_count": value["frame_count"],
                **value["class_counts"],
                "fraction_of_retained_frames": value["fraction_of_retained_frames"],
            })
    write_csv(output_dir / "split_comparison.csv", split_rows, [
        "candidate", "split", "frame_count", *LABELS, "fraction_of_retained_frames",
    ])
    print("SUMMARY", output_dir / "summary.json", flush=True)
    print("PROPOSAL", output_dir / "split_proposal.json", flush=True)
    print("PROPOSED_COUNTS", json.dumps(proposed), flush=True)
    return summary, proposal

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--bin-seconds", type=float, default=30.0)
    parser.add_argument("--episode-gap-seconds", type=float, default=1.0)
    parser.add_argument("--guard-seconds", type=float, default=1.0)
    parser.add_argument("--max-cut-shift-fraction", type=float, default=0.05)
    args = parser.parse_args()
    analyze_dataset(
        ROOT, args.manifest, bin_seconds=args.bin_seconds,
        episode_gap=args.episode_gap_seconds, guard=args.guard_seconds,
        max_shift_fraction=args.max_cut_shift_fraction,
    )

if __name__ == "__main__":
    main()
