"""Manage the isolated phase-3 step-2 QBFT network; host uses Python stdlib only."""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import hashlib
import ipaddress
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
INFRA = ROOT/"infrastructure/blockchain"
POINTER = ROOT/"reports/blockchain_current.json"

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix+".tmp")
    temporary.write_text(json.dumps(value,indent=2)+"\n",encoding="utf-8")
    temporary.replace(path)

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def command(args, log=None, capture=False, timeout=600):
    if log:
        with log.open("w",encoding="utf-8") as stream:
            result = subprocess.run(args,cwd=ROOT,stdout=stream,
                                    stderr=subprocess.STDOUT,timeout=timeout)
        if result.returncode:
            raise RuntimeError(f"Command failed ({result.returncode}); see {log}")
        return ""
    result = subprocess.run(args,cwd=ROOT,check=True,text=True,
                            stdout=subprocess.PIPE if capture else None,timeout=timeout)
    return result.stdout if capture else ""

def compose(directory):
    metadata = read_json(directory/"run.json")
    return ["docker","compose","--project-name",metadata["project_name"],
            "--env-file",str(directory/"compose.env"),"-f",str(INFRA/"compose.yaml")]

def frozen_sources():
    paths = list((ROOT/"src").rglob("*.py"))
    paths += list((ROOT/"configs").glob("*.json"))
    paths += list(ROOT.glob("requirements*.txt"))
    paths += [ROOT/"compose.yaml",ROOT/"pyproject.toml",ROOT/"infrastructure/docker/Dockerfile"]
    return {path.relative_to(ROOT).as_posix():digest(path) for path in paths
            if path.name != "blockchain_network.json"}

