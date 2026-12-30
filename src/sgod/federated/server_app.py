"""Central Validation and checkpoint selection after strict three-client FedAvg."""
from pathlib import Path
import platform
import faulthandler
import os
import subprocess
import sys
import tempfile
import time
import traceback
import numpy as np
import torch
import flwr
from flwr.app import ArrayRecord, ConfigRecord, MetricRecord
from flwr.serverapp import ServerApp
from sgod.models.cnn_1d import CANConv1D
from sgod.training.engine import seed_everything, make_loader, run_epoch
from sgod.training.baseline import snapshot, same_state, save_confusion
from sgod.federated.common import (local_context, sha256, state_digest, validate_state,
                                   write_json, read_json)
from sgod.federated.strategy import StrictFedAvg

app = ServerApp()


@app.main()
def main(grid, context):
    output = Path("/output")
    with (output/"runtime_threads.log").open("w") as diagnostic:
        if os.environ.get("SGOD_RUNTIME_DIAGNOSTICS") == "1":
            faulthandler.dump_traceback_later(40, repeat=True, file=diagnostic)
        try:
            execute(grid, output)
        except BaseException as error:
            write_json(output/"FAILED.json", dict(error=str(error), traceback=traceback.format_exc()))
            raise
        finally:
            faulthandler.cancel_dump_traceback_later()


