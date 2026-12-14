"""Create immutable run inputs, start four containers, explicitly submit a Flower run."""
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import subprocess
import traceback
import numpy as np
import torch
from sgod.models.cnn_1d import CANConv1D
from sgod.utils.run_selection import select_baseline
from sgod.training.engine import class_weights
from sgod.training.baseline import project_path
from sgod.federated.common import (read_json, write_json, sha256, state_digest, validate_state,
                                   load_data)


def source_hashes(root):
    paths = [*root.glob("src/sgod/**/*.py"), root/"compose.yaml", root/"pyproject.toml",
             root/"infrastructure/docker/Dockerfile", root/".dockerignore",
             root/"scripts/run_federated.py", root/"requirements-federated.txt",
             root/"requirements-training.txt", root/"requirements.txt"]
    return {p.relative_to(root).as_posix(): sha256(p) for p in paths if p.is_file()}


def _resolve_chain_env(root):
    chain_cfg_path = root / "configs/blockchain.json"
    chain_enabled = False
    if chain_cfg_path.is_file():
        chain_cfg = read_json(chain_cfg_path)
        chain_enabled = bool(chain_cfg.get("enabled", False))

    env_dir = os.environ.get("SGOD_CHAIN_RUN_DIR")
    if env_dir:
        chain_dir = Path(env_dir).resolve()
    else:
        candidates = sorted((root / "experiments").glob("blockchain_network_*"))
        chain_dir = candidates[-1].resolve() if candidates else (
            root / "experiments/blockchain_network_20261214T081804_326507Z"
        )

    default_net = chain_dir.name.lower().replace("blockchain_network_", "sgod-chain-") + "_chain"
    chain_network = os.environ.get("SGOD_CHAIN_NETWORK", default_net)
    return chain_enabled, chain_dir.as_posix(), chain_network

