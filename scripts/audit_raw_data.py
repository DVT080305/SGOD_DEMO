"""Read-only raw CAN audit. No cleaning, split creation, or training."""
from __future__ import annotations

import argparse
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import platform
import re
import struct
import time

FILES = {
    "DoS_dataset.csv": "DoS",
    "Fuzzy_dataset.csv": "Fuzzy",
    "gear_dataset.csv": "Gear",
    "RPM_dataset.csv": "RPM",
    "normal_run_data.txt": "Normal",
}
NORMAL_PATTERN = re.compile(
    r"^Timestamp:\s+(\d+\.\d+)\s+ID:\s+([0-9A-Fa-f]+)\s+"
    r"(\S+)\s+DLC:\s+(\d+)\s*(.*)$"
)
HEX_BYTE = re.compile(r"^[0-9A-Fa-f]{2}$")
HEX_ID = re.compile(r"^[0-9A-Fa-f]{1,8}$")
TAIL_ROWS = 4096
MAX_EXAMPLES = 10
BANGKOK = timezone(timedelta(hours=7))
RECORD = struct.Struct("<dIB8B")

def parse_record(text, normal):
    if normal:
        match = NORMAL_PATTERN.fullmatch(text)
        if not match:
            raise ValueError("normal_text_format")
        ts_text, id_text, extra, dlc_text, payload_text = match.groups()
        if extra != "000":
            raise ValueError("unexpected_normal_extra_field")
        payload_texts = payload_text.split()
        flag = "R"
    else:
        fields = [field.strip() for field in text.split(",")]
        if len(fields) < 4:
            raise ValueError("csv_column_count")
        ts_text, id_text, dlc_text = fields[:3]
        payload_texts, flag = fields[3:-1], fields[-1]
    try:
        timestamp = float(ts_text)
    except ValueError:
        raise ValueError("invalid_timestamp")
    if not math.isfinite(timestamp) or timestamp < 0:
        raise ValueError("nonfinite_or_negative_timestamp")
    if not HEX_ID.fullmatch(id_text):
        raise ValueError("invalid_can_id_hex")
    can_id = int(id_text, 16)
    if can_id > 0x1FFFFFFF:
        raise ValueError("can_id_exceeds_29_bits")
    try:
        dlc = int(dlc_text)
    except ValueError:
        raise ValueError("invalid_dlc")
    if not 0 <= dlc <= 8:
        raise ValueError("dlc_out_of_range")
    if len(payload_texts) < dlc:
        raise ValueError("payload_shorter_than_dlc")
    if len(payload_texts) > dlc:
        if len(payload_texts) != 8 or any(payload_texts[dlc:]):
            raise ValueError("unexpected_payload_columns")
    payload_texts = payload_texts[:dlc]
    if any(not HEX_BYTE.fullmatch(value) for value in payload_texts):
        raise ValueError("invalid_payload_hex_byte")
    if flag not in ("R", "T"):
        raise ValueError("unknown_flag")
    payload = [int(value, 16) for value in payload_texts] + [0] * (8 - dlc)
    return timestamp, can_id, dlc, payload, flag

