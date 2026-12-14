"""Gateway for Hyperledger Besu QBFT RPC interactions."""
import json
import time
from dataclasses import dataclass
from pathlib import Path
from eth_account import Account
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from sgod.blockchain.protocol import PROTOCOL_VERSION


def load_private_key(secret_path: str | Path) -> str:
    key = Path(secret_path).read_text(encoding="utf-8").strip()
    if not key.startswith("0x"):
        key = "0x" + key
    return key


@dataclass
class TxReceiptEvidence:
    tx_hash: str
    block_number: int
    gas_used: int
    latency_seconds: float
    contract_address: str


class BlockchainGateway:
    def __init__(self, rpc_url: str, chain_id: int, contract_address: str, abi_path: str | Path,
                 private_key: str | None = None, tx_timeout: int = 30):
        self.w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": tx_timeout}))
        # QBFT / Clique headers use extraData > 32 bytes
        self.w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)
        if not self.w3.is_connected():
            raise ConnectionError(f"Cannot connect to Besu RPC at {rpc_url}")

        actual_chain_id = self.w3.eth.chain_id
        if actual_chain_id != chain_id:
            raise ValueError(f"Chain ID mismatch: expected {chain_id}, got {actual_chain_id}")

        self.chain_id = chain_id
        self.tx_timeout = tx_timeout
        self.contract_address = Web3.to_checksum_address(contract_address)
        abi = json.loads(Path(abi_path).read_text(encoding="utf-8"))
        self.contract = self.w3.eth.contract(address=self.contract_address, abi=abi)

        self.account = Account.from_key(private_key) if private_key else None
        self.address = self.account.address if self.account else None

    def _send_tx(self, fn_call) -> TxReceiptEvidence:
        if self.account is None:
            raise RuntimeError("Gateway initialized in read-only mode without private key")
        t0 = time.perf_counter()
        nonce = self.w3.eth.get_transaction_count(self.address, "pending")
        tx = fn_call.build_transaction({
            "from": self.address,
            "nonce": nonce,
            "chainId": self.chain_id,
            "gas": 500_000,
            "gasPrice": 0,  # Zero-gas permissioned Besu QBFT network
        })
        signed = self.account.sign_transaction(tx)
        tx_hash_bytes = self.w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = self.w3.eth.wait_for_transaction_receipt(tx_hash_bytes, timeout=self.tx_timeout)
        elapsed = time.perf_counter() - t0
        if receipt.status != 1:
            raise RuntimeError(f"Blockchain transaction reverted: {tx_hash_bytes.hex()}")
        return TxReceiptEvidence(
            tx_hash=tx_hash_bytes.hex(),
            block_number=receipt.blockNumber,
            gas_used=receipt.gasUsed,
            latency_seconds=elapsed,
            contract_address=self.contract_address,
        )

    # --- Server operations ---
    def create_run(self, run_key: bytes, client_addresses: list[str], expected_examples: list[int],
                   total_rounds: int, initial_hash: bytes, schema_hash: bytes, manifest_hash: bytes) -> TxReceiptEvidence:
        checksum_clients = [Web3.to_checksum_address(addr) for addr in client_addresses]
        fn = self.contract.functions.createRun(
            run_key, checksum_clients, expected_examples, total_rounds,
            initial_hash, schema_hash, manifest_hash
        )
        return self._send_tx(fn)

    def open_round(self, run_key: bytes, round_num: int, input_hash: bytes) -> TxReceiptEvidence:
        return self._send_tx(self.contract.functions.openRound(run_key, round_num, input_hash))

    def finalize_round(self, run_key: bytes, round_num: int, global_output_hash: bytes,
                       client_output_hashes: list[bytes]) -> TxReceiptEvidence:
        return self._send_tx(
            self.contract.functions.finalizeRound(run_key, round_num, global_output_hash, client_output_hashes)
        )

    def cancel_round(self, run_key: bytes, round_num: int, reason: str) -> TxReceiptEvidence:
        return self._send_tx(self.contract.functions.cancelRound(run_key, round_num, reason))

    # --- Client operations ---
    def register_update(self, run_key: bytes, round_num: int, input_hash: bytes,
                        output_hash: bytes, num_examples: int, schema_hash: bytes) -> TxReceiptEvidence:
        fn = self.contract.functions.registerUpdate(
            PROTOCOL_VERSION, run_key, round_num, input_hash, output_hash, num_examples, schema_hash
        )
        return self._send_tx(fn)

    # --- Read operations ---
    def get_round_state(self, run_key: bytes, round_num: int) -> dict:
        status, in_hash, out_hash, count = self.contract.functions.getRoundState(run_key, round_num).call()
        return {
            "status": status,  # 0: Unopened, 1: Open, 2: Finalized, 3: Cancelled
            "input_hash": in_hash.hex(),
            "output_hash": out_hash.hex(),
            "registered_count": count,
        }

    def get_update(self, run_key: bytes, round_num: int, client_id: int) -> dict:
        rec = self.contract.functions.getUpdate(run_key, round_num, client_id).call()
        return {
            "protocol_version": rec[0],
            "client_id": rec[1],
            "sender": rec[2],
            "input_hash": rec[3].hex(),
            "output_hash": rec[4].hex(),
            "num_examples": rec[5],
            "schema_hash": rec[6].hex(),
            "block_number": rec[7],
            "registered": rec[8],
        }