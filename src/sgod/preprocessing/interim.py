"""Apply a verified cleaning plan and exhaustively verify intermediate CSV files."""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import importlib.util
import io
import itertools
import json
from pathlib import Path
import platform
import re
import time

from .raw_can import class_label, parse_frame

LABELS = {"Normal": 0, "DoS": 1, "Fuzzy": 2, "Gear": 3, "RPM": 4}
HEADER = [
    "timestamp", "can_id", "dlc", *[f"data_{index}" for index in range(8)],
    "flag", "label", "source_file", "source_line", "recording_id",
]
BANGKOK = timezone(timedelta(hours=7))
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")

def file_sha256(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()

def write_json_new(path, value):
    with Path(path).open("x", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")

def project_file(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Path is outside project: {relative}")
    return path

def check_raw_hashes(root, plan):
    for filename, expected in plan["raw_file_sha256"].items():
        if Path(filename).name != filename:
            raise ValueError("Raw filename must not contain a directory")
        path = project_file(root, Path("data/raw") / filename)
        if file_sha256(path) != expected:
            raise ValueError(f"Raw SHA-256 mismatch: {filename}")

def load_plan(root, plan_path):
    plan_path = Path(plan_path).resolve(strict=True)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if plan["status"] != "verified_plan_only_not_applied":
        raise ValueError("A verified cleaning plan is required")
    if plan["label_mapping"] != LABELS:
        raise ValueError("Unexpected label mapping")
    audit_path = Path(plan["raw_audit_summary"]).resolve(strict=True)
    if file_sha256(audit_path) != plan["raw_audit_sha256"]:
        raise ValueError("Audit summary was modified after plan verification")
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    audited = {row["filename"]: row for row in audit["files"]}
    if set(audited) != set(plan["raw_file_sha256"]):
        raise ValueError("Plan and audit have different source files")
    for filename, row in audited.items():
        if row["sha256"] != plan["raw_file_sha256"][filename]:
            raise ValueError("Raw hashes disagree between audit and plan")
    keep = plan["keep_regions"]
    if not keep:
        raise ValueError("Plan contains no retained regions")
    keep_ids = [row["recording_id"] for row in keep]
    if len(set(keep_ids)) != len(keep_ids) or any(not SAFE_ID.fullmatch(v) for v in keep_ids):
        raise ValueError("Recording IDs must be unique safe filenames")
    redundant = set(plan["exclude_from_derived_data_only"]["redundant_recording_ids"])
    dropped = {}
    for group in plan["duplicate_recording_groups"]:
        if not group["all_rows_byte_identical_including_flags"]:
            raise ValueError("Unverified duplicate group")
        if group["canonical_recording_id"] not in keep_ids:
            raise ValueError("Duplicate canonical recording is missing")
        for region in group["regions"]:
            if region["recording_id"] in redundant:
                if region["attack_frames"]:
                    raise ValueError("This cleaning plan must preserve all attack frames")
                dropped[region["recording_id"]] = region
    if set(dropped) != redundant or set(keep_ids) & redundant:
        raise ValueError("Duplicate exclusion IDs are inconsistent")
    spans = defaultdict(list)
    for region in [*keep, *dropped.values()]:
        filename = region["filename"]
        if filename not in audited:
            raise ValueError("Unknown raw source")
        start, end = region["start_line_1based"], region["end_line_1based_inclusive"]
        if not 1 <= start <= end or end - start + 1 != region["frame_count"]:
            raise ValueError("Invalid region boundaries")
        if region["frame_count"] != region["normal_frames"] + region["attack_frames"]:
            raise ValueError("Region class counts do not reconcile")
        if region["attack_class_id_if_flag_T"] not in LABELS.values():
            raise ValueError("Unknown source class")
        spans[filename].append((start, end))
    invalid = plan["exclude_from_derived_data_only"]["invalid_raw_rows"]
    for row in invalid:
        if row["filename"] not in audited:
            raise ValueError("Unknown invalid-row source")
        spans[row["filename"]].append((row["line_1based"], row["line_1based"]))
    for filename, row in audited.items():
        next_line = 1
        for start, end in sorted(spans[filename]):
            if start != next_line:
                raise ValueError(f"Uncovered or overlapping source lines: {filename}")
            next_line = end + 1
        if next_line != row["physical_lines"] + 1:
            raise ValueError("Plan does not cover the entire raw file")
    expected = plan["expected_counts"]
    counts = [0] * 5
    for region in keep:
        counts[0] += region["normal_frames"]
        counts[region["attack_class_id_if_flag_T"]] += region["attack_frames"]
    if counts != [expected["retained_class_counts"][name] for name in LABELS]:
        raise ValueError("Retained class counts disagree with region totals")
    if sum(counts) != expected["retained_frames"]:
        raise ValueError("Retained frame total is inconsistent")
    return plan, audit

def skip_physical_lines(handle, count):
    if sum(1 for _ in itertools.islice(handle, count)) != count:
        raise ValueError("Unexpected EOF before planned region")

def convert_region(raw_handle, output_path, region):
    counts = [0] * 5
    raw_digest = hashlib.sha256()
    previous = first = last = None
    start, end = region["start_line_1based"], region["end_line_1based_inclusive"]
    with output_path.open("xb") as compressed:
        with gzip.GzipFile(filename="", mode="wb", fileobj=compressed, mtime=0, compresslevel=1) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
                writer = csv.writer(text, lineterminator="\n")
                writer.writerow(HEADER)
                for line_number in range(start, end + 1):
                    raw_line = raw_handle.readline()
                    if not raw_line:
                        raise ValueError("Unexpected EOF within region")
                    raw_digest.update(raw_line)
                    frame = parse_frame(
                        raw_line.decode("utf-8-sig" if line_number == 1 else "utf-8"),
                        normal=region["attack_class_id_if_flag_T"] == 0,
                    )
                    timestamp, can_id, dlc, payload, flag = frame
                    label = class_label(flag, region["attack_class_id_if_flag_T"])
                    if previous is not None and not 0 < timestamp - previous <= 1.0:
                        raise ValueError("Recording is not continuous under the audited 1-second gap rule")
                    writer.writerow([
                        timestamp, can_id, dlc, *payload, flag, label,
                        region["filename"], line_number, region["recording_id"],
                    ])
                    counts[label] += 1
                    if first is None:
                        first = timestamp
                    previous = last = timestamp
    expected = [0] * 5
    expected[0] += region["normal_frames"]
    expected[region["attack_class_id_if_flag_T"]] += region["attack_frames"]
    if counts != expected or first != region["first_timestamp"] or last != region["last_timestamp"]:
        raise ValueError("Converted region disagrees with audit")
    return counts, raw_digest.hexdigest()

def independent_source_parser(root):
    # Use the previously audited parser for an independent full source read-back.
    path = project_file(root, "scripts/audit_raw_data.py")
    spec = importlib.util.spec_from_file_location("_sgod_independent_raw_audit", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.parse_record, file_sha256(path)

def open_interim_text(path):
    """Read a supported intermediate CSV format."""
    if path.name.endswith(".csv.gz"):
        return gzip.open(path, "rt", encoding="utf-8", newline="")
    if path.suffix == ".csv":
        return path.open("r", encoding="utf-8", newline="")
    raise ValueError("Unsupported intermediate CSV format")

def verify_dataset(root, manifest, plan):
    """Read every output frame and compare its values and provenance with raw."""
    source_parser, parser_sha = independent_source_parser(root)
    if manifest["independent_verifier_parser_sha256"] != parser_sha:
        raise ValueError("Independent source parser was modified")
    if manifest["label_mapping"] != LABELS or manifest["columns"] != HEADER:
        raise ValueError("Unexpected intermediate schema")
    regions = {row["recording_id"]: row for row in plan["keep_regions"]}
    if {row["recording_id"] for row in manifest["recordings"]} != set(regions):
        raise ValueError("Output recordings do not match plan")
    if len(manifest["recordings"]) != len(regions):
        raise ValueError("Duplicate output recording entry")
    all_counts = [0] * 5
    checked = 0
    records = []
    for output in manifest["recordings"]:
        region = regions[output["recording_id"]]
        path = project_file(root, output["path"])
        if file_sha256(path) != output["sha256"]:
            raise ValueError(f"Output SHA-256 mismatch: {path.name}")
        counts = [0] * 5
        raw_digest = hashlib.sha256()
        previous = None
        with (root / "data/raw" / region["filename"]).open("rb") as raw_handle:
            skip_physical_lines(raw_handle, region["start_line_1based"] - 1)
            with open_interim_text(path) as handle:
                reader = csv.reader(handle)
                if next(reader, None) != HEADER:
                    raise ValueError("Output header mismatch")
                for line_number in range(region["start_line_1based"], region["end_line_1based_inclusive"] + 1):
                    row = next(reader, None)
                    raw_line = raw_handle.readline()
                    if row is None or not raw_line or len(row) != len(HEADER):
                        raise ValueError("Missing or malformed output/source row")
                    raw_digest.update(raw_line)
                    timestamp, can_id, dlc, payload, flag = source_parser(
                        raw_line.decode("utf-8-sig" if line_number == 1 else "utf-8").strip(),
                        region["attack_class_id_if_flag_T"] == 0,
                    )
                    # Deliberately do not call conversion's class_label here.
                    label = 0 if flag == "R" else region["attack_class_id_if_flag_T"]
                    expected = (
                        timestamp, can_id, dlc, *payload, flag, label,
                        region["filename"], line_number, region["recording_id"],
                    )
                    actual = (
                        float(row[0]), *(int(value) for value in row[1:11]),
                        row[11], int(row[12]), row[13], int(row[14]), row[15],
                    )
                    if actual != expected:
                        raise ValueError(
                            f"Output differs from raw at {region['filename']}:{line_number}"
                        )
                    if previous is not None and not 0 < timestamp - previous <= 1.0:
                        raise ValueError("Output recording continuity check failed")
                    previous = timestamp
                    counts[label] += 1
                    checked += 1
                if next(reader, None) is not None:
                    raise ValueError("Output has unexpected extra rows")
        if raw_digest.hexdigest() != output["raw_region_sha256"]:
            raise ValueError("Source region digest mismatch")
        expected_counts = [0] * 5
        expected_counts[0] += region["normal_frames"]
        expected_counts[region["attack_class_id_if_flag_T"]] += region["attack_frames"]
        if counts != expected_counts or counts != output["class_counts"] or sum(counts) != output["frame_count"]:
            raise ValueError("Verified region counts disagree")
        all_counts = [left + right for left, right in zip(all_counts, counts)]
        records.append({"recording_id": region["recording_id"], "verified_frames": sum(counts)})
        print(f"VERIFIED {region['recording_id']}: {sum(counts):,} frames against raw", flush=True)
    expected_counts = [plan["expected_counts"]["retained_class_counts"][name] for name in LABELS]
    if all_counts != expected_counts or checked != plan["expected_counts"]["retained_frames"]:
        raise ValueError("Dataset totals disagree with plan")
    return {
        "all_rows_compared_to_raw": True,
        "verified_frames": checked,
        "verified_class_counts": dict(zip(LABELS, all_counts)),
        "all_provenance_fields_verified": True,
        "recording_order_and_continuity_verified": True,
        "recordings": records,
    }

def convert_dataset(project_root, cleaning_plan, *, run_id=None):
    root = Path(project_root).resolve(strict=True)
    plan_path = Path(cleaning_plan).resolve(strict=True)
    plan, audit = load_plan(root, plan_path)
    check_raw_hashes(root, plan)
    started = datetime.now(BANGKOK)
    timer = time.perf_counter()
    run_id = run_id or started.strftime("interim_%Y%m%dT%H%M%S_%f")
    if not SAFE_ID.fullmatch(run_id):
        raise ValueError("Invalid run ID")
    dataset_dir = project_file(root, Path("data/interim") / run_id)
    dataset_dir.mkdir(exist_ok=False)
    _, parser_sha = independent_source_parser(root)
    manifest = {
        "schema_version": 1,
        "status": "candidate",
        "run_id": run_id,
        "created_at": started.isoformat(),
        "cleaning_plan": str(plan_path),
        "cleaning_plan_sha256": file_sha256(plan_path),
        "raw_file_sha256": plan["raw_file_sha256"],
        "label_mapping": LABELS,
        "columns": HEADER,
        "timestamp_unit": "seconds; numeric values preserve raw float64 precision",
        "can_id_and_payload_encoding": "decimal integers converted from hexadecimal",
        "missing_payload_bytes": "zero padded after DLC; original DLC retained",
        "source_line_numbering": "one-based physical raw-file lines",
        "recording_boundary_rule": "separate planned region per output; audited maximum gap of 1 second",
        "compression": "gzip level 1 with fixed mtime=0",
        "independent_verifier_parser_sha256": parser_sha,
        "python_version": platform.python_version(),
        "source_code_sha256": {
            "interim.py": file_sha256(Path(__file__)),
            "raw_can.py": file_sha256(Path(__file__).with_name("raw_can.py")),
        },
        "recordings": [],
        "exclusions": plan["exclude_from_derived_data_only"],
        "expected_counts": plan["expected_counts"],
    }
    try:
        grouped = defaultdict(list)
        for region in plan["keep_regions"]:
            grouped[region["filename"]].append(region)
        for filename, regions in grouped.items():
            regions.sort(key=lambda row: row["start_line_1based"])
            cursor = 0
            with (root / "data/raw" / filename).open("rb") as raw_handle:
                for region in regions:
                    skip_physical_lines(raw_handle, region["start_line_1based"] - cursor - 1)
                    path = dataset_dir / (region["recording_id"] + ".csv.gz")
                    counts, raw_digest = convert_region(raw_handle, path, region)
                    cursor = region["end_line_1based_inclusive"]
                    manifest["recordings"].append({
                        "recording_id": region["recording_id"],
                        "path": path.relative_to(root).as_posix(),
                        "source_file": filename,
                        "source_start_line_1based": region["start_line_1based"],
                        "source_end_line_1based_inclusive": region["end_line_1based_inclusive"],
                        "frame_count": sum(counts),
                        "class_counts": counts,
                        "raw_region_sha256": raw_digest,
                        "sha256": file_sha256(path),
                        "size_bytes": path.stat().st_size,
                    })
                    print(f"CONVERTED {region['recording_id']}: {sum(counts):,} frames", flush=True)
        manifest["verification"] = verify_dataset(root, manifest, plan)
        check_raw_hashes(root, plan)
        manifest["raw_files_unchanged"] = True
        manifest["status"] = "verified"
        manifest["finished_at"] = datetime.now(BANGKOK).isoformat()
        manifest["elapsed_seconds"] = round(time.perf_counter() - timer, 3)
        report_path = project_file(root, Path("reports/data_quality") / (run_id + ".json"))
        manifest_path = project_file(root, Path("data/manifests") / (run_id + ".json"))
        report = {
            "run_id": run_id,
            "status": "passed",
            "dataset_directory": str(dataset_dir),
            "manifest_path": str(manifest_path),
            "raw_files_unchanged": True,
            "verification": manifest["verification"],
            "excluded_redundant_frames": plan["expected_counts"]["redundant_normal_copies"],
            "excluded_invalid_lines": plan["expected_counts"]["invalid_physical_lines"],
            "elapsed_seconds": manifest["elapsed_seconds"],
            "scope": "Intermediate conversion only; no split, feature engineering, scaling or training.",
        }
        write_json_new(report_path, report)
        write_json_new(manifest_path, manifest)
        write_json_new(dataset_dir / "manifest.json", manifest)
        print("MANIFEST", manifest_path, flush=True)
        print("REPORT", report_path, flush=True)
        return manifest
    except Exception as exc:
        write_json_new(dataset_dir / "FAILED.json", {
            "status": "failed", "error": str(exc),
            "note": "Incomplete output. No verified dataset manifest was produced.",
        })
        raise

def verify_saved_manifest(project_root, manifest_path):
    root = Path(project_root).resolve(strict=True)
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    if manifest["status"] != "verified":
        raise ValueError("Manifest is not verified")
    plan_path = Path(manifest["cleaning_plan"])
    if file_sha256(plan_path) != manifest["cleaning_plan_sha256"]:
        raise ValueError("Cleaning plan was modified")
    plan, _ = load_plan(root, plan_path)
    if manifest["raw_file_sha256"] != plan["raw_file_sha256"]:
        raise ValueError("Raw hashes in manifest disagree with cleaning plan")
    check_raw_hashes(root, plan)
    result = verify_dataset(root, manifest, plan)
    check_raw_hashes(root, plan)
    return result
