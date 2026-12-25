"""Verify identity, freshness and immutable commitments before allowing FedAvg."""
from pathlib import Path
import hashlib
import json
from eth_account import Account
from eth_account.messages import encode_defunct
from sgod.blockchain.gateway import Gateway, b32, data, require, UPDATE_TYPE, PAYLOAD_TYPE, RUN_TYPE
from sgod.federated.common import read_json, write_json

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True)

def schema_digest(state, dataset):
    spec = dict(tensors=[[k,str(v.dtype),list(v.shape)] for k,v in sorted(state.items())],
                window=64, features=dataset.get("feature_names",dataset.get("features")),
                labels=["Normal","DoS","Fuzzy","Gear","RPM"], state_digest_version=1)
    return hashlib.sha256(canonical(spec).encode()).hexdigest()

def proof_payload(deployment, client_id, round_number, node_id, input_hash, output_hash, count, tx_hash):
    return dict(protocol="SGOD_UPDATE_V1",chain_id=deployment["chain_id"],
                contract=deployment["contract_address"].lower(),run_key=deployment["run_key"],
                schema_hash=deployment["schema_hash"],client_id=client_id,round=round_number,
                node_id=str(node_id),input_hash=input_hash,output_hash=output_hash,
                num_examples=count,transaction_hash=tx_hash.lower())

def sign_proof(account, payload):
    return "0x"+bytes(account.sign_message(encode_defunct(text=canonical(payload))).signature).hex()

def check_signature(payload, signature, expected):
    recovered = Account.recover_message(encode_defunct(text=canonical(payload)),signature=signature)
    require(recovered.lower()==expected.lower(),"Client signature identity mismatch")

