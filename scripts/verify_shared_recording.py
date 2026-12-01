"""Verify complete shared raw recordings and write an evidence-based cleaning plan.

This script reads raw files and the previous full audit. It never cleans,
rewrites, splits, scales or trains on the data.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import itertools
import json
from pathlib import Path
import platform
import time

BANGKOK = timezone(timedelta(hours=7))
LABELS = {"Normal": 0, "DoS": 1, "Fuzzy": 2, "Gear": 3, "RPM": 4}

def sha256_file(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()

def compare_regions(raw_dir, regions):
    """Compare every byte of every full row in equally sized regions."""
    lengths = {
        row["end_line_1based_inclusive"] - row["start_line_1based"] + 1
        for row in regions
    }
    if len(lengths) != 1 or not lengths or next(iter(lengths)) <= 0:
        raise ValueError("Candidate regions must have the same positive length")
    length = next(iter(lengths))
    digests = [hashlib.sha256() for _ in regions]
    normal_frames = 0
    with ExitStack() as stack:
        streams = []
        for row in regions:
            stream = stack.enter_context((raw_dir / row["filename"]).open("rb"))
            # Consume physical lines; raw line numbers are always one-based.
            consumed = sum(1 for _ in itertools.islice(stream, row["start_line_1based"] - 1))
            if consumed != row["start_line_1based"] - 1:
                raise ValueError("Unexpected EOF before candidate region")
            streams.append(stream)
        for offset in range(length):
            lines = [stream.readline() for stream in streams]
            if any(not line for line in lines):
                raise ValueError(f"Unexpected EOF at candidate offset {offset}")
            if any(line != lines[0] for line in lines[1:]):
                raise ValueError(
                    f"Candidate recordings differ at zero-based offset {offset}; "
                    "no duplicate-removal plan may be generated"
                )
            for digest, line in zip(digests, lines):
                digest.update(line)
            normal_frames += int(lines[0].rstrip().rsplit(b",", 1)[-1].strip() == b"R")
    return {
        "verified_rows": length,
        "all_rows_byte_identical_including_flags": True,
        "verified_normal_frames": normal_frames,
        "regions": [
            {**region, "raw_region_sha256": digest.hexdigest()}
            for region, digest in zip(regions, digests)
        ],
    }

def interval_overlaps(regions):
    overlaps = []
    for index, left in enumerate(regions):
        for right in regions[index + 1:]:
            if max(left["first_timestamp"], right["first_timestamp"]) <= min(
                left["last_timestamp"], right["last_timestamp"]
            ):
                overlaps.append({
                    "left": left["recording_id"],
                    "right": right["recording_id"],
                })
    return overlaps

def write_json_new(path, content):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(content, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--audit-summary", type=Path, required=True)
    parser.add_argument("--requirements-docx", type=Path)
    args = parser.parse_args()
    root = args.project_root.resolve(strict=True)
    audit_path = args.audit_summary.resolve(strict=True)
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    if not audit["no_raw_files_modified"] or len(audit["files"]) != 5:
        raise ValueError("Expected the completed five-file raw audit")
    raw = root / "data" / "raw"
    started = datetime.now(BANGKOK)
    timer = time.perf_counter()
    file_stats = {}
    for row in audit["files"]:
        path = raw / row["filename"]
        before = path.stat()
        actual_hash = sha256_file(path)
        after = path.stat()
        if (
            actual_hash != row["sha256"]
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
        ):
            raise ValueError(f"Raw file changed since audit: {path.name}")
        file_stats[path.name] = (after.st_size, after.st_mtime_ns)
        if row["negative_timestamp_jumps"] or row["equal_consecutive_timestamps"]:
            raise ValueError("Timestamp uniqueness proof requires strictly increasing valid timestamps")
        print(f"HASH VERIFIED {path.name}", flush=True)

    regions = []
    by_interval = defaultdict(list)
    invalid_rows = []
    original_counts = [0] * len(LABELS)
    for file_row in audit["files"]:
        filename = file_row["filename"]
        class_id = LABELS[file_row["attack_class"]]
        original_counts[0] += file_row["flag_counts"].get("R", 0)
        original_counts[class_id] += (
            file_row["flag_counts"].get("T", 0) if class_id else 0
        )
        if file_row["invalid_records"]:
            if file_row["invalid_records"] != len(file_row["invalid_examples"]):
                raise ValueError("Invalid-row list is incomplete; cannot generate an exact exclusion plan")
            invalid_rows.extend(
                {"filename": filename, **example} for example in file_row["invalid_examples"]
            )
        for index, segment in enumerate(file_row["segments_using_1s_gap"], 1):
            count = segment["end_line_1based_inclusive"] - segment["start_line_1based"] + 1
            if count != segment["normal_frames"] + segment["attack_frames"]:
                raise ValueError("Non-contiguous source lines in audited region")
            region = {
                "recording_id": f"{Path(filename).stem}_segment_{index}",
                "filename": filename,
                "attack_class_id_if_flag_T": class_id,
                **segment,
                "frame_count": count,
            }
            regions.append(region)
            key = (region["first_timestamp"], region["last_timestamp"], count)
            by_interval[key].append(region)

    candidate_groups = [value for value in by_interval.values() if len(value) > 1]
    if not candidate_groups:
        raise ValueError("No shared-recording candidate found; inspect the audit manually")
    groups = []
    removed_ids = set()
    dropped_counts = [0] * len(LABELS)
    for candidates in candidate_groups:
        candidates.sort(key=lambda row: (row["filename"], row["start_line_1based"]))
        print(
            f"VERIFY COMPLETE REGION {candidates[0]['frame_count']:,} rows "
            f"in {len(candidates)} files",
            flush=True,
        )
        verified = compare_regions(raw, candidates)
        if verified["verified_normal_frames"] != verified["verified_rows"]:
            raise ValueError("This plan only consolidates verified all-Normal shared recordings")
        canonical = candidates[0]
        for alias in candidates[1:]:
            removed_ids.add(alias["recording_id"])
            dropped_counts[0] += alias["frame_count"]
        groups.append({
            **verified,
            "canonical_recording_id": canonical["recording_id"],
            "canonical_filename": canonical["filename"],
            "redundant_recording_ids": [row["recording_id"] for row in candidates[1:]],
            "policy": "Keep one complete copy as a separate Normal recording; retain provenance of every alias.",
        })

    retained = [row for row in regions if row["recording_id"] not in removed_ids]
    overlaps = interval_overlaps(retained)
    if overlaps:
        raise ValueError(f"Further overlapping timestamp ranges require investigation: {overlaps}")
    expected_counts = [
        count - dropped for count, dropped in zip(original_counts, dropped_counts)
    ]
    expected_frames = sum(row["frame_count"] for row in retained)
    if expected_frames != sum(expected_counts):
        raise ValueError("Cleaning-plan counts do not reconcile")
    if expected_counts[1:] != original_counts[1:]:
        raise ValueError("Unexpected loss of attack frames")
    final_hashes = {}
    for row in audit["files"]:
        path = raw / row["filename"]
        actual_hash = sha256_file(path)
        stat = path.stat()
        if actual_hash != row["sha256"] or (stat.st_size, stat.st_mtime_ns) != file_stats[path.name]:
            raise ValueError(f"Raw file changed during verification: {path.name}")
        final_hashes[path.name] = actual_hash

    run_id = started.strftime("raw_duplicates_%Y%m%dT%H%M%S_%f")
    plan_path = root / "data" / "manifests" / (run_id + "_cleaning_plan.json")
    report_path = root / "reports" / "data_quality" / (run_id + ".json")
    requirements = None
    if args.requirements_docx:
        requirements = {
            "path": str(args.requirements_docx.resolve(strict=True)),
            "sha256": sha256_file(args.requirements_docx),
            "relevant_sections": [
                "1. Tong quan va muc tieu de tai",
                "2. Tang du lieu va Nut bien",
                "3. Giai doan 1 va Giai doan 2",
            ],
            "explicit_requirements": [
                "Preprocess CAN time series and extract features for local models.",
                "Build a normalized input pipeline for deep learning.",
                "Build a baseline IDS and a multi-node FL simulation.",
            ],
            "engineering_choices_not_prescribed_by_document": [
                "Consolidate exact duplicate recordings before dataset splitting.",
                "Use five class IDs: Normal=0, DoS=1, Fuzzy=2, Gear=3, RPM=4.",
                "Preserve source line numbers, recording IDs and raw-file hashes.",
                "Do not impose the previous pipeline's 7.4-million-frame subset.",
            ],
        }
    plan = {
        "plan_id": run_id,
        "status": "verified_plan_only_not_applied",
        "created_at": datetime.now(BANGKOK).isoformat(),
        "raw_audit_summary": str(audit_path),
        "raw_audit_sha256": sha256_file(audit_path),
        "raw_file_sha256": final_hashes,
        "requirements_alignment": requirements,
        "label_mapping": LABELS,
        "label_rule": "R -> Normal (0); T -> attack class associated with source file. Do not label every row in an attack file as an attack.",
        "keep_regions": retained,
        "duplicate_recording_groups": groups,
        "exclude_from_derived_data_only": {
            "redundant_recording_ids": sorted(removed_ids),
            "invalid_raw_rows": invalid_rows,
        },
        "expected_counts": {
            "valid_raw_frames_including_duplicates": sum(original_counts),
            "redundant_normal_copies": sum(dropped_counts),
            "invalid_physical_lines": len(invalid_rows),
            "retained_frames": expected_frames,
            "retained_class_counts": {
                name: expected_counts[class_id] for name, class_id in LABELS.items()
            },
            "all_attack_frames_preserved": expected_counts[1:] == original_counts[1:],
        },
        "future_conversion_requirements": [
            "Never rewrite the raw input files.",
            "Each derived frame must retain source filename, one-based source line and recording ID.",
            "Keep the canonical shared Normal recording separate from the DoS primary recording.",
            "Convert CAN ID and payload from hexadecimal; preserve DLC and original R/T flag.",
            "Represent absent payload bytes consistently and retain DLC to identify padding.",
            "Do not connect sequences across recording boundaries, removed rows or future split boundaries.",
            "Decide and verify the split before fitting any scaler; fit scaler on Train only.",
        ],
        "not_done": [
            "No intermediate or processed dataset created.",
            "No Train/Validation/Test split or client partition selected.",
            "No scaler fitted, features generated or model trained.",
            "No detection of similar content with shifted timestamps.",
            "Raw-file SHA-256 provenance does not implement the project's blockchain weight-verification requirement.",
        ],
    }
    report = {
        "run_id": run_id,
        "started_at": started.isoformat(),
        "finished_at": datetime.now(BANGKOK).isoformat(),
        "elapsed_seconds": round(time.perf_counter() - timer, 3),
        "python_version": platform.python_version(),
        "script_sha256": sha256_file(Path(__file__)),
        "raw_hashes_match_previous_full_audit": True,
        "raw_hashes_verified_again_after_comparison": True,
        "duplicate_recording_groups": groups,
        "remaining_recording_timestamp_ranges_overlap": overlaps,
        "exact_frame_duplicate_scope": "Identity includes absolute timestamp. Strictly increasing timestamps within each audited file, byte-identical shared regions, and disjoint retained timestamp ranges exclude other exact frame duplicates under this definition.",
        "cleaning_plan_path": str(plan_path),
        "expected_counts": plan["expected_counts"],
        "requirements_alignment": requirements,
        "raw_files_unchanged": True,
        "plan_applied": False,
    }
    write_json_new(plan_path, plan)
    write_json_new(report_path, report)
    print("REPORT", report_path, flush=True)
    print("CLEANING_PLAN", plan_path, flush=True)
    print("EXPECTED_COUNTS", json.dumps(plan["expected_counts"]), flush=True)
    print("VERIFIED_SHARED_GROUPS", len(groups), flush=True)

if __name__ == "__main__":
    main()