def prepare(root, config_path, mode="smoke"):
    root = Path(root).resolve()
    config = read_json(config_path)
    if mode not in ("smoke", "full"):
        raise ValueError("Expected smoke or full mode")
    for key in ("seed", "batch_size", "threads", "rounds", "local_epochs",
                "connection_timeout_seconds", "round_timeout_seconds"):
        if type(config[key]) is not int or config[key] < 1:
            raise ValueError(f"{key} must be a positive integer")
    if (not np.isfinite(config["learning_rate"]) or config["learning_rate"] <= 0 or
            not np.isfinite(config["weight_decay"]) or config["weight_decay"] < 0):
        raise ValueError("Invalid optimizer configuration")
    if mode == "smoke" and config["local_epochs"] != 1:
        raise ValueError("One-round smoke uses exactly one local epoch")
    pointer = read_json(project_path(root, config["phase1_pointer"]))
    manifest_path = project_path(root, pointer["manifest"])
    if pointer["status"] != "verified" or sha256(manifest_path) != pointer["manifest_sha256"]:
        raise ValueError("Phase 1 manifest integrity mismatch")
    manifest = read_json(manifest_path)
    if manifest["status"] != "verified" or set(manifest["clients"]) != {"1","2","3"}:
        raise ValueError("Expected verified Phase 1 with exactly three clients")
    if config.get("baseline_run") in (None, "auto"):
        config["baseline_run"] = select_baseline(root, config)
    baseline = project_path(root, config["baseline_run"])
    accepted = read_json(baseline/"acceptance.json")
    provenance = read_json(baseline/"provenance.json")
    baseline_cfg = read_json(baseline/"config.json")
    if (accepted["status"] != "passed" or accepted["mode"] != "full" or
            provenance["phase1_manifest_sha256"] != pointer["manifest_sha256"]):
        raise ValueError("An accepted baseline on this Phase 1 dataset is required")
    for key in ("seed", "batch_size", "learning_rate", "weight_decay"):
        if baseline_cfg[key] != config[key]:
            raise ValueError(f"Baseline and FL must share {key}")
    model = CANConv1D()
    initial_path = baseline/"initial_weights.pt"
    initial = torch.load(initial_path, map_location="cpu", weights_only=True)
    validate_state(initial, model.state_dict())
    if provenance["source_sha256"]["src/sgod/models/cnn_1d.py"] != sha256(
            root/"src/sgod/models/cnn_1d.py"):
        raise ValueError("CNN source differs from baseline")
    names = ["Normal","DoS","Fuzzy","Gear","RPM"]
    train_counts = [manifest["splits"]["train"]["sequence_class_counts"][name] for name in names]
    client_counts = {cid:info["sequence_count"] for cid,info in manifest["clients"].items()}
    combined = [sum(info["sequence_class_counts"][name] for info in manifest["clients"].values())
                for name in names]
    if combined != train_counts or sum(client_counts.values()) != manifest["splits"]["train"]["sequence_count"]:
        raise ValueError("Client union counts differ from baseline Train pool")
    full_ids = []
    for info in manifest["clients"].values():
        path = project_path(root, info["path"])/"global_sequence_ids.npy"
        artifact = manifest["artifact_files"][path.relative_to(root).as_posix()]
        if sha256(path) != artifact["sha256"]:
            raise ValueError("Client global sequence ID integrity mismatch")
        full_ids.append(np.load(path, allow_pickle=False))
    if not np.array_equal(np.sort(np.concatenate(full_ids)), np.arange(sum(client_counts.values()))):
        raise ValueError("Client Train sequence assignments overlap or are incomplete")
    run_id = "federated_"+mode+"_"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    shared = dict(config, mode=mode, run_id=run_id, rounds=1 if mode == "smoke" else config["rounds"],
                  class_names=names, class_weights=class_weights(train_counts).tolist(),
                  phase1_manifest=pointer["manifest"], phase1_sha256=pointer["manifest_sha256"],
                  initial_weights_sha256=sha256(initial_path), initial_state_sha256=state_digest(initial),
                  client_sequence_counts=client_counts, dataset_directory="/dataset")
    roles = {"server":manifest["splits"]["validation"],
             **{f"client_{cid}":info for cid,info in manifest["clients"].items()}}
    inputs, local_directories = {}, {}
    print("Verifying each role's Phase 1 artifacts...", flush=True)
    for role, metadata in roles.items():
        directory = project_path(root, metadata["path"])
        artifacts = {filename:manifest["artifact_files"][(directory/filename).relative_to(root).as_posix()]
                     for filename in ("X.npy","y.npy","sequence_ends.npy","dataset.json")}
        node = dict(shared, role="server" if role == "server" else "client",
                    dataset_metadata=metadata, artifacts=artifacts)
        if role != "server":
            node["client_id"] = int(role[-1])
        load_data(dict(node, dataset_directory=str(directory)))
        inputs[role] = node
        local_directories[role] = directory.as_posix()
    directory = root/"experiments"/run_id
    (directory/"inputs").mkdir(parents=True, exist_ok=False)
    for role, node in inputs.items():
        (directory/role).mkdir()
        write_json(directory/"inputs"/(role+".json"), node)

    chain_enabled, chain_dir, chain_network = _resolve_chain_env(root)
    project = "sgod-"+run_id.replace("_","-").lower()
    environment = dict(
        SGOD_IMAGE=config["image"],
        SGOD_RUN_DIR=directory.as_posix(),
        SGOD_VALIDATION_DIR=local_directories["server"],
        SGOD_INITIAL_WEIGHTS=initial_path.as_posix(),
        SGOD_CHAIN_RUN_DIR=chain_dir,
        SGOD_CHAIN_NETWORK=chain_network,
        **{f"SGOD_CLIENT_{cid}_DIR":local_directories[f"client_{cid}"] for cid in range(1,4)},
    )
    (directory/"compose.env").write_text(
        "\n".join(f'{key}="{value}"' for key,value in environment.items())+"\n", encoding="utf-8")
    write_json(directory/"run.json", dict(
        config=shared, project_name=project,
        environment=environment, source_sha256=source_hashes(root),
        phase1_manifest_sha256=pointer["manifest_sha256"], baseline_run=config["baseline_run"],
        local_data_mounts=local_directories, initial_weights_path=initial_path.relative_to(root).as_posix(),
        blockchain_enabled=chain_enabled,
    ))
    print(f"Prepared: {directory}", flush=True)
    return directory


def check_mounts(inspections, run):
    expected = run["local_data_mounts"]
    chain_enabled = bool(run.get("blockchain_enabled", False))
    if len(inspections) != 4:
        raise ValueError("Expected four SGOD containers")
    roles = set()
    for inspection in inspections:
        role = inspection["Config"]["Labels"]["com.docker.compose.service"]
        if role not in expected or role in roles:
            raise ValueError("Unexpected Docker service identity")
        roles.add(role)
        mounts = {item["Destination"]:item for item in inspection["Mounts"]}
        wanted = {"/dataset", "/run_config/node.json", "/output"}
        if chain_enabled:
            wanted.update({
                "/workspace/configs/blockchain.json",
                "/workspace/configs/ModelUpdateRegistry.abi.json",
            })
        if role == "server":
            wanted.add("/initial/weights.pt")
            if chain_enabled:
                wanted.add("/secrets/server.key")
        elif chain_enabled:
            wanted.add("/secrets/client.key")

        if set(mounts) != wanted:
            raise ValueError(f"Unexpected container mounts for {role}: got {sorted(mounts)}, wanted {sorted(wanted)}")
        if mounts["/dataset"]["RW"] or mounts["/run_config/node.json"]["RW"]:
            raise ValueError("Dataset and node config must be read-only")
        # Docker Desktop may report Windows binds as /run/desktop/mnt/host/c/... .
        actual = mounts["/dataset"]["Source"].replace("\\","/").lower()
        expected_suffix = expected[role].replace("\\","/").split(":",1)[-1].lower()
        if not actual.endswith(expected_suffix):
            raise ValueError("Dataset is mounted into the wrong role")
        if "/initial/weights.pt" in mounts and mounts["/initial/weights.pt"]["RW"]:
            raise ValueError("Initial weights must be read-only")
        if chain_enabled:
            for ro_target in ("/workspace/configs/blockchain.json",
                              "/workspace/configs/ModelUpdateRegistry.abi.json",
                              "/secrets/server.key", "/secrets/client.key"):
                if ro_target in mounts and mounts[ro_target]["RW"]:
                    raise ValueError(f"{ro_target} must be read-only")
    return True


