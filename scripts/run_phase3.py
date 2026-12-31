"""Run reproducible FL + Besu training and integrity/poisoning experiments."""
from pathlib import Path
import argparse
import copy
import json
import os
import re
import subprocess
import sys
import traceback
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
import blockchain_network as network
from sgod.federated.launch import prepare, source_hashes
from sgod.federated.common import read_json, write_json, sha256
from sgod.blockchain.coordinator import schema_digest
import torch

ROLES = ("server","client_1","client_2","client_3")
ATTACKS = ("tamper_after_commit","replay","forged_signature","missing_commit","poison_before_commit")

def bind(source, target, read_only=True):
    return dict(type="bind",source=Path(source).resolve().as_posix(),target=target,
                read_only=read_only,bind=dict(create_host_path=False))

def expanded(path, env):
    return json.loads(re.sub(r"\$\{([A-Z0-9_]+)(?::[^}]*)?\}",
                            lambda match:env[match[1]],path.read_text(encoding="utf-8-sig")))

def execute(network_dir, mode="smoke", attack=None, control=False, build=True, update_norm_ratio=None,
            baseline_run=None):
    directory = prepare(ROOT,ROOT/"configs/federated.json",mode,baseline_run)
    run = read_json(directory/"run.json")
    cfg = run["config"]
    if attack:
        cfg["rounds"] = 2 if attack=="replay" else 1
    cfg.update(blockchain=not control,experiment_kind="control" if control else attack or "honest")
    if update_norm_ratio is not None:
        cfg["update_norm_ratio"] = update_norm_ratio
    if attack:
        cfg["attack"] = dict(kind=attack,client_id=1,round=2 if attack=="replay" else 1)
    initial = torch.load(ROOT/run["initial_weights_path"],map_location="cpu",weights_only=True)
    dataset = read_json(Path(run["local_data_mounts"]["server"])/"dataset.json")
    cfg["schema_hash"] = schema_digest(initial,dataset)
    for role in ROLES:
        node_path = directory/"inputs"/(role+".json")
        node = read_json(node_path)
        node.update(cfg)
        write_json(node_path,node)
    env = run["environment"]
    env["SGOD_IMAGE"] = "sgod-fl-blockchain:0.1.0"
    spec = expanded(ROOT/"compose.yaml",env)
    for role in ROLES:
        service = spec["services"][role]
        service["build"]["context"] = ROOT.as_posix()
        service["mem_limit"] = "1536m" if role=="server" else "1024m"
    if not control:
        metadata = read_json(network_dir/"run.json")
        env.update(SGOD_CHAIN_RUN_DIR=network_dir.as_posix(),
                   SGOD_BESU_IMAGE=metadata["config"]["besu_image"],
                   SGOD_CHAIN_TOOLS_IMAGE=metadata["config"]["tools_image"])
        chain = expanded(ROOT/"infrastructure/blockchain/compose.yaml",env)
        chain["services"].pop("tools")
        for i in (1,2,3,4):
            service = chain["services"]["validator"+str(i)]
            service["mem_limit"] = "640m"
            service["environment"]["JAVA_OPTS"] = "-Xms64m -Xmx256m -XX:ActiveProcessorCount=2"
        spec["services"].update(chain["services"])
        for key in ("networks","volumes","secrets"):
            spec.setdefault(key,{}).update(chain.get(key,{}))
        deployment_dir = directory/"deployment"
        deployment_dir.mkdir()
        artifact_report = read_json(ROOT/"reports/phase3_contract_registration.json")
        require_source = sha256(ROOT/"contracts/ModelUpdateRegistry.sol")
        if artifact_report["source_sha256"]!=require_source:
            raise ValueError("Contract source changed; recompile before running phase 3")
        artifact = ROOT/artifact_report["artifact"]
        run["contract_artifact_sha256"] = sha256(artifact)
        for role in ("admin",*ROLES):
            spec["secrets"]["fl_"+role] = dict(file=(network_dir/"secrets"/(role+".key")).as_posix())
        for role in ROLES:
            service = spec["services"][role]
            service["networks"] = ["federation","chain"]
            service["secrets"] = [dict(source="fl_"+role,target="account_key")]
            service["volumes"].append(bind(deployment_dir/"deployment.json","/chain/deployment.json"))
        spec["services"]["deploy"] = dict(image=env["SGOD_IMAGE"],entrypoint=["python"],
            command=["-m","sgod.blockchain.deploy"],networks=["chain"],profiles=["tools"],
            user="10001:10001",cpus=1,mem_limit="768m",cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            secrets=[dict(source="fl_admin",target="admin_key"),dict(source="fl_server",target="server_key")],
            volumes=[bind(network_dir/"public.json","/chain/public.json"),
                     bind(directory/"run.json","/chain/run.json"),bind(artifact,"/chain/artifact.json"),
                     bind(deployment_dir,"/deployment",False)])
    write_json(directory/"compose.phase3.json",spec)
    run["phase3"] = dict(network_run=network_dir.relative_to(ROOT).as_posix() if network_dir else None,
                         kind=cfg["experiment_kind"],ledger_enabled=not control)
    run["source_sha256"] = dict(source_hashes(ROOT),**{
        p.relative_to(ROOT).as_posix():sha256(p) for p in [ROOT/"scripts/run_phase3.py",
        ROOT/"contracts/ModelUpdateRegistry.sol",ROOT/"configs/blockchain_network.json"]})
    write_json(directory/"run.json",run)
    compose = ["docker","compose","--project-name",run["project_name"],"-f",str(directory/"compose.phase3.json")]
    def command(args, name, timeout=1800, check=True):
        print("Phase 3:",cfg["experiment_kind"],name,str(directory),flush=True)
        with (directory/(name+".log")).open("wb") as stream:
            result = subprocess.run(args,cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT,timeout=timeout)
        text = (directory/(name+".log")).read_text(encoding="utf-8",errors="replace")
        if check and result.returncode:
            raise RuntimeError(name+" failed; see "+str(directory/(name+".log")))
        return text
    try:
        command(compose+["config","--quiet"],"compose_validate")
        if build:
            command(compose+["build","server"],"build")
        image = json.loads(command(["docker","image","inspect",env["SGOD_IMAGE"]],"image_inspect"))
        write_json(directory/"image.json",image)
        image_sources = json.loads(command(["docker","run","--rm","--network","none","--entrypoint","python",
            env["SGOD_IMAGE"],"-c","import pathlib,hashlib,json; root=pathlib.Path('/app'); "
            "paths=[*root.glob('src/sgod/**/*.py'),root/'pyproject.toml',*root.glob('requirements*.txt')]; "
            "print(json.dumps({p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}))"],
            "verify_image_sources",120))
        if not image_sources or any(sha256(ROOT/name)!=value for name,value in image_sources.items()):
            raise ValueError("Docker image is stale; rerun without --no-build")
        if set(name for name in run["source_sha256"] if name.startswith("src/"))-set(image_sources):
            raise ValueError("Docker image is missing source modules")
        if not control:
            command(compose+["run","--rm","--no-deps","init_data"],"init_data",120)
            command(compose+["up","-d",*["validator"+str(i) for i in (1,2,3,4)]],"validators",120)
            command(compose+["run","--rm","--no-deps","deploy"],"deploy",300)
        command(compose+["up","-d","--wait","--wait-timeout","300","--no-build",*ROLES],"startup",360)
        ids = command(compose+["ps","-q",*ROLES],"container_ids").split()
        inspections = json.loads(command(["docker","inspect",*ids],"container_inspect"))
        if len(inspections)!=4:
            raise ValueError("Expected four FL nodes")
        for inspection in inspections:
            role = inspection["Config"]["Labels"]["com.docker.compose.service"]
            mounts = {m["Destination"]:m for m in inspection["Mounts"]}
            wanted = {"/dataset","/output","/run_config/node.json"}
            if role=="server":
                wanted.add("/initial/weights.pt")
            if not control:
                wanted.update(("/chain/deployment.json","/run/secrets/account_key"))
            if set(mounts)!=wanted or any(m["RW"] for target,m in mounts.items() if target!="/output"):
                raise ValueError("Unexpected or writable role input mounts")
            expected = run["local_data_mounts"][role].replace("\\","/").split(":",1)[-1].lower()
            if not mounts["/dataset"]["Source"].replace("\\","/").lower().endswith(expected):
                raise ValueError("Wrong data partition mounted")
            if not control:
                key_source = mounts["/run/secrets/account_key"]["Source"].replace("\\","/")
                if not key_source.endswith("/secrets/"+role+".key"):
                    raise ValueError("Wrong signing key mounted")
        write_json(directory/"mount_acceptance.json",dict(status="passed",test_not_mounted=True,
            role_data_read_only=True,own_signing_key_only=not control))
        command(compose+["exec","-T","server","flwr","run","/app","sgod-local","--stream"],
                "training",cfg["rounds"]*cfg["round_timeout_seconds"]+300,check=False)
        if not control:
            command(compose+["run","--rm","--no-deps","--entrypoint","python","server",
                             "-m","sgod.blockchain.verify_run"],"verify_chain",180)
        rejected = attack in ATTACKS[:-1] or (attack == "poison_before_commit" and update_norm_ratio is not None)
        history = read_json(directory/"server/history.json")
        if rejected:
            failure = read_json(directory/"server/integrity_failure.json")
            executed = read_json(directory/"client_1/attack_executed.json")
            ledger = read_json(directory/"server/ledger_state.json")
            failed_round = cfg["attack"]["round"]
            if (not executed["executed"] or failure["round"]!=failed_round or failure["aggregation_started"] or
                    not failure["cancellation_confirmed"] or ledger["rounds"][-1]["status"]!=3 or
                    any(h["round"]>=failed_round for h in history) or (directory/"server/acceptance.json").exists()):
                raise ValueError("Attack did not fail closed before aggregation")
            expected_error = {"tamper_after_commit":"Immutable blockchain commitment",
                "replay":"Stale round", "forged_signature":"Client signature identity mismatch",
                "missing_commit":"Client commitment is missing",
                "poison_before_commit":"Suspicious update norm"}[attack]
            if expected_error not in failure["error"]:
                raise ValueError("Rejected for an unexpected reason: "+failure["error"])
            if attack=="missing_commit" and ledger["rounds"][-1]["committed_count"]!=2:
                raise ValueError("Missing-commit test did not leave exactly two commitments")
            acceptance = dict(status="expected_rejection",attack=attack,failed_round=failed_round,
                              failure=failure,replicated_validators=ledger["replicated_validators"])
        else:
            acceptance = read_json(directory/"server/acceptance.json")
            if acceptance["status"]!="passed" or acceptance["completed_rounds"]!=cfg["rounds"]:
                raise ValueError("Incomplete FL training")
            for role in ROLES[1:]:
                for number in range(1,cfg["rounds"]+1):
                    local = read_json(directory/role/("round_%03d.json"%number))
                    if local["sequences"]!=cfg["client_sequence_counts"][role[-1]]:
                        raise ValueError("Client did not train on its complete partition")
            if not control:
                ledger = read_json(directory/"server/ledger_state.json")
                if ledger["last_opened_round"]!=cfg["rounds"]:
                    raise ValueError("Chain round count mismatch")
                for chain_round,entry in zip(ledger["rounds"],history[1:],strict=True):
                    audit = entry["aggregation"]
                    if (chain_round["status"]!=2 or chain_round["committed_count"]!=3 or
                        chain_round["output_hash"]!=audit["global_output_sha256"] or
                        not audit["blockchain"]["verified_before_fedavg"]):
                        raise ValueError("Chain/checkpoint history mismatch")
                acceptance.update(blockchain_integrity_verified=True,replicated_validators=4)
        if sha256(ROOT/cfg["phase1_manifest"])!=cfg["phase1_sha256"]:
            raise ValueError("Phase 1 manifest changed")
        if any(sha256(ROOT/name)!=value for name,value in run["source_sha256"].items()):
            raise ValueError("Source changed during this experiment")
        acceptance.update(run=directory.relative_to(ROOT).as_posix(),kind=cfg["experiment_kind"],
                          image_id=image[0]["Id"],mount_checks_passed=True,test_arrays_read=False)
        write_json(directory/"acceptance.json",acceptance)
        print("Phase 3 result:",json.dumps(acceptance),flush=True)
        return directory
    except BaseException as error:
        write_json(directory/"FAILED.json",dict(error=str(error),traceback=traceback.format_exc()))
        raise
    finally:
        command(compose+["logs","--no-color","--tail","180"],"docker_logs",120,False)
        command(compose+["ps","-a","--format","json"],"containers_final",60,False)
        command(compose+["down"],"shutdown",180,False)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=("smoke","full"),default="smoke")
    parser.add_argument("--attack",choices=ATTACKS)
    parser.add_argument("--control",action="store_true")
    parser.add_argument("--prepare-network",action="store_true")
    parser.add_argument("--network-run")
    parser.add_argument("--no-build",action="store_true")
    parser.add_argument("--baseline-run",help="Use a compatible accepted full baseline run")
    parser.add_argument("--suite",action="store_true",help="Full comparison plus all five attack scenarios")
    parser.add_argument("--update-norm-ratio", type=float, default=None,
                        help="Enable experimental peer-median update norm guard (ratio > 1)")
    parser.add_argument("--results",default="reports/phase3_runs.json",help="Resume an already accepted suite")
    args = parser.parse_args()
    if args.control and args.attack:
        parser.error("Attack scenarios require blockchain")
    if args.suite and args.baseline_run:
        parser.error("--baseline-run is supported for individual runs, not the suite")
    if args.update_norm_ratio is not None:
        import math
        if not math.isfinite(args.update_norm_ratio) or args.update_norm_ratio <= 1:
            parser.error("--update-norm-ratio must be finite and greater than 1")
        if args.suite:
            parser.error("--update-norm-ratio is supported for individual runs, not the legacy suite")
    network_dir = None
    if not args.control or args.suite:
        if args.prepare_network:
            network.prepare()
        network_dir = network.resolve_run(args.network_run)
        compilation = ROOT/"reports/phase3_contract_registration.json"
        if (not compilation.is_file() or read_json(compilation)["source_sha256"]!=sha256(ROOT/"contracts/ModelUpdateRegistry.sol") or
                not (ROOT/read_json(compilation)["artifact"]).is_file()):
            subprocess.run([sys.executable,str(ROOT/"scripts/compile_contract.py")],cwd=ROOT,check=True)
    if not args.suite:
        execute(network_dir,args.mode,args.attack,args.control,not args.no_build,
                args.update_norm_ratio,args.baseline_run)
        return
    results_path = ROOT/args.results
    results = read_json(results_path) if results_path.exists() else {}
    tasks = [("control_full","full",None,True),("honest_full","full",None,False),
             ("honest_smoke","smoke",None,False)]+[(a,"smoke",a,False) for a in ATTACKS]
    build = not args.no_build
    for label,mode,attack,control in tasks:
        if label in results:
            accepted = read_json(ROOT/results[label]/"acceptance.json")
            if accepted["status"] in ("passed","expected_rejection"):
                previous = read_json(ROOT/results[label]/"run.json")
                if any(sha256(ROOT/name)!=value for name,value in previous["source_sha256"].items()):
                    raise ValueError("Sources changed since accepted suite; choose a new --results file")
                print("Retained accepted result:",label,results[label],flush=True)
                continue
        result = execute(network_dir,mode,attack,control,build)
        build = False
        results[label] = result.relative_to(ROOT).as_posix()
        write_json(results_path,results)
    subprocess.run([sys.executable,str(ROOT/"scripts/report_phase3.py"),"--results",str(results_path)],cwd=ROOT,check=True)

if __name__=="__main__":
    main()
