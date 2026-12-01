"""Exercise a real QBFT network with a signed hash transaction and denied sender."""
from pathlib import Path
from eth_account import Account
import argparse
import hashlib
import json
import time
import urllib.error
import urllib.request

class RpcError(RuntimeError):
    pass

def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))

def require(condition, message):
    if not condition:
        raise ValueError(message)

def rpc(url, method, params=None, timeout=5):
    payload = {"jsonrpc":"2.0", "id":1, "method":method, "params":params or []}
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.load(response)
    if "error" in result:
        error = result["error"]
        raise RpcError(f'{error.get("code")}: {error.get("message")}')
    return result["result"]

def wait_for(callback, timeout, description):
    deadline = time.monotonic()+timeout
    last_error = "condition not ready"
    while time.monotonic() < deadline:
        try:
            value = callback()
            if value:
                return value
        except (OSError, ValueError, RpcError) as error:
            last_error = str(error)
        time.sleep(2)
    raise TimeoutError(f"{description}: {last_error}")

def endpoints(public):
    return [f'http://{v["name"]}:8545' for v in public["validators"]]

def verify(public, output):
    cfg = public["settings"]
    urls = endpoints(public)
    started = time.perf_counter()
    def call(url, method, params=None):
        return rpc(url, method, params, cfg["rpc_timeout_seconds"])
    def ready():
        return all(int(call(url, "eth_chainId"),16) == cfg["chain_id"]
                   and int(call(url, "net_peerCount"),16) == 3
                   and int(call(url, "eth_blockNumber"),16) >= 2 for url in urls)
    wait_for(ready, cfg["startup_timeout_seconds"], "Four connected validators")
    expected_validators = {v["address"].lower() for v in public["validators"]}
    allowed = {address.lower() for role,address in public["accounts"].items()
               if role != "denied"}
    expected_enodes = {v["enode"] for v in public["validators"]}
    nodes = []
    for url in urls:
        validators = call(url, "qbft_getValidatorsByBlockNumber", ["latest"])
        require({v.lower() for v in validators} == expected_validators,
                "Unexpected QBFT validator set")
        accounts = call(url, "perm_getAccountsAllowlist")
        require({a.lower() for a in accounts} == allowed, "Account allowlist mismatch")
        enodes = call(url, "perm_getNodesAllowlist")
        require(set(enodes) == expected_enodes, "Node allowlist mismatch")
        nodes.append({"url":url, "version":call(url, "web3_clientVersion"),
                      "peers":int(call(url, "net_peerCount"),16),
                      "validator_count":len(validators),
                      "account_permissioning_verified":True,
                      "node_allowlist_verified":True})
    start_height = min(int(call(u, "eth_blockNumber"),16) for u in urls)
    sender = Account.from_key(Path("/run/secrets/client_1_key").read_text().strip())
    require(sender.address.lower() == public["accounts"]["client_1"].lower(),
            "Signing key does not match authorized client account")
    payload = b"SGOD phase 3 step 2 blockchain connectivity probe"
    digest = hashlib.sha256(payload).hexdigest()
    nonce = int(call(urls[0], "eth_getTransactionCount", [sender.address,"pending"]),16)
    tx = {"chainId":cfg["chain_id"], "nonce":nonce, "to":sender.address,
          "value":0, "gas":100000, "gasPrice":0, "data":"0x"+digest}
    signed = sender.sign_transaction(tx)
    sent = time.perf_counter()
    tx_hash = call(urls[0], "eth_sendRawTransaction",
                   ["0x"+bytes(signed.raw_transaction).hex()])
    receipt = wait_for(lambda: call(urls[0], "eth_getTransactionReceipt",[tx_hash]),
                       cfg["transaction_timeout_seconds"], "Hash transaction receipt")
    confirmation_seconds = time.perf_counter()-sent
    require(int(receipt["status"],16) == 1, "Hash transaction reverted")
    require(tx_hash.lower() == "0x"+bytes(signed.hash).hex().lower(), "Transaction hash mismatch")
    block_number = int(receipt["blockNumber"],16)
    wait_for(lambda: all(int(call(u,"eth_blockNumber"),16) >= block_number for u in urls),
             cfg["transaction_timeout_seconds"], "Transaction replication")
    observed = []
    for url in urls:
        record = call(url, "eth_getTransactionByHash", [tx_hash])
        other_receipt = call(url, "eth_getTransactionReceipt", [tx_hash])
        require(record is not None and other_receipt is not None,
                "Transaction missing from validator")
        require(record["input"].lower() == "0x"+digest, "Stored hash differs")
        require(record["from"].lower() == sender.address.lower(), "Sender differs")
        require(other_receipt["blockHash"] == receipt["blockHash"],
                "Validators disagree on committed block")
        require(int(other_receipt["status"],16) == 1, "Replica receipt failed")
        observed.append({"url":url, "block_hash":other_receipt["blockHash"],
                         "stored_hash_verified":True})
    denied = Account.from_key(Path("/run/secrets/denied_key").read_text().strip())
    require(denied.address.lower() == public["accounts"]["denied"].lower(),
            "Denied test key mismatch")
    require(int(call(urls[0],"eth_getBalance",[denied.address,"latest"]),16) > 0,
            "Denied account must be funded to isolate permission rejection")
    denied_tx = dict(tx, nonce=0, to=denied.address)
    denied_signed = denied.sign_transaction(denied_tx)
    rejection_results = []
    for url in urls:
        try:
            call(url,"eth_sendRawTransaction",["0x"+bytes(denied_signed.raw_transaction).hex()])
        except RpcError as error:
            reason = str(error)
            require(any(word in reason.lower() for word in
                        ("authoriz", "permission", "allowlist", "allowlisted")),
                    "Denied sender failed for a reason other than permissioning: "+reason)
            rejection_results.append({"url":url, "rejected":True, "reason":reason})
        else:
            raise ValueError("Unauthorized sender was accepted by "+url)
    wait_for(lambda: all(int(call(u,"eth_blockNumber"),16) >= start_height+2 for u in urls),
             cfg["transaction_timeout_seconds"], "Continued block production")
    result = {
        "status":"passed", "stage":"phase3_step2_network",
        "chain_id":cfg["chain_id"], "validators":nodes,
        "payload_description":payload.decode(),
        "payload_sha256":digest, "transaction_hash":tx_hash,
        "transaction_block_number":block_number,
        "transaction_block_hash":receipt["blockHash"],
        "confirmation_seconds":confirmation_seconds,
        "replication":observed, "unauthorized_sender_checks":rejection_results,
        "block_production_verified":True, "elapsed_seconds":time.perf_counter()-started,
        "scope":"Real hash transaction only; no model contract, poisoning defense or FL integration."
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"status":result["status"], "validators":len(nodes),
                      "hash_replicated":len(observed),
                      "unauthorized_sender_rejected":len(rejection_results),
                      "output":str(output)},indent=2))

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public", default="/network/public.json")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    verify(read_json(args.public), Path(args.output))
