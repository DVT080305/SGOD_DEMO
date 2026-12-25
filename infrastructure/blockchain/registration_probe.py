"""Deploy and exercise run registration on the four-validator local Besu network."""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import hashlib
import json
import time
import urllib.request
from eth_account import Account
from eth_abi import encode, decode
from eth_utils import keccak, to_checksum_address
from probe import RpcError, require, wait_for, read_json, endpoints

CONFIG_TYPE = "(uint32,bytes32,bytes32,bytes32,address[3],uint256[3])"
RUN_TYPE = "(bool,address,"+CONFIG_TYPE+")"

class ContractRpcError(RpcError):
    def __init__(self, error):
        self.data = error.get("data")
        super().__init__(str(error.get("code"))+": "+str(error.get("message")))

def rpc(url, method, params=None):
    request = urllib.request.Request(url, data=json.dumps({
        "jsonrpc":"2.0","id":1,"method":method,"params":params or []}).encode(),
        headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        value = json.load(response)
    if "error" in value:
        raise ContractRpcError(value["error"])
    return value["result"]

def call_data(signature, types=(), values=()):
    return "0x"+(keccak(text=signature)[:4]+encode(list(types),list(values))).hex()

def error_values(value):
    if isinstance(value,str):
        yield value.lower()
    elif isinstance(value,dict):
        for child in value.values():
            yield from error_values(child)
    elif isinstance(value,list):
        for child in value:
            yield from error_values(child)

def exercise(public, artifact, output, check_rounds=False, check_updates=False, check_finalize=False, check_cancel=False):
    urls = endpoints(public)
    cfg = public["settings"]
    accounts = {}
    roles = ("admin","server","client_1","client_2","client_3") if check_updates else ("admin","server","client_1")
    for role in roles:
        account = Account.from_key(Path("/run/secrets/"+role+"_key").read_text().strip())
        require(account.address.lower()==public["accounts"][role].lower(),"Role key mismatch")
        accounts[role] = account
    wait_for(lambda: all(int(rpc(url,"eth_chainId"),16)==cfg["chain_id"] and
                         int(rpc(url,"eth_blockNumber"),16)>=2 for url in urls),
             cfg["startup_timeout_seconds"],"Contract-test network readiness")
    checks = []

    def transact(name, role, data, address=None, succeeds=True):
        account = accounts[role]
        tx = {"chainId":cfg["chain_id"],
              "nonce":int(rpc(urls[0],"eth_getTransactionCount",[account.address,"pending"]),16),
              "gas":3000000,"gasPrice":0,"value":0,"data":data}
        if address:
            tx["to"] = address
        signed = account.sign_transaction(tx)
        started = time.perf_counter()
        tx_hash = rpc(urls[0],"eth_sendRawTransaction",
                      ["0x"+bytes(signed.raw_transaction).hex()])
        receipt = wait_for(lambda: rpc(urls[0],"eth_getTransactionReceipt",[tx_hash]),
                           cfg["transaction_timeout_seconds"],name+" receipt")
        elapsed = time.perf_counter()-started
        require(int(receipt["status"],16)==int(succeeds),name+": unexpected transaction status")
        height = int(receipt["blockNumber"],16)
        wait_for(lambda: all(int(rpc(u,"eth_blockNumber"),16)>=height for u in urls),
                 cfg["transaction_timeout_seconds"],name+" replication")
        checks.append({"name":name,"status":"passed","expected_success":succeeds,
                       "transaction_hash":tx_hash,"block_number":height,
                       "gas_used":int(receipt["gasUsed"],16),"confirmation_seconds":elapsed})
        return receipt

    deployment = transact("deploy_contract","admin",
        "0x"+artifact["evm"]["bytecode"]["object"]+
        encode(["address"],[accounts["server"].address]).hex())
    require(bool(deployment["contractAddress"]),"No deployed contract address")
    address = to_checksum_address(deployment["contractAddress"])
    codes = [rpc(url,"eth_getCode",[address,"latest"]) for url in urls]
    require(len(set(codes))==1 and codes[0]!="0x","Deployed bytecode differs between validators")

    def view(signature, types=(), values=(), returns=(), url=urls[0]):
        raw = rpc(url,"eth_call",[{"to":address,
            "data":call_data(signature,types,values)},"latest"])
        return decode(list(returns),bytes.fromhex(raw.removeprefix("0x")))

    require(view("admin()",returns=["address"])[0].lower()==accounts["admin"].address.lower(),
            "Deployer is not admin")
    require(view("allowedServers(address)",["address"],[accounts["server"].address],["bool"])[0],
            "Initial server not authorized")
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    run_key = hashlib.sha256(("contract-registration-fixture-"+now).encode()).digest()
    clients = [public["accounts"][f"client_{i}"] for i in (1,2,3)]
    hashes = [hashlib.sha256(label).digest() for label in
              (b"fixture-model",b"fixture-schema",b"fixture-manifest")]
    config = (10,*hashes,clients,[107800,107685,107603])
    signature = "createRun(bytes32,"+CONFIG_TYPE+")"
    valid = call_data(signature,["bytes32",CONFIG_TYPE],[run_key,config])
    receipt = transact("server_registers_run","server",valid,address)
    topic = "0x"+keccak(text="RunCreated(bytes32,address,uint32)").hex()
    require(any(log["address"].lower()==address.lower() and log["topics"][0]==topic
                and log["topics"][1]=="0x"+run_key.hex()
                for log in receipt["logs"]),"RunCreated event missing")

    def rejected(name, role, payload, error_signature, error_types=(), error_args=()):
        expected = call_data(error_signature,error_types,error_args).lower()
        try:
            rpc(urls[0],"eth_call",[{"from":accounts[role].address,"to":address,
                                    "data":payload},"latest"])
        except ContractRpcError as error:
            require(any(value.startswith(expected) for value in error_values(error.data)),
                    name+": expected error "+error_signature+", received "+str(error.data))
        else:
            raise ValueError(name+": eth_call unexpectedly succeeded")
        return transact(name,role,payload,address,succeeds=False)

    rejected("duplicate_run_rejected","server",valid,"RunAlreadyExists(bytes32)",["bytes32"],[run_key])
    another_key = hashlib.sha256(run_key+b"another").digest()
    another = call_data(signature,["bytes32",CONFIG_TYPE],[another_key,config])
    rejected("client_cannot_create_run","client_1",another,"Unauthorized()")
    rejected("client_cannot_grant_server_permission","client_1",
             call_data("setServerAllowed(address,bool)",["address","bool"],
                       [accounts["client_1"].address,True]),"Unauthorized()")
    duplicate = list(config)
    duplicate[4] = [clients[0],clients[0],clients[2]]
    rejected("duplicate_clients_rejected","server",
             call_data(signature,["bytes32",CONFIG_TYPE],[another_key,duplicate]),
             "InvalidClient(uint8)",["uint8"],[2])
    empty_count = list(config)
    empty_count[5] = [0,107685,107603]
    rejected("zero_samples_rejected","server",
             call_data(signature,["bytes32",CONFIG_TYPE],[another_key,empty_count]),
             "InvalidClient(uint8)",["uint8"],[1])
    zero_rounds = list(config)
    zero_rounds[0] = 0
    rejected("zero_rounds_rejected","server",
             call_data(signature,["bytes32",CONFIG_TYPE],[another_key,zero_rounds]),
             "InvalidRunConfig()")
    transact("admin_revokes_server","admin",
             call_data("setServerAllowed(address,bool)",["address","bool"],
                       [accounts["server"].address,False]),address)
    rejected("revoked_server_cannot_create_run","server",another,"Unauthorized()")
    transact("admin_restores_server","admin",
             call_data("setServerAllowed(address,bool)",["address","bool"],
                       [accounts["server"].address,True]),address)
    transact("restored_server_registers_new_run","server",another,address)

    expected = (True,accounts["server"].address.lower(),
                (10,*hashes,tuple(a.lower() for a in clients),(107800,107685,107603)))
    for url in urls:
        stored = view("getRun(bytes32)",["bytes32"],[run_key],[RUN_TYPE],url)[0]
        normalized = (stored[0],stored[1].lower(),
                      (*stored[2][:4],tuple(a.lower() for a in stored[2][4]),stored[2][5]))
        require(normalized==expected,"Registered run changed or differs between validators")
        for client_id,client in enumerate(clients,1):
            actual = view("getClientId(bytes32,address)",["bytes32","address"],
                          [run_key,client],["uint8"],url)[0]
            require(actual==client_id,"Account-to-client mapping mismatch")
        outsider = view("getClientId(bytes32,address)",["bytes32","address"],
                        [run_key,accounts["admin"].address],["uint8"],url)[0]
        require(outsider==0,"Unregistered account resolved to a client")
    round_checks_start = len(checks)
    if check_rounds:
        open_signature = "openRound(bytes32,uint32,bytes32)"
        def opening(key=run_key, number=1, model_hash=hashes[0]):
            return call_data(open_signature,["bytes32","uint32","bytes32"],[key,number,model_hash])

        rejected("wrong_initial_hash_rejected","server",
                 opening(model_hash=hashlib.sha256(b"wrong-model").digest()),"InputModelMismatch()")
        rejected("zero_input_hash_rejected","server",
                 opening(model_hash=bytes(32)),"InputModelMismatch()")
        rejected("client_cannot_open_round","client_1",opening(),"Unauthorized()")
        transact("authorize_other_server_for_owner_check","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["client_1"].address,True]),address)
        rejected("other_authorized_server_cannot_open_this_run","client_1",opening(),"Unauthorized()")
        transact("restore_client_only_role","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["client_1"].address,False]),address)
        unknown = hashlib.sha256(run_key+b"unknown").digest()
        rejected("unknown_run_cannot_open_round","server",opening(key=unknown),
                 "UnknownRun(bytes32)",["bytes32"],[unknown])
        rejected("round_zero_rejected","server",opening(number=0),"InvalidRound()")
        rejected("round_above_limit_rejected","server",opening(number=11),"InvalidRound()")
        rejected("cannot_start_with_round_two","server",opening(number=2),"WrongRoundOrder()")
        transact("revoke_server_before_opening","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["server"].address,False]),address)
        rejected("revoked_server_cannot_open_round","server",opening(),"Unauthorized()")
        transact("restore_server_before_opening","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["server"].address,True]),address)
        require(view("lastOpenedRound(bytes32)",["bytes32"],[run_key],["uint32"])[0]==0,
                "Rejected openings changed the run progress")
        opened = transact("owner_opens_first_round","server",opening(),address)
        event_topic = "0x"+keccak(text="RoundOpened(bytes32,uint32,bytes32)").hex()
        require(any(log["topics"][0]==event_topic and log["topics"][1]=="0x"+run_key.hex()
                    and int(log["topics"][2],16)==1 and log["data"]=="0x"+hashes[0].hex()
                    for log in opened["logs"]),"RoundOpened event missing or incorrect")
        rejected("cannot_reopen_round_one","server",opening(),"RoundAlreadyOpened()")
        rejected("cannot_skip_round_two","server",opening(number=3),"WrongRoundOrder()")
        rejected("cannot_open_next_before_finalization","server",opening(number=2),
                 "PreviousRoundNotFinalized()")
        transact("independent_run_can_open_round_one","server",opening(key=another_key),address)
        for url in urls:
            for key in (run_key,another_key):
                state = view("getRound(bytes32,uint32)",["bytes32","uint32"],[key,1],
                             ["(uint8,bytes32,bytes32)"],url)[0]
                require(state==(1,hashes[0],bytes(32)),"Round state differs or was overwritten")
                require(view("lastOpenedRound(bytes32)",["bytes32"],[key],["uint32"],url)[0]==1,
                        "Round progress differs across validators")
        # The round-opening suite stops here; --finalize tests the next transition below.

    update_checks_start = len(checks)
    if check_updates:
        payload_type = "(bytes32,bytes32,bytes32,uint256)"
        commit_signature = "commitUpdate(bytes32,uint32,"+payload_type+")"
        output_hashes = [hashlib.sha256(("fixture-client-"+str(i)).encode()).digest() for i in (1,2,3)]
        payload = (hashes[0],output_hashes[0],hashes[1],107800)
        def committing(value=payload, key=run_key, number=1):
            return call_data(commit_signature,["bytes32","uint32",payload_type],[key,number,value])

        try:
            view("getUpdate(bytes32,uint32,uint8)",["bytes32","uint32","uint8"],
                 [run_key,1,1],["(bool,address,bytes32,bytes32,bytes32,uint256)"])
        except ContractRpcError as error:
            require(any(value.startswith(call_data("UnknownUpdate()").lower())
                        for value in error_values(error.data)),"Unexpected missing-update error")
        else:
            raise ValueError("A client commitment exists before it is submitted")
        rejected("server_cannot_commit_as_client","server",committing(),"Unauthorized()")
        rejected("admin_cannot_commit_as_client","admin",committing(),"Unauthorized()")
        unknown_update_run = hashlib.sha256(run_key+b"unknown-update").digest()
        rejected("unknown_run_update_rejected","client_1",committing(key=unknown_update_run),
                 "UnknownRun(bytes32)",["bytes32"],[unknown_update_run])
        rejected("unopened_round_update_rejected","client_1",committing(number=2),"RoundNotOpen()")
        rejected("round_zero_update_rejected","client_1",committing(number=0),"InvalidRound()")
        rejected("incorrect_input_update_rejected","client_1",
                 committing((hashlib.sha256(b"incorrect-input").digest(),*payload[1:])),
                 "InputModelMismatch()")
        rejected("incorrect_schema_update_rejected","client_1",
                 committing((payload[0],payload[1],hashlib.sha256(b"incorrect-schema").digest(),payload[3])),
                 "SchemaMismatch()")
        rejected("incorrect_sample_count_rejected","client_1",
                 committing((*payload[:3],107801)),"SampleCountMismatch()")
        rejected("zero_sample_count_update_rejected","client_1",
                 committing((*payload[:3],0)),"SampleCountMismatch()")
        rejected("zero_output_update_rejected","client_1",
                 committing((payload[0],bytes(32),*payload[2:])),"InvalidOutputHash()")
        rejected("unchanged_model_update_rejected","client_1",
                 committing((payload[0],payload[0],*payload[2:])),"InvalidOutputHash()")
        require(view("committedUpdateCount(bytes32,uint32)",["bytes32","uint32"],
                     [run_key,1],["uint8"])[0]==0,"Invalid submissions changed the count")
        committed = transact("client_one_commits_update","client_1",committing(),address)
        topic = "0x"+keccak(text="UpdateCommitted(bytes32,uint32,uint8,address,bytes32)").hex()
        matching = [log for log in committed["logs"] if log["topics"][0]==topic]
        require(len(matching)==1 and matching[0]["topics"][1]=="0x"+run_key.hex()
                and int(matching[0]["topics"][2],16)==1 and int(matching[0]["topics"][3],16)==1,
                "Commitment event key mismatch")
        event_sender,event_output = decode(["address","bytes32"],
                                           bytes.fromhex(matching[0]["data"].removeprefix("0x")))
        require(event_sender.lower()==clients[0].lower() and event_output==output_hashes[0],
                "Commitment event identity mismatch")
        changed_output = (payload[0],hashlib.sha256(b"replacement").digest(),*payload[2:])
        rejected("client_cannot_overwrite_commitment","client_1",
                 committing(changed_output),"UpdateAlreadyCommitted()")
        for number,count in ((2,107685),(3,107603)):
            value = (hashes[0],output_hashes[number-1],hashes[1],count)
            transact("client_"+str(number)+"_commits_own_update","client_"+str(number),
                     committing(value),address)
        transact("same_client_can_commit_in_independent_run","client_1",
                 committing(key=another_key),address)
        for url in urls:
            for client_id,count in ((1,107800),(2,107685),(3,107603)):
                stored = view("getUpdate(bytes32,uint32,uint8)",["bytes32","uint32","uint8"],
                              [run_key,1,client_id],
                              ["(bool,address,bytes32,bytes32,bytes32,uint256)"],url)[0]
                expected_update = (True,clients[client_id-1].lower(),
                                   hashes[0],output_hashes[client_id-1],hashes[1],count)
                require((stored[0],stored[1].lower(),*stored[2:])==expected_update,
                        "Commitment identity, metadata or immutable output differs")
            for key,count in ((run_key,3),(another_key,1)):
                actual_count=view("committedUpdateCount(bytes32,uint32)",["bytes32","uint32"],
                                  [key,1],["uint8"],url)[0]
                require(actual_count==count,"Commitment count or run isolation mismatch")
            independent=view("getUpdate(bytes32,uint32,uint8)",["bytes32","uint32","uint8"],
                             [another_key,1,1],["(bool,address,bytes32,bytes32,bytes32,uint256)"],url)[0]
            require(independent[3]==output_hashes[0],"Independent run commitment missing")

    finalization_checks_start = len(checks)
    if check_finalize:
        global_hash = hashlib.sha256(b"fixture-global-round-one").digest()
        def finalizing(key=run_key, number=1, model_hash=global_hash):
            return call_data("finalizeRound(bytes32,uint32,bytes32)",
                             ["bytes32","uint32","bytes32"],[key,number,model_hash])

        rejected("zero_global_hash_rejected","server",finalizing(model_hash=bytes(32)),"InvalidGlobalHash()")
        rejected("client_cannot_finalize","client_1",finalizing(),"Unauthorized()")
        rejected("admin_cannot_finalize","admin",finalizing(),"Unauthorized()")
        unknown_final = hashlib.sha256(run_key+b"unknown-final").digest()
        rejected("unknown_run_cannot_finalize","server",finalizing(key=unknown_final),
                 "UnknownRun(bytes32)",["bytes32"],[unknown_final])
        rejected("unopened_round_cannot_finalize","server",finalizing(number=2),"RoundNotOpen()")
        rejected("round_zero_cannot_finalize","server",finalizing(number=0),"InvalidRound()")
        transact("revoke_server_before_finalization","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["server"].address,False]),address)
        rejected("revoked_server_cannot_finalize","server",finalizing(),"Unauthorized()")
        transact("restore_server_before_finalization","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["server"].address,True]),address)
        transact("authorize_other_server_for_finalization_check","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["client_1"].address,True]),address)
        rejected("other_authorized_server_cannot_finalize_this_run","client_1",finalizing(),"Unauthorized()")
        transact("restore_client_role_after_finalization_check","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["client_1"].address,False]),address)
        finalized = transact("owner_finalizes_round_one","server",finalizing(),address)
        topic = "0x"+keccak(text="RoundFinalized(bytes32,uint32,bytes32)").hex()
        require(any(log["topics"][0]==topic and log["topics"][1]=="0x"+run_key.hex()
                    and int(log["topics"][2],16)==1 and log["data"]=="0x"+global_hash.hex()
                    for log in finalized["logs"]),"RoundFinalized event mismatch")
        rejected("cannot_finalize_twice","server",finalizing(),"RoundNotOpen()")
        rejected("cannot_commit_to_finalized_round","client_1",committing(),"RoundNotOpen()")
        rejected("cannot_reopen_finalized_round","server",opening(),"RoundAlreadyOpened()")
        rejected("next_round_rejects_old_initial_hash","server",
                 opening(number=2),"InputModelMismatch()")
        transact("open_round_two_with_finalized_hash","server",
                 opening(number=2,model_hash=global_hash),address)
        rejected("zero_client_updates_cannot_finalize","server",finalizing(number=2),"MissingClientUpdates()")
        rejected("next_round_rejects_replayed_old_input","client_1",
                 committing(number=2),"InputModelMismatch()")
        for client_id,count in ((1,107800),(2,107685),(3,107603)):
            second_output = hashlib.sha256(("fixture-round-two-client-"+str(client_id)).encode()).digest()
            value = (global_hash,second_output,hashes[1],count)
            transact("client_"+str(client_id)+"_commits_round_two","client_"+str(client_id),
                     committing(value,number=2),address)
            if client_id < 3:
                rejected(str(client_id)+"_client_updates_cannot_finalize","server",
                         finalizing(number=2),"MissingClientUpdates()")
        # A legitimate off-chain average may be unchanged. The contract accepts any nonzero
        # declared global hash; computing/verifying that average belongs to the FL server.
        transact("finalize_round_two_with_nonzero_unchanged_global_hash","server",
                 finalizing(number=2),address)
        for url in urls:
            for number,input_hash in ((1,hashes[0]),(2,global_hash)):
                state=view("getRound(bytes32,uint32)",["bytes32","uint32"],[run_key,number],
                           ["(uint8,bytes32,bytes32)"],url)[0]
                require(state==(2,input_hash,global_hash),"Finalized state or hash chain differs")
            require(view("lastOpenedRound(bytes32)",["bytes32"],[run_key],["uint32"],url)[0]==2,
                    "Round-two progress differs across validators")
            for client_id,count in ((1,107800),(2,107685),(3,107603)):
                old=view("getUpdate(bytes32,uint32,uint8)",["bytes32","uint32","uint8"],
                         [run_key,1,client_id],["(bool,address,bytes32,bytes32,bytes32,uint256)"],url)[0]
                require(old[1].lower()==clients[client_id-1].lower() and old[3]==output_hashes[client_id-1]
                        and old[5]==count,"Finalization changed earlier commitments")
            other=view("getRound(bytes32,uint32)",["bytes32","uint32"],[another_key,1],
                       ["(uint8,bytes32,bytes32)"],url)[0]
            require(other==(1,hashes[0],bytes(32)),"Finalization affected another run")

    cancellation_checks_start = len(checks)
    if check_cancel:
        reason = hashlib.sha256(b"fixture-missing-or-invalid-client-update").digest()
        def cancelling(key=another_key, number=1, code=reason):
            return call_data("cancelRound(bytes32,uint32,bytes32)",
                             ["bytes32","uint32","bytes32"],[key,number,code])

        rejected("client_cannot_cancel","client_1",cancelling(),"Unauthorized()")
        rejected("admin_cannot_cancel","admin",cancelling(),"Unauthorized()")
        transact("authorize_other_server_for_cancel_check","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["client_1"].address,True]),address)
        rejected("other_authorized_server_cannot_cancel_this_run","client_1",cancelling(),"Unauthorized()")
        transact("restore_client_role_after_cancel_check","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["client_1"].address,False]),address)
        transact("revoke_server_before_cancel","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["server"].address,False]),address)
        rejected("revoked_server_cannot_cancel","server",cancelling(),"Unauthorized()")
        transact("restore_server_before_cancel","admin",
                 call_data("setServerAllowed(address,bool)",["address","bool"],
                           [accounts["server"].address,True]),address)
        rejected("empty_cancellation_reason_rejected","server",cancelling(code=bytes(32)),
                 "InvalidCancellationReason()")
        unknown_cancel = hashlib.sha256(run_key+b"unknown-cancel").digest()
        rejected("unknown_run_cannot_cancel","server",cancelling(key=unknown_cancel),
                 "UnknownRun(bytes32)",["bytes32"],[unknown_cancel])
        rejected("unopened_round_cannot_cancel","server",cancelling(number=2),"RoundNotOpen()")
        rejected("round_zero_cannot_cancel","server",cancelling(number=0),"InvalidRound()")
        rejected("finalized_round_cannot_cancel","server",cancelling(key=run_key),"RoundNotOpen()")
        cancelled = transact("owner_cancels_round_with_one_update","server",cancelling(),address)
        topic = "0x"+keccak(text="RoundCancelled(bytes32,uint32,bytes32)").hex()
        require(any(log["topics"][0]==topic and log["topics"][1]=="0x"+another_key.hex()
                    and int(log["topics"][2],16)==1 and log["data"]=="0x"+reason.hex()
                    for log in cancelled["logs"]),"RoundCancelled event mismatch")
        rejected("cannot_cancel_twice_or_replace_reason","server",
                 cancelling(code=hashlib.sha256(b"different-reason").digest()),"RoundNotOpen()")
        rejected("cannot_commit_after_cancel","client_2",
                 committing((hashes[0],output_hashes[1],hashes[1],107685),key=another_key),"RoundNotOpen()")
        rejected("cannot_finalize_cancelled_round","server",finalizing(key=another_key),"RoundNotOpen()")
        rejected("cannot_reopen_cancelled_round","server",opening(key=another_key),"RoundAlreadyOpened()")
        rejected("cannot_advance_after_cancellation","server",opening(key=another_key,number=2),
                 "PreviousRoundNotFinalized()")

        empty_key = hashlib.sha256(run_key+b"empty-cancel").digest()
        full_key = hashlib.sha256(run_key+b"full-cancel").digest()
        for key,label,commit_all in ((empty_key,"empty",False),(full_key,"full",True)):
            transact("register_"+label+"_cancel_run","server",
                     call_data(signature,["bytes32",CONFIG_TYPE],[key,config]),address)
            transact("open_"+label+"_cancel_round","server",opening(key=key),address)
            if commit_all:
                for client_id,count in ((1,107800),(2,107685),(3,107603)):
                    value = (hashes[0],output_hashes[client_id-1],hashes[1],count)
                    transact("client_"+str(client_id)+"_commits_before_full_cancel","client_"+str(client_id),
                             committing(value,key=key),address)
            transact("owner_cancels_"+label+"_round","server",cancelling(key=key),address)
        for url in urls:
            for key,count in ((another_key,1),(empty_key,0),(full_key,3)):
                state=view("getRound(bytes32,uint32)",["bytes32","uint32"],[key,1],
                           ["(uint8,bytes32,bytes32)"],url)[0]
                require(state==(3,hashes[0],bytes(32)),"Cancelled state or hash differs")
                recorded=view("cancellationReason(bytes32,uint32)",["bytes32","uint32"],
                              [key,1],["bytes32"],url)[0]
                require(recorded==reason,"Cancellation reason changed or differs across validators")
                actual_count=view("committedUpdateCount(bytes32,uint32)",["bytes32","uint32"],
                                  [key,1],["uint8"],url)[0]
                require(actual_count==count,"Cancellation changed commitment count")
                for client_id in range(1,count+1):
                    stored=view("getUpdate(bytes32,uint32,uint8)",["bytes32","uint32","uint8"],
                                [key,1,client_id],["(bool,address,bytes32,bytes32,bytes32,uint256)"],url)[0]
                    require(stored[1].lower()==clients[client_id-1].lower()
                            and stored[3]==output_hashes[client_id-1],
                            "Cancellation deleted or changed a commitment")
            primary=view("getRound(bytes32,uint32)",["bytes32","uint32"],[run_key,2],
                         ["(uint8,bytes32,bytes32)"],url)[0]
            require(primary==(2,global_hash,global_hash),"Cancellation affected another finalized run")

    result = {"status":"passed","stage":"phase3_step3f_cancel_round" if check_cancel else "phase3_step3e_finalize_round" if check_finalize else "phase3_step3d_update_commitment" if check_updates else "phase3_step3c_open_round" if check_rounds else "phase3_step3b_registration_transactions",
              "chain_id":cfg["chain_id"],"contract_address":address,"run_key":"0x"+run_key.hex(),
              "checks":checks,"checks_passed":len(checks),
              "round_open_checks":update_checks_start-round_checks_start,
              "update_commitment_checks":finalization_checks_start-update_checks_start,
              "round_finalization_checks":cancellation_checks_start-finalization_checks_start,
              "round_cancellation_checks":len(checks)-cancellation_checks_start,
              "round_cancellation_tested":check_cancel,
              "update_commitments_verified":check_updates,
              "replicated_on_validators":len(urls),"stored_run_unchanged":True,
              "client_ids_verified":True, "round_state_verified":check_rounds,
              "round_finalization_implemented":True, "round_finalization_tested":check_finalize,
              "next_round_success_tested":check_finalize,
              "scope":"Synthetic hash lifecycle only; no model tensors, off-chain FedAvg verification or Flower integration."}
    output.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"status":"passed","contract_address":address,
                      "checks_passed":len(checks),"output":str(output)},indent=2))

if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact",required=True)
    parser.add_argument("--output",required=True)
    parser.add_argument("--rounds",action="store_true")
    parser.add_argument("--updates",action="store_true")
    parser.add_argument("--finalize",action="store_true")
    parser.add_argument("--cancel",action="store_true")
    args=parser.parse_args()
    exercise(read_json(Path("/network/public.json")),read_json(Path(args.artifact)),Path(args.output),check_rounds=args.rounds or args.updates or args.finalize or args.cancel,check_updates=args.updates or args.finalize or args.cancel,check_finalize=args.finalize or args.cancel,check_cancel=args.cancel)
