"""Single-use deployment job, separate from all training roles."""
from pathlib import Path
import hashlib
import time
from eth_abi import encode
from eth_utils import keccak, to_checksum_address
from sgod.blockchain.gateway import Gateway, CONFIG_TYPE, b32, require
from sgod.federated.common import read_json, write_json

def main():
    cfg = read_json("/chain/run.json")["config"]
    public = read_json("/chain/public.json")
    urls = ["http://validator"+str(i)+":8545" for i in (1,2,3,4)]
    deployment = dict(chain_id=public["settings"]["chain_id"],rpc_urls=urls,
        accounts=public["accounts"],run_id=cfg["run_id"],
        run_key=hashlib.sha256(cfg["run_id"].encode()).hexdigest(),schema_hash=cfg["schema_hash"],
        initial_hash=cfg["initial_state_sha256"],manifest_hash=cfg["phase1_sha256"])
    deadline = time.monotonic()+180
    while True:
        try:
            gateway = Gateway(deployment,"/run/secrets/admin_key","/deployment/setup_transactions.jsonl")
            if all(int(gateway.rpc("eth_blockNumber",url=u),16)>=2 and
                   int(gateway.rpc("net_peerCount",url=u),16)==3 for u in urls):
                break
        except (OSError,ValueError,RuntimeError):
            if time.monotonic()>deadline:
                raise
        require(time.monotonic()<deadline,"Four-validator startup timed out")
        time.sleep(2)
    artifact = read_json("/chain/artifact.json")
    receipt = gateway.transact("deploy",deployment_data="0x"+artifact["evm"]["bytecode"]["object"]+
        encode(["address"],[public["accounts"]["server"]]).hex())
    address = to_checksum_address(receipt["contractAddress"])
    codes = [gateway.rpc("eth_getCode",[address,"latest"],u) for u in urls]
    require(len(set(codes))==1 and codes[0]!="0x","Contract runtime replication mismatch")
    deployment.update(contract_address=address,runtime_code_hash=keccak(bytes.fromhex(codes[0][2:])).hex())
    server = Gateway(deployment,"/run/secrets/server_key","/deployment/setup_transactions.jsonl")
    run_config = (cfg["rounds"],b32(deployment["initial_hash"]),b32(deployment["schema_hash"]),
        b32(deployment["manifest_hash"]),[public["accounts"]["client_"+str(i)] for i in (1,2,3)],
        [cfg["client_sequence_counts"][str(i)] for i in (1,2,3)])
    server.transact("createRun(bytes32,"+CONFIG_TYPE+")",["bytes32",CONFIG_TYPE],
                    [b32(deployment["run_key"]),run_config])
    write_json("/deployment/deployment.json",deployment)
    print("Contract deployed and real FL run registered:",address,flush=True)

if __name__=="__main__":
    main()
