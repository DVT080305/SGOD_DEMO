"""Deploy and test run registration, round opening and client commitments on local Besu."""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
import subprocess
import sys
import blockchain_network as network

ROOT = Path(__file__).resolve().parents[1]

def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network-run",help="Defaults to reports/blockchain_current.json")
    parser.add_argument("--rounds",action="store_true",help="Also test ordered round opening")
    parser.add_argument("--updates",action="store_true",help="Also test client hash commitments")
    parser.add_argument("--finalize",action="store_true",help="Also test finalization and transition to round two")
    parser.add_argument("--cancel",action="store_true",help="Also test aborting open rounds")
    args=parser.parse_args()
    directory=network.resolve_run(args.network_run)
    source=ROOT/"contracts/ModelUpdateRegistry.sol"
    source_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    report_path=ROOT/"reports/phase3_contract_registration.json"
    compilation=read(report_path) if report_path.exists() else {}
    artifact=(ROOT/compilation.get("artifact","missing")).resolve()
    if compilation.get("source_sha256")!=source_hash or not artifact.is_file():
        subprocess.run([sys.executable,str(ROOT/"scripts/compile_contract.py")],cwd=ROOT,check=True)
        compilation=read(report_path)
        artifact=(ROOT/compilation["artifact"]).resolve()
    if not artifact.is_relative_to((ROOT/"experiments").resolve()):
        raise ValueError("Compiled artifact must be inside experiments")
    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    filename="registration_"+stamp+".json"
    env=dict(os.environ,SGOD_CONTRACT_SCRIPT=(ROOT/"infrastructure/blockchain/registration_probe.py").as_posix(),
             SGOD_CONTRACT_ARTIFACT=artifact.as_posix())
    command=network.compose(directory)+["-f",str(ROOT/"infrastructure/blockchain/registration.compose.yaml"),
        "run","--rm","--no-deps","registration","/tools/registration_probe.py",
        "--artifact","/contract/artifact.json","--output","/results/"+filename]
    if args.rounds or args.updates or args.finalize or args.cancel:
        command.append("--rounds")
    if args.updates or args.finalize or args.cancel:
        command.append("--updates")
    if args.finalize or args.cancel:
        command.append("--finalize")
    if args.cancel:
        command.append("--cancel")
    log=directory/"evidence"/("registration_"+stamp+".log")
    print("Deploying a fresh test contract and testing registration; see "+str(log),flush=True)
    with log.open("wb") as stream:
        result=subprocess.run(command,cwd=ROOT,env=env,stdout=stream,stderr=subprocess.STDOUT,timeout=600 if args.cancel else 360)
    if result.returncode:
        raise RuntimeError("Registration test failed; inspect "+str(log))
    report=read(directory/"evidence"/filename)
    report.update(network_run=directory.relative_to(ROOT).as_posix(),
                  contract_source_sha256=source_hash,
                  artifact_sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
                  compiler=compilation["compiler"])
    network.write_json(directory/"evidence"/filename,report)
    report_name="phase3_contract_round_opening_tests.json" if args.rounds else "phase3_contract_registration_tests.json"
    if args.updates:
        report_name="phase3_contract_update_commitment_tests.json"
    if args.finalize:
        report_name="phase3_contract_finalization_tests.json"
    if args.cancel:
        report_name="phase3_contract_cancellation_tests.json"
    network.write_json(ROOT/"reports"/report_name,report)
    print(json.dumps({k:report[k] for k in ("status","checks_passed","contract_address",
                                           "replicated_on_validators")},indent=2))

if __name__=="__main__":
    try:
        main()
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print("ERROR: "+str(error),file=sys.stderr)
        sys.exit(1)
