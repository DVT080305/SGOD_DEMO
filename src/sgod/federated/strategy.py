"""FedAvg requiring exactly the three expected clients in every round."""
import time
import math
from pathlib import Path
import numpy as np
import torch
from flwr.app import MetricRecord
from flwr.serverapp.strategy import FedAvg
from sgod.federated.common import state_digest, tensor_bytes, validate_state, write_json


class StrictFedAvg(FedAvg):
    def __init__(self, expected_counts, connection_timeout=180, ledger=None,
                 update_norm_ratio=None, guard_output=None):
        super().__init__(fraction_train=1.0, fraction_evaluate=0.0,
                         min_train_nodes=3, min_evaluate_nodes=0, min_available_nodes=3,
                         train_metrics_aggr_fn=self.aggregate_metrics)
        self.expected_counts = {int(k):int(v) for k,v in expected_counts.items()}
        if set(self.expected_counts) != {1,2,3} or min(self.expected_counts.values()) < 1:
            raise ValueError("Exactly clients 1, 2, 3 with positive sample counts are required")
        self.connection_timeout = connection_timeout
        self.ledger = ledger
        if update_norm_ratio is not None and (isinstance(update_norm_ratio, bool) or
                not isinstance(update_norm_ratio, (int, float)) or
                not math.isfinite(update_norm_ratio) or update_norm_ratio <= 1):
            raise ValueError("update_norm_ratio must be finite and greater than 1")
        self.update_norm_ratio = update_norm_ratio
        self.guard_output = Path(guard_output) if guard_output is not None else None
        self.round_audits = {}

    def check_update_norms(self, server_round, updates):
        """Experimental peer-relative bound; this does not establish update safety."""
        norms = []
        for client_id, state in updates:
            squared = sum(torch.sum((state[name].double() - initial.double()) ** 2).item()
                          for name, initial in self.input_state.items())
            norm = math.sqrt(squared)
            if not math.isfinite(norm):
                raise ValueError("Non-finite update norm")
            norms.append((client_id, norm))
        median = sorted(norm for _, norm in norms)[len(norms)//2]
        limit = median * self.update_norm_ratio
        rejected = [cid for cid, norm in norms if norm > limit]
        evidence = dict(round=server_round, method="peer_median_l2", ratio=self.update_norm_ratio,
                        median_norm=median, limit=limit,
                        clients=[dict(client_id=cid, update_norm=norm) for cid, norm in sorted(norms)],
                        rejected_clients=rejected, status="rejected" if rejected else "passed")
        if self.guard_output is not None:
            write_json(self.guard_output/f"update_guard_round_{server_round:03d}.json", evidence)
        if rejected:
            raise ValueError(f"Suspicious update norm: clients {rejected}; median={median:.6g}, limit={limit:.6g}")
        return evidence

    @staticmethod
    def aggregate_metrics(records, weight_key):
        total = sum(record["metrics"][weight_key] for record in records)
        return MetricRecord({key: sum(record["metrics"][key]*record["metrics"][weight_key]
                                     for record in records)/total
                             for key in ("train-loss", "train-objective-loss", "train-seconds")})

    def configure_train(self, server_round, arrays, config, grid):
        deadline = time.monotonic()+self.connection_timeout
        while len(list(grid.get_node_ids())) < 3:
            if time.monotonic() > deadline:
                raise TimeoutError("Timed out waiting for all three clients")
            time.sleep(1)
        if len(list(grid.get_node_ids())) != 3:
            raise ValueError("Unexpected number of connected nodes")
        messages = list(super().configure_train(server_round, arrays, config, grid))
        if len(messages) != 3:
            raise ValueError("Round must dispatch to exactly three nodes")
        self.dispatched_nodes = {msg.metadata.dst_node_id for msg in messages}
        self.input_state = arrays.to_torch_state_dict()
        self.input_hash = state_digest(self.input_state)
        self.round_started = time.perf_counter()
        if self.ledger:
            self.ledger.open_round(server_round, self.input_hash)
        return messages

    def aggregate_train(self, server_round, replies):
        try:
            return self._aggregate_checked(server_round, replies)
        except BaseException as error:
            if self.ledger:
                self.ledger.abort(error)
            raise

    def _aggregate_checked(self, server_round, replies):
        replies = list(replies)
        if len(replies) != 3:
            raise ValueError(f"Round aborted: expected three replies, received {len(replies)}")
        errors = [
            dict(node_id=reply.metadata.src_node_id,
                 code=reply.error.code, reason=reply.error.reason)
            for reply in replies if reply.has_error()
        ]
        if errors:
            raise ValueError(f"Round aborted: client error replies: {errors}")
        if {reply.metadata.src_node_id for reply in replies} != self.dispatched_nodes:
            raise ValueError("Round reply node identities do not match dispatch")
        seen, updates, clients, proofs = set(), [], [], []
        guard_updates = []
        for reply in replies:
            audit, metrics = reply.content["audit"], reply.content["metrics"]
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
            if self.ledger:
                proofs.append(self.ledger.verify(server_round, reply.metadata.src_node_id,
                    self.input_hash, output_hash, count, client_id, audit))
            updates.append((count, state))
            guard_updates.append((client_id, state))
            clients.append(dict(client_id=client_id, sequences=count,
                                input_state_sha256=self.input_hash, output_state_sha256=output_hash,
                                tensor_payload_bytes=tensor_bytes(state), metrics=dict(metrics)))
        guard_evidence = (self.check_update_norms(server_round, guard_updates)
                          if self.update_norm_ratio is not None else None)
        if self.ledger:
            self.ledger.aggregation_started = True
        # A stable client order avoids reply-arrival-dependent floating-point summation.
        replies.sort(key=lambda reply:reply.content["audit"]["client-id"])
        arrays, metrics = super().aggregate_train(server_round, replies)
        if arrays is None:
            raise ValueError("Flower returned no aggregated model")
        result = arrays.to_torch_state_dict()
        validate_state(result, self.input_state)
        # Independent float64 calculation checks actual Flower weighted aggregation.
        total = sum(count for count, _ in updates)
        for name, value in result.items():
            expected = sum(state[name].double()*(count/total) for count,state in updates)
            if not torch.allclose(value.double(), expected, rtol=1e-5, atol=1e-6):
                raise ValueError(f"FedAvg verification failed for {name}")
        if self.ledger:
            self.ledger.finalize(server_round, state_digest(result))
        self.round_audits[server_round] = dict(
            round=server_round, clients=sorted(clients,key=lambda item:item["client_id"]),
            total_sequences=total, aggregation_verified=True,
            global_input_sha256=self.input_hash, global_output_sha256=state_digest(result),
            train_and_aggregation_seconds=time.perf_counter()-self.round_started,
            download_tensor_payload_bytes=3*tensor_bytes(self.input_state),
            upload_tensor_payload_bytes=sum(tensor_bytes(state) for _,state in updates),
            byte_measurement_scope="model tensor payload only; excludes Flower/HTTP/TCP overhead")
        if guard_evidence is not None:
            self.round_audits[server_round]["update_guard"] = guard_evidence
        if self.ledger:
            self.round_audits[server_round]["blockchain"] = dict(
                updates=proofs, verified_before_fedavg=True, global_hash_finalized=True)
        return arrays, metrics
