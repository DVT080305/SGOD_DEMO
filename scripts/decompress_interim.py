"""Losslessly expand a verified intermediate run to ordinary CSV; keep gzip originals."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from sgod.preprocessing.interim import file_sha256, project_file, write_json_new

CHUNK_BYTES = 4 * 1024 * 1024
BANGKOK = timezone(timedelta(hours=7))

def compare_plain_with_gzip(source, destination, columns, expected_frames):
    digest = hashlib.sha256()
    size = line_breaks = 0
    first = b""
    last_byte = b""
    with gzip.open(source, "rb") as compressed, destination.open("rb") as plain:
        while True:
            expected = compressed.read(CHUNK_BYTES)
            actual = plain.read(CHUNK_BYTES)
            if actual != expected:
                raise ValueError(f"Existing CSV differs from gzip content: {destination.name}")
            if not expected:
                break
            digest.update(actual)
            size += len(actual)
            line_breaks += actual.count(b"\n")
            if not first:
                first = actual.split(b"\n", 1)[0]
            last_byte = actual[-1:]
    if first != ",".join(columns).encode("utf-8"):
        raise ValueError("CSV header does not match verified schema")
    # Existing canonical CSV writer uses one newline per row and no multiline fields.
    if last_byte != b"\n" or line_breaks - 1 != expected_frames:
        raise ValueError("CSV frame count differs from verified manifest")
    return {"sha256": digest.hexdigest(), "size_bytes": size, "verified_frames": line_breaks - 1}

def replace_manifest(root, path, content):
    target = project_file(root, path.relative_to(root))
    temporary = project_file(root, path.relative_to(root).with_name(path.name + ".tmp_" + uuid.uuid4().hex))
    write_json_new(temporary, content)
    # Both resolved file paths have been checked to remain inside this project.
    os.replace(temporary, target)

def decompress_dataset(project_root, manifest_path):
    root = Path(project_root).resolve(strict=True)
    manifest_path = Path(manifest_path).resolve(strict=True)
    if not manifest_path.is_relative_to(root / "data/manifests"):
        raise ValueError("Use the project data/manifests copy of the run manifest")
    original_bytes = manifest_path.read_bytes()
    original = json.loads(original_bytes)
    if original["status"] != "verified" or not original["verification"]["all_rows_compared_to_raw"]:
        raise ValueError("A previously verified run is required")
    tasks = []
    for row in original["recordings"]:
        source = project_file(root, row["path"])
        if not source.name.endswith(".csv.gz"):
            raise ValueError("Manifest must reference gzip CSV files")
        if not source.is_relative_to(root / "data/interim"):
            raise ValueError("Only intermediate files may be decompressed")
        if file_sha256(source) != row["sha256"]:
            raise ValueError(f"Gzip SHA-256 mismatch: {source.name}")
        destination = source.with_suffix("")
        if destination.is_symlink():
            raise ValueError("CSV destination must not be a symlink")
        tasks.append((row, source, destination))
    if not tasks or len({source.parent for _, source, _ in tasks}) != 1:
        raise ValueError("Expected one intermediate dataset directory")
    local_manifest = tasks[0][1].parent / "manifest.json"
    local_bytes = local_manifest.read_bytes()
    if json.loads(local_bytes) != original:
        raise ValueError("Dataset and project manifests disagree")
    started = datetime.now(BANGKOK)
    conversion_id = started.strftime("csv_decompress_%Y%m%dT%H%M%S_%f")
    converted = copy.deepcopy(original)
    results = []
    for target_row, (old_row, source, destination) in zip(converted["recordings"], tasks):
        if not destination.exists():
            with gzip.open(source, "rb") as compressed, destination.open("xb") as plain:
                while chunk := compressed.read(CHUNK_BYTES):
                    plain.write(chunk)
        verified = compare_plain_with_gzip(
            source, destination, original["columns"], old_row["frame_count"]
        )
        if file_sha256(source) != old_row["sha256"]:
            raise ValueError("Gzip source changed during decompression")
        target_row["compressed_source"] = {
            "path": old_row["path"], "sha256": old_row["sha256"],
            "size_bytes": old_row["size_bytes"],
        }
        target_row["path"] = destination.relative_to(root).as_posix()
        target_row["sha256"] = verified["sha256"]
        target_row["size_bytes"] = verified["size_bytes"]
        results.append({
            "recording_id": old_row["recording_id"],
            "csv_path": target_row["path"],
            "csv_sha256": verified["sha256"],
            "csv_size_bytes": verified["size_bytes"],
            "verified_frames": verified["verified_frames"],
            "all_decompressed_bytes_identical": True,
            "gzip_source_unchanged": True,
        })
        print(
            f"CSV VERIFIED {destination.name}: {verified['verified_frames']:,} frames, "
            f"{verified['size_bytes']:,} bytes",
            flush=True,
        )
    verified_frames = sum(row["verified_frames"] for row in results)
    if verified_frames != original["verification"]["verified_frames"]:
        raise ValueError("Converted frame total differs from verified run")
    if manifest_path.read_bytes() != original_bytes or local_manifest.read_bytes() != local_bytes:
        raise ValueError("Manifest changed concurrently; refusing to replace it")
    backup_path = root / "data/manifests" / (
        original["run_id"] + "_gzip_before_" + conversion_id + ".json"
    )
    with backup_path.open("xb") as backup:
        backup.write(original_bytes)
    report_path = root / "reports/data_quality" / (conversion_id + ".json")
    converted["compression"] = "none (ordinary UTF-8 CSV)"
    converted["format_conversion"] = {
        "conversion_id": conversion_id,
        "converted_at": datetime.now(BANGKOK).isoformat(),
        "script_sha256": file_sha256(Path(__file__)),
        "original_manifest_backup": backup_path.relative_to(root).as_posix(),
        "original_manifest_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "report_path": report_path.relative_to(root).as_posix(),
        "all_csv_bytes_identical_to_verified_gzip_contents": True,
        "previous_raw_verification_preserved_through_lossless_decompression": True,
        "gzip_originals_retained": True,
    }
    replace_manifest(root, manifest_path, converted)
    replace_manifest(root, local_manifest, converted)
    report = {
        "conversion_id": conversion_id, "status": "passed",
        "started_at": started.isoformat(),
        "finished_at": datetime.now(BANGKOK).isoformat(),
        "run_id": original["run_id"],
        "recordings": results,
        "verified_frames": verified_frames,
        "csv_total_bytes": sum(row["csv_size_bytes"] for row in results),
        "gzip_originals_retained": True,
        "raw_files_not_modified": True,
        "manifest_paths_updated": [
            manifest_path.relative_to(root).as_posix(),
            local_manifest.relative_to(root).as_posix(),
        ],
        "original_manifest_backup": backup_path.relative_to(root).as_posix(),
    }
    write_json_new(report_path, report)
    print("REPORT", report_path, flush=True)
    print("CSV_TOTAL_BYTES", report["csv_total_bytes"], flush=True)
    return converted

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    decompress_dataset(ROOT, args.manifest)

if __name__ == "__main__":
    main()