class Coordinator:
    def __init__(self, config, output=Path("/output"), state=None):
        self.config, self.output = config, Path(output)
        self.deployment = read_json("/chain/deployment.json")
        require(config["schema_hash"]==self.deployment["schema_hash"],"Schema configuration mismatch")
        if state is not None:
            require(schema_digest(state,config["dataset_metadata"])==self.deployment["schema_hash"],
                    "Actual model/data schema mismatch")
        self.gateway = Gateway(self.deployment,"/run/secrets/account_key",self.output/"transactions.jsonl")
        self.key = b32(self.deployment["run_key"])
        self.active_round = None
        self.aggregation_started = False
        role = "server" if config["role"]=="server" else "client_"+str(config["client_id"])
        require(self.gateway.account.address.lower()==self.deployment["accounts"][role].lower(),"Role key mismatch")
        require(self.deployment["run_id"]==config["run_id"] and
                self.deployment["initial_hash"]==config["initial_state_sha256"] and
                self.deployment["manifest_hash"]==config["phase1_sha256"],"Deployment provenance mismatch")
        exists,server,registered = self.gateway.view("getRun(bytes32)",["bytes32"],[self.key],[RUN_TYPE])[0]
        expected_clients = [self.deployment["accounts"]["client_"+str(i)].lower() for i in (1,2,3)]
        require(exists and server.lower()==self.deployment["accounts"]["server"].lower() and
                registered[0]==config["rounds"] and registered[1]==b32(self.deployment["initial_hash"]) and
                registered[2]==b32(self.deployment["schema_hash"]) and registered[3]==b32(config["phase1_sha256"]) and
                [a.lower() for a in registered[4]]==expected_clients and
                list(registered[5])==[config["client_sequence_counts"][str(i)] for i in (1,2,3)],
                "On-chain run configuration mismatch")

    def open_round(self, number, input_hash):
        self.active_round, self.aggregation_started = number, False
        self.gateway.transact("openRound(bytes32,uint32,bytes32)",["bytes32","uint32","bytes32"],
                              [self.key,number,b32(input_hash)])
        self.check_input(number,input_hash)

    def check_input(self, number, input_hash):
        status,registered,_ = self.gateway.round(number)
        require(status==1 and registered==b32(input_hash),"Round not open for this input model")

    def commit(self, number, node_id, input_hash, output_hash, count, skip=False):
        self.check_input(number,input_hash)
        payload = (b32(input_hash),b32(output_hash),b32(self.deployment["schema_hash"]),count)
        tx_hash = "0x"+"00"*32
        if not skip:
            receipt = self.gateway.transact("commitUpdate(bytes32,uint32,"+PAYLOAD_TYPE+")",
                      ["bytes32","uint32",PAYLOAD_TYPE],[self.key,number,payload])
            tx_hash = receipt["transactionHash"]
        proof = proof_payload(self.deployment,self.config["client_id"],number,node_id,
                              input_hash,output_hash,count,tx_hash)
        return dict(proof=canonical(proof),signature=sign_proof(self.gateway.account,proof))

    def verify(self, number, node_id, input_hash, output_hash, count, client_id, audit):
        expected = self.deployment["accounts"]["client_"+str(client_id)]
        proof = json.loads(audit["proof"])
        wanted = proof_payload(self.deployment,client_id,number,node_id,input_hash,output_hash,
                               count,proof["transaction_hash"])
        require(proof==wanted,"Signed update metadata or freshness mismatch")
        check_signature(proof,audit["signature"],expected)
        self.check_input(number,input_hash)
        try:
            update = self.gateway.view("getUpdate(bytes32,uint32,uint8)",["bytes32","uint32","uint8"],
                         [self.key,number,client_id],[UPDATE_TYPE])[0]
        except RuntimeError as error:
            raise ValueError("Client commitment is missing or unreadable: "+str(error)) from error
        require(update[0] and update[1].lower()==expected.lower() and update[2]==b32(input_hash) and
                update[3]==b32(output_hash) and update[4]==b32(self.deployment["schema_hash"]) and update[5]==count,
                "Immutable blockchain commitment differs from received update")
        tx_hash = proof["transaction_hash"]
        receipt = self.gateway.rpc("eth_getTransactionReceipt",[tx_hash])
        tx = self.gateway.rpc("eth_getTransactionByHash",[tx_hash])
        encoded = data("commitUpdate(bytes32,uint32,"+PAYLOAD_TYPE+")",["bytes32","uint32",PAYLOAD_TYPE],
                       [self.key,number,(b32(input_hash),b32(output_hash),b32(self.deployment["schema_hash"]),count)])
        require(receipt and tx and int(receipt["status"],16)==1 and tx["from"].lower()==expected.lower() and
                tx["to"].lower()==self.gateway.address.lower() and tx["input"].lower()==encoded.lower(),
                "Commit transaction reference does not match update")
        return dict(client_id=client_id,signer=expected,transaction_hash=tx_hash,
                    commitment_verified=True,signature_verified=True)

    def finalize(self, number, output_hash):
        self.gateway.transact("finalizeRound(bytes32,uint32,bytes32)",["bytes32","uint32","bytes32"],
                              [self.key,number,b32(output_hash)])
        status,_,registered = self.gateway.round(number)
        require(status==2 and registered==b32(output_hash),"Global model finalization mismatch")
        self.active_round = None

    def abort(self, error):
        if self.active_round is None:
            return
        evidence = dict(round=self.active_round,error=str(error),aggregation_started=self.aggregation_started,
                        cancellation_confirmed=False)
        try:
            if self.gateway.round(self.active_round)[0]==1:
                reason = hashlib.sha256(str(error).encode()).digest()
                receipt = self.gateway.transact("cancelRound(bytes32,uint32,bytes32)",
                    ["bytes32","uint32","bytes32"],[self.key,self.active_round,reason])
                evidence.update(cancellation_confirmed=self.gateway.round(self.active_round)[0]==3,
                                cancellation_transaction=receipt["transactionHash"])
        except Exception as cancellation_error:
            evidence["cancellation_error"] = str(cancellation_error)
        write_json(self.output/"integrity_failure.json",evidence)
        self.active_round = None
