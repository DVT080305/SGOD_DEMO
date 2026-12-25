"""Export final chain state independently from the trainer, across all validators."""
from sgod.blockchain.gateway import Gateway, b32, UPDATE_TYPE, require
from sgod.federated.common import read_json, write_json

def main():
    deployment = read_json("/chain/deployment.json")
    cfg = read_json("/run_config/node.json")
    gateway = Gateway(deployment)
    key = b32(deployment["run_key"])
    observed = []
    for url in gateway.urls:
        last = gateway.view("lastOpenedRound(bytes32)",["bytes32"],[key],["uint32"],url)[0]
        rounds = []
        for number in range(1,last+1):
            status, input_hash, output_hash = gateway.view("getRound(bytes32,uint32)",
                ["bytes32","uint32"],[key,number],["(uint8,bytes32,bytes32)"],url)[0]
            count = gateway.view("committedUpdateCount(bytes32,uint32)",
                ["bytes32","uint32"],[key,number],["uint8"],url)[0]
            rounds.append(dict(round=number,status=status,input_hash=input_hash.hex(),
                               output_hash=output_hash.hex(),committed_count=count))
        observed.append(dict(last_opened_round=last,rounds=rounds))
    require(all(item==observed[0] for item in observed),"Final chain states disagree")
    write_json("/output/ledger_state.json",dict(observed[0],replicated_validators=len(observed),
                                               contract=deployment["contract_address"]))

if __name__=="__main__":
    main()
