"""Compile ModelUpdateRegistry.sol, deploy to Besu, authorize server, and create run."""
import json
import os
from pathlib import Path
from eth_account import Account
from solcx import compile_standard, install_solc
from web3 import Web3
from web3.middleware import ExtraDataToPOAMiddleware
from sgod.blockchain.gateway import BlockchainGateway, load_private_key
from sgod.blockchain.protocol import compute_run_key, compute_schema_hash
from sgod.federated.common import state_digest
from sgod.models.cnn_1d import CANConv1D

SOLC_VERSION = "0.8.20"


def compile_contract(sol_path: Path, out_dir: Path) -> tuple[Path, str]:
    install_solc(SOLC_VERSION)
    source = sol_path.read_text(encoding="utf-8")
    compiled = compile_standard(
        {
            "language": "Solidity",
            "sources": {sol_path.name: {"content": source}},
            "settings": {"outputSelection": {"*": {"*": ["abi", "evm.bytecode"]}}},
        },
        solc_version=SOLC_VERSION,
    )
    contract_data = compiled["contracts"][sol_path.name]["ModelUpdateRegistry"]
    abi_path = out_dir / "ModelUpdateRegistry.abi.json"
    abi_path.write_text(json.dumps(contract_data["abi"], indent=2), encoding="utf-8")
    bytecode = contract_data["evm"]["bytecode"]["object"]
    return abi_path, bytecode


def main():
    chain_dir = Path(os.environ.get("SGOD_CHAIN_RUN_DIR", "experiments/blockchain_network_20261214T081804_326507Z"))
    public_info = json.loads((chain_dir / "public.json").read_text(encoding="utf-8"))
    rpc_url = f"http://{public_info['validators'][0].get('name', 'validator1')}:8545"
    chain_id = int(public_info["chain_id"])

    abi_path, bytecode = compile_contract(
        Path("contracts/ModelUpdateRegistry.sol"),
        Path("configs"),
    )

    w3 = Web3(Web3.HTTPProvider(rpc_url))
    w3.middleware_onion.inject(ExtraDataToPOAMiddleware, layer=0)

    admin_key = load_private_key(chain_dir / "secrets/admin.key")
    server_key = load_private_key(chain_dir / "secrets/server.key")
    admin_acct = Account.from_key(admin_key)
    server_acct = Account.from_key(server_key)
    client_addrs = [
        public_info["accounts"]["client_1"],
        public_info["accounts"]["client_2"],
        public_info["accounts"]["client_3"],
    ]

    # 1. Deploy Smart Contract
    Contract = w3.eth.contract(abi=json.loads(abi_path.read_text()), bytecode=bytecode)
    tx = Contract.constructor().build_transaction({
        "from": admin_acct.address,
        "nonce": w3.eth.get_transaction_count(admin_acct.address),
        "chainId": chain_id,
        "gas": 3_000_000,
        "gasPrice": 0,
    })
    receipt = w3.eth.wait_for_transaction_receipt(
        w3.eth.send_raw_transaction(admin_acct.sign_transaction(tx).raw_transaction)
    )
    contract_address = receipt.contractAddress
    print(f"Deployed ModelUpdateRegistry at: {contract_address}")

    # 2. Cấp quyền cho Server
    admin_gw = BlockchainGateway(rpc_url, chain_id, contract_address, abi_path, private_key=admin_key)
    admin_gw._send_tx(admin_gw.contract.functions.setServerAuthorization(server_acct.address, True))

    # 3. Khởi tạo lần chạy trên Blockchain
    fl_cfg = json.loads(Path("configs/federated.json").read_text(encoding="utf-8"))
    run_id = fl_cfg.get("run_id", "sgod_fl_chain_run_01")
    run_key = compute_run_key(run_id)
    model = CANConv1D()
    initial_hash = bytes.fromhex(state_digest(model.state_dict()))
    schema_hash = compute_schema_hash(model)
    manifest_hash = bytes.fromhex(fl_cfg.get("manifest_sha256", "00" * 32))

    server_gw = BlockchainGateway(rpc_url, chain_id, contract_address, abi_path, private_key=server_key)
    server_gw.create_run(
        run_key=run_key,
        client_addresses=client_addrs,
        expected_examples=[107800, 107685, 107603],
        total_rounds=fl_cfg.get("rounds", 3),
        initial_hash=initial_hash,
        schema_hash=schema_hash,
        manifest_hash=manifest_hash,
    )

    # 4. Xuất file configs/blockchain.json
    out_cfg = {
        "enabled": True,
        "rpc_url": rpc_url,
        "chain_id": chain_id,
        "contract_address": contract_address,
        "abi_path": str(abi_path),
        "tx_timeout": public_info["settings"]["transaction_timeout_seconds"],
        "expected_clients": {
            "1": client_addrs[0],
            "2": client_addrs[1],
            "3": client_addrs[2],
        },
    }
    Path("configs/blockchain.json").write_text(json.dumps(out_cfg, indent=2), encoding="utf-8")
    print("Saved configs/blockchain.json and initialized on-chain run successfully.")


if __name__ == "__main__":
    main()