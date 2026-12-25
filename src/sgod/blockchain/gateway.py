"""Typed contract calls using established Ethereum libraries; no private keys in logs."""
from pathlib import Path
import json
import time
import urllib.request
from eth_account import Account
from eth_abi import encode, decode
from eth_utils import keccak, to_checksum_address

CONFIG_TYPE = "(uint32,bytes32,bytes32,bytes32,address[3],uint256[3])"
RUN_TYPE = "(bool,address,"+CONFIG_TYPE+")"
PAYLOAD_TYPE = "(bytes32,bytes32,bytes32,uint256)"
UPDATE_TYPE = "(bool,address,bytes32,bytes32,bytes32,uint256)"

def require(condition, message):
    if not condition:
        raise ValueError(message)

def data(signature, types=(), values=()):
    return "0x"+(keccak(text=signature)[:4]+encode(list(types),list(values))).hex()

def b32(value):
    raw = bytes.fromhex(value.removeprefix("0x"))
    require(len(raw)==32, "Expected bytes32")
    return raw

class Gateway:
    def __init__(self, deployment, key_path=None, log_path=None):
        self.deployment = deployment
        self.urls = deployment.get("rpc_urls", ["http://validator1:8545"])
        self.chain_id = deployment["chain_id"]
        self.address = deployment.get("contract_address")
        self.account = Account.from_key(Path(key_path).read_text().strip()) if key_path else None
        self.log_path = Path(log_path) if log_path else None
        require(int(self.rpc("eth_chainId"),16)==self.chain_id, "Wrong chain ID")
        if self.address:
            code = self.rpc("eth_getCode", [self.address,"latest"])
            require(keccak(bytes.fromhex(code[2:])).hex()==deployment["runtime_code_hash"],
                    "Contract runtime code mismatch")
            require(self.view("PROTOCOL_VERSION()", returns=["uint256"])[0]==1,
                    "Unsupported contract protocol")

    def rpc(self, method, params=None, url=None):
        request = urllib.request.Request(url or self.urls[0], data=json.dumps({
            "jsonrpc":"2.0", "id":1, "method":method, "params":params or []}).encode(),
            headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            result = json.load(response)
        if "error" in result:
            raise RuntimeError("Blockchain RPC: "+str(result["error"]))
        return result["result"]

    def view(self, signature, types=(), values=(), returns=(), url=None):
        raw = self.rpc("eth_call", [{"to":self.address,"data":data(signature,types,values)},"latest"],url)
        return decode(list(returns),bytes.fromhex(raw[2:]))

    def transact(self, method, types=(), values=(), deployment_data=None):
        require(self.account is not None,"Signing account required")
        payload = deployment_data or data(method,types,values)
        tx = dict(chainId=self.chain_id, nonce=int(self.rpc("eth_getTransactionCount",
                  [self.account.address,"pending"]),16), gas=5000000, gasPrice=0, value=0, data=payload)
        if not deployment_data:
            tx["to"] = to_checksum_address(self.address)
        signed = self.account.sign_transaction(tx)
        started = time.perf_counter()
        tx_hash = self.rpc("eth_sendRawTransaction",["0x"+bytes(signed.raw_transaction).hex()])
        require(tx_hash.lower()=="0x"+bytes(signed.hash).hex(),"Transaction hash mismatch")
        deadline = time.monotonic()+90
        receipt = None
        while time.monotonic()<deadline:
            receipt = self.rpc("eth_getTransactionReceipt",[tx_hash])
            if receipt:
                break
            time.sleep(.25)
        require(receipt is not None,"Transaction confirmation timed out")
        require(int(receipt["status"],16)==1,"Contract transaction reverted: "+method)
        # QBFT finality plus identical receipt block on all four independent validators.
        for url in self.urls:
            while time.monotonic()<deadline:
                other = self.rpc("eth_getTransactionReceipt",[tx_hash],url)
                if other:
                    require(other["blockHash"]==receipt["blockHash"] and other["status"]==receipt["status"],
                            "Validator receipt disagreement")
                    break
                time.sleep(.25)
            else:
                raise TimeoutError("Four-validator receipt replication timed out")
        evidence = dict(method=method, transaction_hash=tx_hash, sender=self.account.address,
                        gas_used=int(receipt["gasUsed"],16), block_number=int(receipt["blockNumber"],16),
                        confirmation_seconds=time.perf_counter()-started,
                        raw_transaction_bytes=len(signed.raw_transaction), replicated_validators=len(self.urls))
        if self.log_path:
            with self.log_path.open("a",encoding="utf-8") as stream:
                stream.write(json.dumps(evidence)+"\n")
        return receipt

    def round(self, round_number):
        return self.view("getRound(bytes32,uint32)",["bytes32","uint32"],
                         [b32(self.deployment["run_key"]),round_number],["(uint8,bytes32,bytes32)"])[0]
