"""Protocol constants, canonical schema hashing, and cryptographic proof signing."""
import hashlib
import json
from eth_account import Account
from eth_account.messages import encode_defunct
from sgod.models.cnn_1d import CANConv1D

PROTOCOL_VERSION = 1

FEATURE_ORDER = [
    "can_id", "dlc", "data_0", "data_1", "data_2", "data_3", "data_4", "data_5",
    "data_6", "data_7", "delta_t", "id_freq", "payload_entropy", "hamming_dist",
    "byte_mean", "byte_std", "byte_min", "byte_max", "zero_byte_ratio",
    "id_delta_t", "rolling_id_count", "rolling_dlc_mean", "is_extended", "is_rtr",
]
CLASS_ORDER = ["Normal", "DoS", "Fuzzy", "Gear", "RPM"]
WINDOW_SIZE = 64


def compute_run_key(run_id: str) -> bytes:
    """Return 32-byte SHA-256 of UTF-8 run_id."""
    return hashlib.sha256(run_id.encode("utf-8")).digest()


def compute_schema_hash(model: CANConv1D | None = None) -> bytes:
    """Deterministic 32-byte SHA-256 of model tensor schema, features, window, and labels."""
    model = model or CANConv1D()
    state = model.state_dict()
    tensors = [
        {"name": name, "dtype": str(state[name].dtype), "shape": list(state[name].shape)}
        for name in sorted(state.keys())
    ]
    payload = {
        "protocol_version": PROTOCOL_VERSION,
        "tensors": tensors,
        "features": FEATURE_ORDER,
        "window_size": WINDOW_SIZE,
        "classes": CLASS_ORDER,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).digest()


def build_reply_proof_payload(
    *,
    chain_id: int,
    contract_address: str,
    run_key_hex: str,
    round_num: int,
    client_id: int,
    flower_node_id: int,
    input_hash_hex: str,
    output_hash_hex: str,
    num_examples: int,
    schema_hash_hex: str,
    tx_hash_hex: str,
) -> str:
    """Canonical string binding Flower reply metadata to the on-chain transaction."""
    data = {
        "protocol_version": PROTOCOL_VERSION,
        "chain_id": int(chain_id),
        "contract_address": contract_address.lower(),
        "run_key": run_key_hex.lower(),
        "round": int(round_num),
        "client_id": int(client_id),
        "flower_node_id": int(flower_node_id),
        "input_hash": input_hash_hex.lower(),
        "output_hash": output_hash_hex.lower(),
        "num_examples": int(num_examples),
        "schema_hash": schema_hash_hex.lower(),
        "tx_hash": tx_hash_hex.lower(),
    }
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def sign_payload(payload: str, private_key_hex: str) -> str:
    msg = encode_defunct(text=payload)
    signed = Account.sign_message(msg, private_key=private_key_hex)
    return signed.signature.hex()


def recover_signer(payload: str, signature_hex: str) -> str:
    msg = encode_defunct(text=payload)
    return Account.recover_message(msg, signature=signature_hex)