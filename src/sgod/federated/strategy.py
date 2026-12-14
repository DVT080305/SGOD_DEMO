"""FedAvg requiring exactly the three expected clients in every round, with optional Besu verification."""
from dataclasses import asdict
import time
import numpy as np
import torch
from flwr.app import MetricRecord
from flwr.serverapp.strategy import FedAvg
from sgod.blockchain.protocol import compute_run_key
from sgod.federated.common import state_digest, tensor_bytes, validate_state


class StrictFedAvg(FedAvg):
    def __init__(
        self,
        expected_counts,
        connection_timeout=180,
        chain_gateway=None,
        update_verifier=None,
        run_id=None,
    ):
        super().__init__(
            fraction_train=1.0,
            fraction_evaluate=0.0,
            min_train_nodes=3,
            min_evaluate_nodes=0,
            min_available_nodes=3,
            train_metrics_aggr_fn=self.aggregate_metrics,
        )
        self.expected_counts = {int(k): int(v) for k, v in expected_counts.items()}
        if set(self.expected_counts) != {1, 2, 3} or min(self.expected_counts.values()) < 1:
            raise ValueError("Exactly clients 1, 2, 3 with positive sample counts are required")
        self.connection_timeout = connection_timeout
        self.chain_gateway = chain_gateway
        self.update_verifier = update_verifier
        self.run_key = compute_run_key(run_id) if (chain_gateway and run_id) else None
        self.round_audits = {}

    @staticmethod
    def aggregate_metrics(records, weight_key):
        total = sum(record["metrics"][weight_key] for record in records)
        return MetricRecord({
            key: sum(record["metrics"][key] * record["metrics"][weight_key] for record in records) / total
            for key in ("train-loss", "train-objective-loss", "train-seconds")
        })

    def configure_train(self, server_round, arrays, config, grid):
        deadline = time.monotonic() + self.connection_timeout
        while len(list(grid.get_node_ids())) < 3:
            if time.monotonic() > deadline:
                raise TimeoutError("Timed out waiting for all three clients")
            time.sleep(1)
        if len(list(grid.get_node_ids())) != 3:
            raise ValueError("Unexpected number of connected nodes")

        self.input_state = arrays.to_torch_state_dict()
        self.input_hash = state_digest(self.input_state)

        # 1. Mở vòng trên Smart Contract trước khi phát model xuống Client
        open_tx_audit = None
        if self.chain_gateway and self.run_key:
            evidence = self.chain_gateway.open_round(
                run_key=self.run_key,
                round_num=server_round,
                input_hash=bytes.fromhex(self.input_hash),
            )
            open_tx_audit = asdict(evidence)

        messages = list(super().configure_train(server_round, arrays, config, grid))
        if len(messages) != 3:
            raise ValueError("Round must dispatch to exactly three nodes")
        self.dispatched_nodes = {msg.metadata.dst_node_id for msg in messages}
        self.open_tx_audit = open_tx_audit
        self.round_started = time.perf_counter()
        return messages

    def aggregate_train(self, server_round, replies):
        replies = list(replies)
        if len(replies) != 3 or any(reply.has_error() for reply in replies):
            if self.chain_gateway and self.run_key:
                self.chain_gateway.cancel_round(self.run_key, server_round, "missing_or_error_reply")
            raise ValueError("Round aborted: three successful replies are required")
        if {reply.metadata.src_node_id for reply in replies} != self.dispatched_nodes:
            if self.chain_gateway and self.run_key:
                self.chain_gateway.cancel_round(self.run_key, server_round, "node_identity_mismatch")
            raise ValueError("Round reply node identities do not match dispatch")

        seen, updates, clients, output_hashes_by_client = set(), [], [], {}
        for reply in replies:
            audit, metrics = dict(reply.content["audit"]), dict(reply.content["metrics"])
            client_id = audit["client-id"]
            if type(client_id) is not int or client_id not in self.expected_counts or client_id in seen:
                raise ValueError("Duplicate or unexpected client identity")
            seen.add(client_id)
            if audit["round"] != server_round or audit["input-hash"] != self.input_hash:
                raise ValueError("Stale round or incorrect input model")
            count = metrics["num-examples"]
            if type(count) is not int or count != self.expected_counts[client_id]:
                raise ValueError("Client sample count differs from verified manifest")
            if any(not np.isfinite(value) for value in metrics.values()):
                raise ValueError("Non-finite client metric")

            state = reply.content["arrays"].to_torch_state_dict()
            validate_state(state, self.input_state)
            output_hash = state_digest(state)
            if output_hash != audit["output-hash"] or output_hash == self.input_hash:
                raise ValueError("Client update hash mismatch or unchanged weights")

            # 2. Xác thực chữ ký ECDSA + kiểm chứng bản ghi trên Smart Contract
            chain_verify_audit = None
            if self.update_verifier and self.run_key:
                chain_verify_audit = self.update_verifier.verify_client_reply(
                    server_round=server_round,
                    src_node_id=reply.metadata.src_node_id,
                    audit=audit,
                    computed_output_hash_hex=output_hash,
                    expected_input_hash_hex=self.input_hash,
                    num_examples=count,
                )

            output_hashes_by_client[client_id] = bytes.fromhex(output_hash)
            updates.append((count, state))
            client_entry = dict(
                client_id=client_id,
                sequences=count,
                input_state_sha256=self.input_hash,
                output_state_sha256=output_hash,
                tensor_payload_bytes=tensor_bytes(state),
                metrics=metrics,
            )
            if chain_verify_audit:
                client_entry["blockchain"] = chain_verify_audit
            clients.append(client_entry)

        arrays, metrics = super().aggregate_train(server_round, replies)
        if arrays is None:
            raise ValueError("Flower returned no aggregated model")
        result = arrays.to_torch_state_dict()
        validate_state(result, self.input_state)

        # Independent float64 calculation checks actual Flower weighted aggregation.
        total = sum(count for count, _ in updates)
        for name, value in result.items():
            expected = sum(state[name].double() * (count / total) for count, state in updates)
            if not torch.allclose(value.double(), expected, rtol=1e-5, atol=1e-6):
                raise ValueError(f"FedAvg verification failed for {name}")

        global_output_hash = state_digest(result)

        # 3. Chốt vòng trên Smart Contract sau khi tổng hợp hợp lệ
        finalize_tx_audit = None
        if self.chain_gateway and self.run_key:
            ordered_client_hashes = [output_hashes_by_client[cid] for cid in (1, 2, 3)]
            evidence = self.chain_gateway.finalize_round(
                run_key=self.run_key,
                round_num=server_round,
                global_output_hash=bytes.fromhex(global_output_hash),
                client_output_hashes=ordered_client_hashes,
            )
            finalize_tx_audit = asdict(evidence)

        round_audit = dict(
            round=server_round,
            clients=sorted(clients, key=lambda item: item["client_id"]),
            total_sequences=total,
            aggregation_verified=True,
            global_input_sha256=self.input_hash,
            global_output_sha256=global_output_hash,
            train_and_aggregation_seconds=time.perf_counter() - self.round_started,
            download_tensor_payload_bytes=3 * tensor_bytes(self.input_state),
            upload_tensor_payload_bytes=sum(tensor_bytes(state) for _, state in updates),
            byte_measurement_scope="model tensor payload only; excludes Flower/HTTP/TCP overhead",
        )
        if self.open_tx_audit or finalize_tx_audit:
            round_audit["blockchain"] = {
                "open_round_tx": self.open_tx_audit,
                "finalize_round_tx": finalize_tx_audit,
            }
        self.round_audits[server_round] = round_audit
        return arrays, metrics