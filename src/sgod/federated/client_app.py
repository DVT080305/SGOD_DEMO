"""Each ClientApp can read only its own read-only Train partition."""
from pathlib import Path
import torch
from flwr.app import ArrayRecord, ConfigRecord, Message, MetricRecord, RecordDict
from flwr.clientapp import ClientApp
from sgod.models.cnn_1d import CANConv1D
from sgod.training.engine import seed_everything, make_loader, run_epoch
from sgod.training.baseline import snapshot
from sgod.federated.common import local_context, state_digest, validate_state, write_json

app = ClientApp()


@app.train()
def train(msg, context):
    config, data = local_context()
    if config["role"] != "client":
        raise ValueError("ClientApp launched on a non-client role")
    request = msg.content["config"]
    server_round = request["server-round"]
    client_id = config["client_id"]
    if request["run-id"] != config["run_id"] or not 1 <= server_round <= config["rounds"]:
        raise ValueError("Unexpected experiment or round")
    seed = config["seed"]+client_id*1000+server_round
    seed_everything(seed, config["threads"])
    model = CANConv1D()
    state = msg.content["arrays"].to_torch_state_dict()
    validate_state(state, model.state_dict())
    model.load_state_dict(state, strict=True)
    input_hash = state_digest(model.state_dict())
    weights = torch.tensor(config["class_weights"], dtype=torch.float32)
    # Canonical FedAvg local optimizer: restart AdamW from each received global model.
    optimizer = torch.optim.AdamW(model.parameters(), lr=config["learning_rate"],
                                  weight_decay=config["weight_decay"])
    loader = make_loader(data, config["batch_size"], True, seed)
    epochs = []
    for _ in range(config["local_epochs"]):
        epochs.append(run_epoch(model, loader, "cpu", weights, config["class_names"], optimizer))
    updated = snapshot(model)
    output_hash = state_digest(updated)
    if input_hash == output_hash:
        raise ValueError("Local optimizer did not update model weights")
    write_json(Path("/output")/f"round_{server_round:03d}.json", dict(
        run_id=config["run_id"], round=server_round, client_id=client_id,
        sequences=len(data), seed=seed, local_epochs=config["local_epochs"],
        optimizer_state_policy="AdamW reset at every round",
        input_state_sha256=input_hash, output_state_sha256=output_hash, epochs=epochs))
    metrics = MetricRecord({
        "num-examples": len(data), "train-loss": sum(e["loss"] for e in epochs)/len(epochs),
        "train-objective-loss": sum(e["objective_loss"] for e in epochs)/len(epochs),
        "train-seconds": sum(e["elapsed_seconds"] for e in epochs)})
    audit = ConfigRecord({"client-id":client_id, "round":server_round,
                          "input-hash":input_hash, "output-hash":output_hash})
    print(f"Client {client_id} completed round {server_round}: {len(data)} sequences", flush=True)
    return Message(content=RecordDict({"arrays":ArrayRecord(updated), "metrics":metrics,
                                      "audit":audit}), reply_to=msg)