def prepare():
    cfg = read_json(ROOT/"configs/blockchain_network.json")
    if cfg["validator_count"] != 4 or cfg["subnet"] != "172.30.62.0/24":
        raise ValueError("This Compose expects four validators on 172.30.62.0/24")
    if "@sha256:" not in cfg["besu_image"]:
        raise ValueError("Besu image must be pinned by digest")
    info = json.loads(command(["docker","info","--format","{{json .}}"],capture=True))
    if info["OSType"] != "linux" or info["MemTotal"] < 5*1024**3:
        raise ValueError("Linux Docker with at least 5 GiB RAM is required")
    network_ids = command(["docker","network","ls","-q"],capture=True).split()
    if network_ids:
        networks = json.loads(command(["docker","network","inspect",*network_ids],capture=True))
        desired = ipaddress.ip_network(cfg["subnet"])
        for network in networks:
            for allocation in network.get("IPAM",{}).get("Config") or []:
                if allocation.get("Subnet") and desired.overlaps(
                        ipaddress.ip_network(allocation["Subnet"])):
                    raise ValueError("Blockchain subnet overlaps existing Docker network: "+
                                     network["Name"]+". Use the existing prepared network.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    directory = ROOT/"experiments"/("blockchain_network_"+stamp)
    directory.mkdir(parents=True)
    (directory/"evidence").mkdir()
    write_json(directory/"settings.json",cfg)
    metadata = {"stage":"phase3_step2_network","status":"preparing",
                "project_name":"sgod-chain-"+stamp.lower(),
                "config":cfg,"docker":{"cpus":info["NCPU"],"memory_bytes":info["MemTotal"]},
                "phase2_reference_sha256":frozen_sources()}
    write_json(directory/"run.json",metadata)
    print("Building isolated blockchain tools; see tool_build.log",flush=True)
    command(["docker","build","-t",cfg["tools_image"],str(INFRA)],
            directory/"tool_build.log",timeout=900)
    command(["docker","pull",cfg["besu_image"]],directory/"besu_pull.log",timeout=600)
    genesis = {
        "config":{"chainId":cfg["chain_id"],"berlinBlock":0,"londonBlock":0,
                  "shanghaiTime":0,"zeroBaseFee":True,
                  "qbft":{"blockperiodseconds":cfg["block_period_seconds"],
                          "epochlength":30000,
                          "requesttimeoutseconds":cfg["request_timeout_seconds"]}},
        "nonce":"0x0","timestamp":"0x0","gasLimit":"0x1c9c380","difficulty":"0x1",
        "mixHash":"0x63746963616c2062797a616e74696e65206661756c7420746f6c6572616e6365",
        "coinbase":"0x0000000000000000000000000000000000000000","alloc":{}}
    write_json(directory/"operator.json",{"genesis":genesis,
                                          "blockchain":{"nodes":{"generate":True,"count":4}}})
    mount = "type=bind,source="+str(directory)+",target=/network"
    print("Generating validator keys and genesis",flush=True)
    command(["docker","run","--rm","--network","none","--hostname","sgod-bootstrap",
             "--add-host","sgod-bootstrap:127.0.0.1","--user","1000:1000",
             "--mount",mount,cfg["besu_image"],"operator","generate-blockchain-config",
             "--config-file=/network/operator.json","--to=/network/generated",
             "--private-key-file-name=key"],directory/"operator.log",timeout=120)
    command(["docker","run","--rm","--network","none","--user","0:0",
             "--cap-drop","ALL","--cap-add","CHOWN","--mount",mount,
             cfg["tools_image"],"/tools/bootstrap.py","/network"],
            directory/"bootstrap.log",timeout=60)
    env = {"SGOD_CHAIN_RUN_DIR":directory.as_posix(),
           "SGOD_BESU_IMAGE":cfg["besu_image"],"SGOD_CHAIN_TOOLS_IMAGE":cfg["tools_image"]}
    (directory/"compose.env").write_text("\n".join(
        key+"="+value for key,value in env.items())+"\n",encoding="utf-8")
    metadata["status"] = "prepared"
    metadata["infrastructure_sha256"] = {
        path.relative_to(ROOT).as_posix():digest(path)
        for path in [*INFRA.glob("*"),ROOT/"scripts/blockchain_network.py",
                     ROOT/"configs/blockchain_network.json"] if path.is_file()}
    metadata["public_sha256"] = digest(directory/"public.json")
    metadata["genesis_sha256"] = digest(directory/"genesis.json")
    write_json(directory/"run.json",metadata)
    command(compose(directory)+["config","--quiet"],directory/"compose_validate.log")
    write_json(POINTER,{"status":"prepared","run":directory.relative_to(ROOT).as_posix()})
    print("Prepared: "+str(directory),flush=True)
    return directory

def resolve_run(value):
    if value:
        directory = Path(value)
        directory = directory if directory.is_absolute() else ROOT/directory
    else:
        directory = ROOT/read_json(POINTER)["run"]
    directory = directory.resolve()
    if not directory.is_relative_to((ROOT/"experiments").resolve()):
        raise ValueError("Run must be inside this project's experiments directory")
    metadata = read_json(directory/"run.json")
    if metadata["stage"] != "phase3_step2_network":
        raise ValueError("Not a blockchain network run")
    for name,expected in metadata["infrastructure_sha256"].items():
        if digest(ROOT/name) != expected:
            raise ValueError("Infrastructure changed since prepare: "+name)
    for name in ("public","genesis"):
        if digest(directory/(name+".json")) != metadata[name+"_sha256"]:
            raise ValueError("Prepared "+name+" changed")
    return directory

def up(directory):
    command(compose(directory)+["run","--rm","--no-deps","init_data"],
            directory/"init_data.log",timeout=60)
    command(compose(directory)+["up","-d","validator1","validator2","validator3","validator4"],
            directory/"startup.log",timeout=120)
    print("Started four validators. Run verify to check consensus and transactions.",flush=True)

def verify(directory):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    filename = "network_smoke_"+stamp+".json"
    command(compose(directory)+["run","--rm","--no-deps","tools","/tools/probe.py",
                               "--output","/results/"+filename],
            directory/"evidence"/("probe_"+stamp+".log"),timeout=300)
    result = read_json(directory/"evidence"/filename)
    require_unchanged = read_json(directory/"run.json")["phase2_reference_sha256"]
    changed = [name for name,expected in require_unchanged.items() if digest(ROOT/name) != expected]
    if changed:
        raise ValueError("Phase-2 source changed: "+", ".join(changed))
    result["phase2_files_unchanged"] = True
    write_json(directory/"acceptance.json",result)
    write_json(ROOT/"reports/phase3_blockchain_network.json",result)
    write_json(POINTER,{"status":"passed","run":directory.relative_to(ROOT).as_posix(),
                       "acceptance":(directory/"acceptance.json").relative_to(ROOT).as_posix()})
    command(compose(directory)+["ps","--format","json"],directory/"containers.log")
    command(compose(directory)+["logs","--no-color","--tail","120"],
            directory/"validator_logs.log")
    print(json.dumps({key:result[key] for key in
                      ("status","chain_id","transaction_hash","confirmation_seconds",
                       "phase2_files_unchanged")},indent=2))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("prepare","up","verify","status","down"))
    parser.add_argument("--run",help="Prepared run directory; defaults to blockchain_current.json")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare()
        return
    directory = resolve_run(args.run)
    if args.action == "up":
        up(directory)
    elif args.action == "verify":
        verify(directory)
    elif args.action == "status":
        command(compose(directory)+["ps","-a"])
    else:
        command(compose(directory)+["logs","--no-color","--tail","120"],
                directory/"validator_logs.log")
        # Keep named volumes and local keys so this exact chain can restart.
        command(compose(directory)+["down"],directory/"shutdown.log",timeout=120)
        print("Stopped this blockchain project; chain data and keys are retained.")

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print("ERROR: "+str(error),file=sys.stderr)
        sys.exit(1)