def execute(grid, output):
    config, validation = local_context()
    if config["role"] != "server":
        raise ValueError("ServerApp launched on a non-server role")
    # An experiment is single-use. Infrastructure startup never starts training by itself.
    with (output/"RUN_STARTED").open("x", encoding="utf-8") as stream:
        stream.write(config["run_id"])
    seed_everything(config["seed"], config["threads"])
    model = CANConv1D()
    initial_path = Path("/initial/weights.pt")
    if sha256(initial_path) != config["initial_weights_sha256"]:
        raise ValueError("Baseline initial weights hash mismatch")
    initial = torch.load(initial_path, map_location="cpu", weights_only=True)
    validate_state(initial, model.state_dict())
    if state_digest(initial) != config["initial_state_sha256"]:
        raise ValueError("Initial state is not the baseline initialization")
    model.load_state_dict(initial, strict=True)
    weights = torch.tensor(config["class_weights"], dtype=torch.float32)
    def evaluate_state(state):
        # The runtime keeps sending heartbeats while the child performs CPU work.
        with tempfile.TemporaryDirectory(prefix="sgod_eval_") as temporary:
            job = Path(temporary)
            torch.save(state, job/"weights.pt")
            with (output/"evaluation_jobs.log").open("ab") as log:
                completed = subprocess.run(
                    [sys.executable, "-X", "faulthandler", "-m", "sgod.federated.evaluate_job",
                     "--weights", str(job/"weights.pt"), "--output", str(job/"metrics.json")],
                    stdout=log, stderr=subprocess.STDOUT, timeout=600)
            if completed.returncode:
                raise RuntimeError(f"CNN evaluation process exited with {completed.returncode}; see evaluation_jobs.log")
            return read_json(job/"metrics.json")
    ledger = None
    if config.get("blockchain"):
        from sgod.blockchain.coordinator import Coordinator
        ledger = Coordinator(config, output, initial)
    strategy = StrictFedAvg(config["client_sequence_counts"], config["connection_timeout_seconds"], ledger,
                            config.get("update_norm_ratio"), output)
    history, best_score, best_round = [], -1.0, 0
    started = time.perf_counter()
    write_json(output/"runtime.json", dict(
        python_version=platform.python_version(), torch_version=str(torch.__version__),
        numpy_version=str(np.__version__), flower_version=flwr.__version__, config=config,
        initial_state_sha256=state_digest(initial),
        metric_scope="Full temporal Validation. Test is not mounted or read.",
        optimizer_state_policy="Each client resets AdamW each round; baseline AdamW persists between epochs."))

    def global_evaluate(server_round, arrays):
        nonlocal best_score, best_round
        state = arrays.to_torch_state_dict()
        validate_state(state, initial)
        model.load_state_dict(state, strict=True)
        before = snapshot(model)
        metrics = evaluate_state(snapshot(model))
        if not same_state(before, snapshot(model)):
            raise ValueError("Validation modified model weights")
        entry = dict(round=server_round, validation=metrics)
        if server_round:
            entry["aggregation"] = strategy.round_audits[server_round]
            checkpoint = dict(
                schema_version=1, kind="federated_cnn", round=server_round, mode=config["mode"],
                model_config=model.config, model_state_dict=snapshot(model),
                class_names=config["class_names"], class_weights=config["class_weights"],
                phase1_manifest=config["phase1_manifest"], phase1_sha256=config["phase1_sha256"],
                run_id=config["run_id"], config=config,
                validation_macro_f1=metrics["macro_f1"],
                optimizer_state_policy="AdamW reset in every client round; no server optimizer")
            torch.save(checkpoint, output/"last.pt")
            if metrics["macro_f1"] > best_score:
                best_score, best_round = metrics["macro_f1"], server_round
                torch.save(checkpoint, output/"best.pt")
        history.append(entry)
        write_json(output/"history.json", history)
        print(f"Global round {server_round}: Validation macro F1={metrics['macro_f1']:.6f}, "
              f"accuracy={metrics['accuracy']:.6f}", flush=True)
        return MetricRecord({"loss":metrics["loss"], "accuracy":metrics["accuracy"],
                             "macro-f1":metrics["macro_f1"]})

    try:
        result = strategy.start(
            grid=grid, initial_arrays=ArrayRecord(initial), num_rounds=config["rounds"],
            timeout=config["round_timeout_seconds"],
            train_config=ConfigRecord({"run-id":config["run_id"]}),
            evaluate_fn=global_evaluate)
    except BaseException as error:
        if ledger:
            ledger.abort(error)
        raise
    if len(strategy.round_audits) != config["rounds"] or not best_round:
        raise ValueError("Not all requested rounds completed")
    checkpoint = torch.load(output/"best.pt", map_location="cpu", weights_only=True)
    model.load_state_dict(checkpoint["model_state_dict"], strict=True)
    reloaded = evaluate_state(snapshot(model))
    expected = next(entry["validation"] for entry in history if entry["round"] == best_round)
    if reloaded["confusion_matrix"] != expected["confusion_matrix"] or not np.isclose(
            reloaded["objective_loss"], expected["objective_loss"], rtol=1e-6, atol=1e-7):
        raise ValueError("Reloaded best checkpoint does not reproduce Validation")
    write_json(output/"validation_metrics.json", reloaded)
    save_confusion(output/"validation_confusion_matrix.csv", reloaded, config["class_names"])
    final_state = result.arrays.to_torch_state_dict()
    if state_digest(final_state) == state_digest(initial):
        raise ValueError("Global model did not change")
    write_json(output/"acceptance.json", dict(
        status="passed", run_id=config["run_id"], mode=config["mode"],
        completed_rounds=len(strategy.round_audits), best_round=best_round,
        validation_samples=len(validation), validation_accuracy=reloaded["accuracy"],
        validation_macro_f1=reloaded["macro_f1"], all_three_clients_every_round=True,
        fedavg_independently_verified=True, global_weights_updated=True,
        initial_weights_match_baseline=True, checkpoint_reload_reproduced_validation=True,
        validation_kept_weights_unchanged=True, test_arrays_read=False,
        wall_seconds=time.perf_counter()-started,
        tensor_payload_bytes_up=sum(a["upload_tensor_payload_bytes"] for a in strategy.round_audits.values()),
        tensor_payload_bytes_down=sum(a["download_tensor_payload_bytes"] for a in strategy.round_audits.values()),
        byte_measurement_scope="Tensor payloads only; not network bandwidth.",
        initial_state_sha256=state_digest(initial), final_state_sha256=state_digest(final_state),
        best_checkpoint_sha256=sha256(output/"best.pt")))
