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
    ledger = None
    attack = config.get("attack", {})
    selected = attack.get("client_id")==client_id and attack.get("round")==server_round
    if config.get("blockchain"):
        from sgod.blockchain.coordinator import Coordinator, proof_payload, sign_proof, canonical
        ledger = Coordinator(config,state=state)
        ledger.check_input(server_round,input_hash)
    if selected and attack.get("kind")=="replay":
        saved = torch.load("/output/replay.pt",map_location="cpu",weights_only=True)
        write_json(Path("/output")/"attack_executed.json",dict(attack,executed=True))
        return Message(content=RecordDict({"arrays":ArrayRecord(saved["state"]),
            "metrics":MetricRecord(saved["metrics"]), "audit":ConfigRecord(saved["audit"])}),reply_to=msg)
    weights = torch.tensor(config["class_weights"], dtype=torch.float32)
    # Canonical FedAvg local optimizer: restart AdamW from each received global model.
    optimizer = torch.optim.AdamW(model.parameters(), lr=config["learning_rate"],
                                  weight_decay=config["weight_decay"])
    loader = make_loader(data, config["batch_size"], True, seed)
    epochs = []
    for _ in range(config["local_epochs"]):
        epochs.append(run_epoch(model, loader, "cpu", weights, config["class_names"], optimizer))
    updated = snapshot(model)
    if selected and attack.get("kind")=="poison_before_commit":
        updated = {name:state[name]+100*(value-state[name]) for name,value in updated.items()}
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
    if ledger:
        proof = ledger.commit(server_round,msg.metadata.dst_node_id,input_hash,output_hash,len(data),
                              skip=selected and attack.get("kind")=="missing_commit")
        audit.update(proof)
        if selected and attack.get("kind")=="tamper_after_commit":
            first = next(iter(updated))
            updated[first] = updated[first]+0.25
            changed_hash = state_digest(updated)
            import json
            payload = json.loads(audit["proof"])
            payload["output_hash"] = changed_hash
            audit["output-hash"] = changed_hash
            audit["proof"] = canonical(payload)
            audit["signature"] = sign_proof(ledger.gateway.account,payload)
        if selected and attack.get("kind")=="forged_signature":
            # A well-formed signature by another key must fail identity verification.
            from eth_account import Account
            import json
            audit["signature"] = sign_proof(Account.create(),json.loads(audit["proof"]))
        if attack.get("kind")=="replay" and client_id==attack.get("client_id") and server_round==1:
            torch.save(dict(state=updated,metrics=dict(metrics),audit=dict(audit)),"/output/replay.pt")
    if selected:
        write_json(Path("/output")/"attack_executed.json",dict(attack,executed=True))
    print(f"Client {client_id} completed round {server_round}: {len(data)} sequences", flush=True)
    return Message(content=RecordDict({"arrays":ArrayRecord(updated), "metrics":metrics,
                                      "audit":audit}), reply_to=msg)