def run_docker(root, directory, keep_running=False):
    root, directory = Path(root).resolve(), Path(directory).resolve()
    if not directory.is_relative_to(root/"experiments"):
        raise ValueError("Run must be inside experiments")
    run = read_json(directory/"run.json")
    if any(sha256(root/name) != digest for name,digest in run["source_sha256"].items()):
        raise ValueError("Source changed after preparation; prepare a fresh run")
    if (directory/"server/RUN_STARTED").exists():
        raise ValueError("Experiment is single-use; prepare a new run")
    env = dict(os.environ, **run["environment"])
    compose = ["docker","compose","--project-name",run["project_name"],"-f",str(root/"compose.yaml")]

    def command(args, name, timeout=1800, capture=False, check=True):
        print(f"Docker step: {name}", flush=True)
        log_path = directory/(name+".log")
        with log_path.open("wb") as stream:
            completed = subprocess.run(args, cwd=root, env=env, stdout=stream,
                                       stderr=subprocess.STDOUT, timeout=timeout)
        text = log_path.read_text(encoding="utf-8", errors="replace")
        if check and completed.returncode:
            raise RuntimeError(f"{name} failed ({completed.returncode}); see {directory/(name+'.log')}")
        return text

    started = False
    try:
        command(compose+["config","--quiet"], "compose_validate")
        command(compose+["build","server"], "build")
        image = json.loads(command(["docker","image","inspect",run["environment"]["SGOD_IMAGE"]],
                                   "image_inspect"))
        write_json(directory/"image.json", image)
        started = True
        command(compose+["up","-d","--wait","--wait-timeout","240","--no-build"], "startup", timeout=300)
        ids = command(compose+["ps","-q"], "container_ids").split()
        inspections = json.loads(command(["docker","inspect",*ids], "container_inspect"))
        check_mounts(inspections, run)
        write_json(directory/"mount_acceptance.json", dict(
            status="passed", four_containers=True, role_data_read_only=True,
            only_own_client_train_mounted=True, test_not_mounted=True,
            blockchain_mounts_verified=bool(run.get("blockchain_enabled", False))))
        command(compose+["exec","-T","server","flwr","run","/app","sgod-local","--stream"],
                "training", timeout=run["config"]["rounds"]*run["config"]["round_timeout_seconds"]+300)
        if not (directory/"server/acceptance.json").is_file():
            detail = read_json(directory/"server/FAILED.json") if (directory/"server/FAILED.json").is_file() else {}
            raise RuntimeError("Flower did not complete the experiment; inspect server/FAILED.json and training.log: "
                               + str(detail.get("error", "No server acceptance record")))
        acceptance = read_json(directory/"server/acceptance.json")
        if acceptance["status"] != "passed" or acceptance["completed_rounds"] != run["config"]["rounds"]:
            raise ValueError("Server run did not pass acceptance")
        for cid in range(1,4):
            for server_round in range(1, run["config"]["rounds"]+1):
                local = read_json(directory/f"client_{cid}"/f"round_{server_round:03d}.json")
                if local["sequences"] != run["config"]["client_sequence_counts"][str(cid)]:
                    raise ValueError("Client log sequence count mismatch")
        command(compose+["exec","-T","server","cat","/opt/requirements-container-lock.txt"],
                "container_requirements")
        if sha256(root/run["config"]["phase1_manifest"]) != run["phase1_manifest_sha256"]:
            raise ValueError("Phase 1 manifest changed")
        write_json(directory/"acceptance.json", dict(
            status="passed", run_id=directory.name, mode=run["config"]["mode"],
            completed_rounds=acceptance["completed_rounds"], docker_four_container_run=True,
            mount_checks_passed=True, image_id=image[0]["Id"],
            server_acceptance=acceptance, phase1_manifest_unchanged=True))
        write_json(root/"reports/federated_current.json", dict(
            status="passed", run=directory.relative_to(root).as_posix(),
            acceptance=(directory/"acceptance.json").relative_to(root).as_posix(),
            completed_rounds=acceptance["completed_rounds"], mode=run["config"]["mode"]))
        print(f"Federated run passed: {directory}", flush=True)
    except BaseException as error:
        write_json(directory/"FAILED.json", dict(error=str(error),traceback=traceback.format_exc()))
        raise
    finally:
        if started:
            command(compose+["logs","--no-color"], "container_logs", check=False, timeout=60)
            if not keep_running:
                command(compose+["down","--timeout","20"], "shutdown", timeout=120)