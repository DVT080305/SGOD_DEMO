"""Compile the current contract without Docker; requires Node.js/npm (npx)."""
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import json
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]

def main():
    npx = shutil.which("npx.cmd") or shutil.which("npx")
    if not npx:
        raise SystemExit("Node.js/npm with npx is required to compile the contract.")
    settings = json.loads((ROOT/"contracts/compiler.json").read_text(encoding="utf-8"))
    source = ROOT/"contracts/ModelUpdateRegistry.sol"
    source_name = source.relative_to(ROOT).as_posix()
    request = {
        "language":"Solidity",
        "sources":{source_name:{"content":source.read_text(encoding="utf-8")}},
        "settings":{
            "evmVersion":settings["evm_version"],
            "optimizer":{"enabled":True,"runs":settings["optimizer_runs"]},
            "outputSelection":{"*":{"*":["abi","evm.bytecode.object","evm.deployedBytecode.object"]}}
        }
    }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    output = ROOT/"experiments"/("contract_compile_"+stamp)
    output.mkdir(parents=True)
    (output/"compiler-input.json").write_text(json.dumps(request),encoding="utf-8")
    print("Compiling Solidity "+settings["compiler_version"]+
          " for EVM "+settings["evm_version"]+"; no blockchain is started.",flush=True)
    with (output/"compiler-output.json").open("wb") as stdout, (output/"compiler-stderr.log").open("wb") as stderr:
        process = subprocess.run(
            [npx,"--yes","--package","solc@"+settings["compiler_version"],
             "solcjs","--standard-json"],
            input=json.dumps(request).encode("utf-8"),stdout=stdout,stderr=stderr,
            cwd=ROOT,timeout=240)
    raw = (output/"compiler-output.json").read_text(encoding="utf-8")
    if process.returncode or "{" not in raw:
        raise SystemExit("Compiler invocation failed; inspect "+str(output))
    result = json.loads(raw[raw.index("{"):])
    errors = [item for item in result.get("errors",[]) if item["severity"]=="error"]
    if errors:
        raise SystemExit("\n".join(item["formattedMessage"] for item in errors))
    artifact = result["contracts"][source_name]["ModelUpdateRegistry"]
    if not artifact["evm"]["bytecode"]["object"]:
        raise SystemExit("Compiler produced no bytecode.")
    (output/"ModelUpdateRegistry.json").write_text(
        json.dumps(artifact,indent=2)+"\n",encoding="utf-8")
    report = {
        "stage":"phase3_step3a_run_registration",
        "compilation":"passed",
        "compiler":settings,
        "source_sha256":hashlib.sha256(source.read_bytes()).hexdigest(),
        "artifact":(output/"ModelUpdateRegistry.json").relative_to(ROOT).as_posix(),
        "functions":[item["name"] for item in artifact["abi"] if item["type"]=="function"],
        "deployment_tested":False,"transaction_permissions_tested":False
    }
    (ROOT/"reports/phase3_contract_registration.json").write_text(
        json.dumps(report,indent=2)+"\n",encoding="utf-8")
    print("Compilation passed. Artifact: "+str(output/"ModelUpdateRegistry.json"),flush=True)

if __name__ == "__main__":
    main()
