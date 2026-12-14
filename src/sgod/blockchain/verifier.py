"""Server-side verifier matching Flower replies against on-chain records."""
from sgod.blockchain.gateway import BlockchainGateway
from sgod.blockchain.protocol import PROTOCOL_VERSION, build_reply_proof_payload, recover_signer


class UpdateVerifier:
    def __init__(self, gateway: BlockchainGateway, run_key: bytes, expected_clients: dict[int, str],
                 expected_counts: dict[int, int], expected_schema_hash_hex: str):
        self.gateway = gateway
        self.run_key = run_key
        self.run_key_hex = run_key.hex()
        self.expected_clients = {int(k): v.lower() for k, v in expected_clients.items()}
        self.expected_counts = {int(k): int(v) for k, v in expected_counts.items()}
        self.expected_schema_hash_hex = expected_schema_hash_hex.lower()

    def verify_client_reply(
        self,
        *,
        server_round: int,
        src_node_id: int,
        audit: dict,
        computed_output_hash_hex: str,
        expected_input_hash_hex: str,
        num_examples: int,
    ) -> dict:
        client_id = audit.get("client-id")
        if client_id not in self.expected_clients:
            raise ValueError(f"Unknown client_id: {client_id}")

        if audit.get("protocol-version") != PROTOCOL_VERSION:
            raise ValueError("Unsupported protocol version in reply")

        if audit.get("run-key") != self.run_key_hex or audit.get("round") != server_round:
            raise ValueError("Run key or round mismatch in reply")

        if audit.get("schema-hash") != self.expected_schema_hash_hex:
            raise ValueError("Schema hash mismatch in reply")

        tx_hash_hex = audit.get("tx-hash", "")
        signature_hex = audit.get("signature", "")
        if not tx_hash_hex or not signature_hex:
            raise ValueError("Missing blockchain tx-hash or signature proof")

        # 1. Verify ECDSA signature binding Flower node_id & tensor hashes to assigned client address
        payload = build_reply_proof_payload(
            chain_id=self.gateway.chain_id,
            contract_address=self.gateway.contract_address,
            run_key_hex=self.run_key_hex,
            round_num=server_round,
            client_id=client_id,
            flower_node_id=src_node_id,
            input_hash_hex=expected_input_hash_hex,
            output_hash_hex=computed_output_hash_hex,
            num_examples=num_examples,
            schema_hash_hex=self.expected_schema_hash_hex,
            tx_hash_hex=tx_hash_hex,
        )
        recovered = recover_signer(payload, signature_hex).lower()
        assigned_address = self.expected_clients[client_id]
        if recovered != assigned_address:
            raise ValueError(f"Signature mismatch for client {client_id}: expected {assigned_address}, got {recovered}")

        # 2. Verify transaction receipt succeeded on-chain
        receipt = self.gateway.w3.eth.get_transaction_receipt(tx_hash_hex)
        if receipt is None or receipt.status != 1:
            raise ValueError(f"Transaction {tx_hash_hex} not confirmed or failed")
        if receipt.to.lower() != self.gateway.contract_address.lower():
            raise ValueError("Transaction target contract mismatch")

        # 3. Read authoritative on-chain record directly from Smart Contract storage
        onchain = self.gateway.get_update(self.run_key, server_round, client_id)
        if not onchain["registered"]:
            raise ValueError(f"No on-chain update record for client {client_id} in round {server_round}")
        if onchain["sender"].lower() != assigned_address:
            raise ValueError("On-chain sender address mismatch")
        if onchain["input_hash"].lower() != expected_input_hash_hex.lower():
            raise ValueError("On-chain input_hash mismatch")
        if onchain["output_hash"].lower() != computed_output_hash_hex.lower():
            raise ValueError("Model tampering detected: received tensor hash != on-chain output_hash")
        if onchain["num_examples"] != self.expected_counts[client_id]:
            raise ValueError("On-chain num_examples mismatch")
        if onchain["schema_hash"].lower() != self.expected_schema_hash_hex:
            raise ValueError("On-chain schema_hash mismatch")

        return {
            "client_id": client_id,
            "sender": onchain["sender"],
            "tx_hash": tx_hash_hex,
            "block_number": onchain["block_number"],
            "verified": True,
        }