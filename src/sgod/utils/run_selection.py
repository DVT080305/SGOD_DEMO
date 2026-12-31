"""Locate accepted runs on this machine without editing checked-in configuration."""
from pathlib import Path
import hashlib
import json

def read_json(path):
    return Path(path).read_text(encoding="utf-8-sig")

def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def current_manifest(root, pointer_name="data/manifests/phase1_current.json"):
    root = Path(root).resolve()
    pointer = json.loads(read_json(root/pointer_name))
    path = (root/pointer["manifest"]).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Manifest must be inside the project")
    manifest = json.loads(read_json(path))
    if (pointer["status"] != "verified" or manifest["status"] != "verified"
            or sha256(path) != pointer["manifest_sha256"]):
        raise ValueError("Phase 1 pointer or manifest integrity mismatch")
    return pointer, manifest

def publish_phase1(root, manifest_path):
    root, path = Path(root).resolve(), Path(manifest_path).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Manifest must be inside the project")
    manifest = json.loads(read_json(path))
    if manifest["status"] != "verified":
        raise ValueError("Only verified Phase 1 data can be selected")
    value = dict(status="verified", run_id=manifest["run_id"],
                 manifest=path.relative_to(root).as_posix(), manifest_sha256=sha256(path))
    target = root/"data/manifests/phase1_current.json"
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(value, indent=2)+"\n", encoding="utf-8")
    temporary.replace(target)
    return value

def compatible_baselines(root, config):
    root = Path(root).resolve()
    pointer, _ = current_manifest(root, config["phase1_pointer"])
    model_hash = sha256(root/"src/sgod/models/cnn_1d.py")
    compatible = []
    for directory in sorted((root/"experiments").glob("baseline_full_*"), reverse=True):
        try:
            accepted = json.loads(read_json(directory/"acceptance.json"))
            provenance = json.loads(read_json(directory/"provenance.json"))
            baseline_config = json.loads(read_json(directory/"config.json"))
            if (accepted["status"] != "passed" or accepted["mode"] != "full"
                    or provenance["phase1_manifest_sha256"] != pointer["manifest_sha256"]
                    or provenance["source_sha256"]["src/sgod/models/cnn_1d.py"] != model_hash
                    or not (directory/"initial_weights.pt").is_file()):
                continue
            if any(baseline_config[key] != config[key] for key in
                   ("seed", "batch_size", "learning_rate", "weight_decay")):
                continue
            compatible.append(directory.relative_to(root).as_posix())
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return compatible

def select_baseline(root, config):
    compatible = compatible_baselines(root, config)
    if compatible:
        return compatible[0]
    raise ValueError("No compatible accepted full baseline. Run: python scripts/project.py baseline")
