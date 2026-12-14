"""Each ClientApp can read only its own read-only Train partition."""
import os
from pathlib import Path
import torch
from flwr.app import ArrayRecord, ConfigRecord, Message, MetricRecord, RecordDict
from flwr.clientapp import ClientApp
from sgod.models.cnn_1d import CANConv1D
from sgod.training.engine import seed_everything, make_loader, run_epoch
from sgod.training.baseline import snapshot
from sgod.federated.common import local_context, read_json, state_digest, validate_state, write_json
from sgod.blockchain.gateway import BlockchainGateway, load_private_key
from sgod.blockchain.protocol import (
    PROTOCOL_VERSION,
    build_reply_proof_payload,
    compute_run_key,
    compute_schema_hash,
    sign_payload,
)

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

    seed = config["seed"] + client_id * 1000 + server_round
    seed_everything(seed, config["threads"])

    model = CANConv1D()
    state = msg.content["arrays"].to_torch_state_dict()
    validate_state(state, model.state_dict())
    model.load_state_dict(state, strict=True)
    input_hash = state_digest(model.state_dict())

    chain_cfg = config.get("blockchain")
    if chain_cfg is None:
        chain_cfg_path = (
            Path("/workspace/configs/blockchain.json")
            if Path("/workspace/configs/blockchain.json").exists()
            else Path("configs/blockchain.json")
        )
        if chain_cfg_path.exists():
            chain_cfg = read_json(chain_cfg_path)

    use_blockchain = bool(chain_cfg and chain_cfg.get("enabled", True))
    gw = None
    priv_key = None
    run_key = None
    schema_hash = None

    # Kiểm tra trạng thái vòng trên Blockchain trước khi tốn tài nguyên train
    if use_blockchain:
        run_key = compute_run_key(config["run_id"])
        schema_hash = compute_schema_hash(model)
        key_path = Path(
            chain_cfg.get("private_key_secret_path")
            or os.environ.get("SGOD_CLIENT_KEY_PATH", "/secrets/client.key")
        )
        abi_path = (
            Path("/workspace") / chain_cfg["abi_path"]
            if Path("/workspace").exists() and not Path(chain_cfg["abi_path"]).is_absolute()
            else Path(chain_cfg["abi_path"])
        )
        priv_key = load_private_key(key_path)
        gw = BlockchainGateway(
            rpc_url=chain_cfg["rpc_url"],
            chain_id=chain_cfg["chain_id"],
            contract_address=chain_cfg["contract_address"],
            abi_path=abi_path,
            private_key=priv_key,
            tx_timeout=chain_cfg.get("tx_timeout", 30),
        )
        rnd_state = gw.get_round_state(run_key, server_round)
        if rnd_state["status"] != 1 or rnd_state["input_hash"].lower() != input_hash.lower():
            raise ValueError(f"Round {server_round} is not open on-chain or input_hash mismatch")

    weights = torch.tensor(config["class_weights"], dtype=torch.float32)
    # Canonical FedAvg local optimizer: restart AdamW from each received global model.
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=config["learning_rate"],
        weight_decay=config["weight_decay"],
    )
    loader = make_loader(data, config["batch_size"], True, seed)
    epochs = []
    for _ in range(config["local_epochs"]):
        epochs.append(run_epoch(model, loader, "cpu", weights, config["class_names"], optimizer))

    updated = snapshot(model)
    output_hash = state_digest(updated)
    if input_hash == output_hash:
        raise ValueError("Local optimizer did not update model weights")

    blockchain_log = None
    if use_blockchain:
        # Nếu đã từng gửi thành công ở lần thử trước (retry do rớt mạng), đọc lại bản ghi cũ
        existing = gw.get_update(run_key, server_round, client_id)
        if existing["registered"]:
            if existing["output_hash"].lower() != output_hash.lower():
                raise ValueError("Conflicting update already registered on-chain for this round")
            tx_hash_hex = request.get("cached-tx-hash", "")
            block_number = existing["block_number"]
            blockchain_seconds = 0.0
        else:
            tx_evidence = gw.register_update(
                run_key=run_key,
                round_num=server_round,
                input_hash=bytes.fromhex(input_hash),
                output_hash=bytes.fromhex(output_hash),
                num_examples=len(data),
                schema_hash=schema_hash,
            )
            tx_hash_hex = tx_evidence.tx_hash
            block_number = tx_evidence.block_number
            blockchain_seconds = tx_evidence.latency_seconds

        proof_payload = build_reply_proof_payload(
            chain_id=chain_cfg["chain_id"],
            contract_address=chain_cfg["contract_address"],
            run_key_hex=run_key.hex(),
            round_num=server_round,
            client_id=client_id,
            flower_node_id=context.node_id,
            input_hash_hex=input_hash,
            output_hash_hex=output_hash,
            num_examples=len(data),
            schema_hash_hex=schema_hash.hex(),
            tx_hash_hex=tx_hash_hex,
        )
        signature_hex = sign_payload(proof_payload, priv_key)

        audit = ConfigRecord({
            "protocol-version": PROTOCOL_VERSION,
            "run-key": run_key.hex(),
            "client-id": client_id,
            "round": server_round,
            "input-hash": input_hash,
            "output-hash": output_hash,
            "schema-hash": schema_hash.hex(),
            "tx-hash": tx_hash_hex,
            "block-number": block_number,
            "signature": signature_hex,
        })
        blockchain_log = {
            "tx_hash": tx_hash_hex,
            "block_number": block_number,
            "contract_address": chain_cfg["contract_address"],
            "blockchain_seconds": blockchain_seconds,
        }
    else:
        audit = ConfigRecord({
            "client-id": client_id,
            "round": server_round,
            "input-hash": input_hash,
            "output-hash": output_hash,
        })

    round_report = dict(
        run_id=config["run_id"],
        round=server_round,
        client_id=client_id,
        sequences=len(data),
        seed=seed,
        local_epochs=config["local_epochs"],
        optimizer_state_policy="AdamW reset at every round",
        input_state_sha256=input_hash,
        output_state_sha256=output_hash,
        epochs=epochs,
    )
    if blockchain_log is not None:
        round_report["blockchain"] = blockchain_log

    write_json(Path("/output") / f"round_{server_round:03d}.json", round_report)

    metrics_dict = {
        "num-examples": len(data),
        "train-loss": sum(e["loss"] for e in epochs) / len(epochs),
        "train-objective-loss": sum(e["objective_loss"] for e in epochs) / len(epochs),
        "train-seconds": sum(e["elapsed_seconds"] for e in epochs),
    }
    if blockchain_log is not None:
        metrics_dict["blockchain-seconds"] = blockchain_log["blockchain_seconds"]

    metrics = MetricRecord(metrics_dict)
    print(f"Client {client_id} completed round {server_round}: {len(data)} sequences", flush=True)
    return Message(
        content=RecordDict({"arrays": ArrayRecord(updated), "metrics": metrics, "audit": audit}),
        reply_to=msg,
    )