def audit_file(path, attack_class):
    before = path.stat()
    file_hash = hashlib.sha256()
    normalized_hash = hashlib.sha256()
    errors = Counter()
    error_examples = []
    flags, dlcs, ids, attack_ids = Counter(), Counter(), Counter(), Counter()
    segments = []
    segment = None
    tail = deque(maxlen=TAIL_ROWS)
    first_time = last_time = previous_time = None
    duplicate_time = negative_jumps = large_gaps = 0
    gap_examples = []
    valid = total = 0
    start = time.perf_counter()
    with path.open("rb") as handle:
        for total, line in enumerate(handle, 1):
            file_hash.update(line)
            try:
                text = line.decode("utf-8-sig" if total == 1 else "utf-8").strip()
                if not text:
                    raise ValueError("blank_line")
                timestamp, can_id, dlc, payload, flag = parse_record(
                    text, attack_class == "Normal"
                )
            except (ValueError, UnicodeDecodeError) as exc:
                reason = str(exc)
                errors[reason] += 1
                if len(error_examples) < MAX_EXAMPLES:
                    error_examples.append({
                        "line_1based": total,
                        "reason": reason,
                        "text": line[:220].decode("utf-8", errors="replace").rstrip(),
                    })
                # An invalid row must break future sequence continuity.
                previous_time = None
                segment = None
                tail.clear()
                continue
            valid += 1
            flags[flag] += 1
            dlcs[dlc] += 1
            ids[can_id] += 1
            if flag == "T":
                attack_ids[can_id] += 1
            if first_time is None:
                first_time = timestamp
            delta = None if previous_time is None else timestamp - previous_time
            if delta is not None:
                duplicate_time += int(delta == 0)
                negative_jumps += int(delta < 0)
                large_gaps += int(delta > 1.0)
                if (delta < 0 or delta > 1.0) and len(gap_examples) < MAX_EXAMPLES:
                    gap_examples.append({
                        "previous_line_1based": total - 1,
                        "line_1based": total,
                        "previous_timestamp": previous_time,
                        "timestamp": timestamp,
                        "delta_seconds": delta,
                    })
            if segment is None or delta is None or delta < 0 or delta > 1.0:
                segment = {
                    "start_line_1based": total,
                    "end_line_1based_inclusive": total,
                    "first_timestamp": timestamp,
                    "last_timestamp": timestamp,
                    "normal_frames": 0,
                    "attack_frames": 0,
                }
                segments.append(segment)
            segment["end_line_1based_inclusive"] = total
            segment["last_timestamp"] = timestamp
            segment["normal_frames" if flag == "R" else "attack_frames"] += 1
            canonical = RECORD.pack(timestamp, can_id, dlc, *payload)
            # Tail identity deliberately excludes label and source filename.
            tail.append(canonical)
            normalized_hash.update(canonical)
            normalized_hash.update(flag.encode("ascii"))
            previous_time = last_time = timestamp
            if total % 1_000_000 == 0:
                print(f"{path.name}: {total:,} rows checked", flush=True)
    after = path.stat()
    unchanged = before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
    result = {
        "filename": path.name,
        "attack_class": attack_class,
        "size_bytes": after.st_size,
        "sha256": file_hash.hexdigest(),
        "normalized_records_with_flags_sha256": normalized_hash.hexdigest(),
        "unchanged_during_audit": unchanged,
        "physical_lines": total,
        "valid_records": valid,
        "invalid_records": sum(errors.values()),
        "invalid_reasons": dict(errors),
        "invalid_examples": error_examples,
        "flag_counts": dict(flags),
        "dlc_counts": dict(sorted(dlcs.items())),
        "distinct_can_ids": len(ids),
        "can_id_min": min(ids) if ids else None,
        "can_id_max": max(ids) if ids else None,
        "attack_can_id_top10": [
            {"can_id_hex": f"{key:04x}", "frames": count}
            for key, count in attack_ids.most_common(10)
        ],
        "first_timestamp": first_time,
        "last_timestamp": last_time,
        "equal_consecutive_timestamps": duplicate_time,
        "negative_timestamp_jumps": negative_jumps,
        "time_gaps_over_1s": large_gaps,
        "time_gap_examples": gap_examples,
        "segments_using_1s_gap": segments,
        "tail_valid_contiguous_rows": len(tail),
        "tail_records_without_flags_sha256": hashlib.sha256(b"".join(tail)).hexdigest(),
        "elapsed_seconds": round(time.perf_counter() - start, 3),
    }
    print(
        f"DONE {path.name}: lines={total:,}, valid={valid:,}, "
        f"invalid={result['invalid_records']:,}, segments={len(segments)}",
        flush=True,
    )
    return result

def write_new_json(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    root = args.project_root.resolve(strict=True)
    raw = root / "data" / "raw"
    missing = [name for name in FILES if not (raw / name).is_file()]
    if missing:
        raise SystemExit(f"Missing files: {missing}")
    started = datetime.now(BANGKOK)
    run_id = started.strftime("raw_audit_%Y%m%dT%H%M%S_%f")
    report_dir = root / "reports" / "data_quality" / run_id
    report_dir.mkdir(parents=True, exist_ok=False)
    manifest_path = root / "data" / "manifests" / (run_id + ".json")
    records = []
    for filename, attack_class in FILES.items():
        result = audit_file(raw / filename, attack_class)
        records.append(result)
        write_new_json(report_dir / (filename + ".audit.json"), result)
    shared_tails = []
    for index, left in enumerate(records):
        for right in records[index + 1:]:
            if (
                left["tail_valid_contiguous_rows"] == TAIL_ROWS
                and right["tail_valid_contiguous_rows"] == TAIL_ROWS
                and left["tail_records_without_flags_sha256"]
                    == right["tail_records_without_flags_sha256"]
            ):
                shared_tails.append({
                    "left": left["filename"],
                    "right": right["filename"],
                    "identical_last_valid_rows": TAIL_ROWS,
                    "method": "SHA-256 of normalized timestamp, CAN ID, DLC and payload; labels excluded",
                })
    manifest = {
        "run_id": run_id,
        "started_at": started.isoformat(),
        "finished_at": datetime.now(BANGKOK).isoformat(),
        "python_version": platform.python_version(),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "raw_files": [
            {key: row[key] for key in (
                "filename", "size_bytes", "sha256", "physical_lines",
                "valid_records", "invalid_records", "unchanged_during_audit"
            )}
            for row in records
        ],
    }
    write_new_json(manifest_path, manifest)
    summary = {
        **manifest,
        "files": records,
        "identical_tail_pairs": shared_tails,
        "full_cross_file_deduplication_done": False,
        "scope": "Full format/label/timestamp scan and file SHA-256; tail comparison only for cross-file content.",
        "no_raw_files_modified": all(row["unchanged_during_audit"] for row in records),
        "ready_to_split": False,
        "next_step": "Review invalid rows, session boundaries and shared content before deciding the split.",
    }
    write_new_json(report_dir / "summary.json", summary)
    print("REPORT", report_dir / "summary.json", flush=True)
    print("MANIFEST", manifest_path, flush=True)
    print("SHARED_TAIL_PAIRS", json.dumps(shared_tails), flush=True)
    print("RAW_FILES_UNCHANGED", summary["no_raw_files_modified"], flush=True)

if __name__ == "__main__":
    main()
