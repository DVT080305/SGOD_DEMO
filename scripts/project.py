"""Portable entry point: setup, data, baseline, train, blockchain and status."""
from pathlib import Path
import argparse
import json
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src"))
from sgod.utils.run_selection import current_manifest, select_baseline

RAW = ("DoS_dataset.csv", "Fuzzy_dataset.csv", "gear_dataset.csv",
       "RPM_dataset.csv", "normal_run_data.txt")

def environment_python():
    return ROOT/".venv"/("Scripts/python.exe" if os.name == "nt" else "bin/python")

def call(arguments):
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    subprocess.run([str(a) for a in arguments], cwd=ROOT, env=env, check=True)

def script(name, *arguments):
    python = environment_python()
    if not python.is_file():
        raise ValueError("Project environment missing. Run: python scripts/project.py setup")
    call([python, ROOT/"scripts"/name, *arguments])


def setup():
    if sys.version_info[:2] != (3, 12):
        raise ValueError("Use Python 3.12 to run setup")

    python = environment_python()

    if not python.is_file():
        call([sys.executable, "-m", "venv", ROOT/".venv"])

    if sys.platform == "darwin":
        requirements = "requirements-macos.txt"
    else:
        requirements = "requirements-federated.txt"

    call([
        python, "-m", "pip", "install",
        "-r", ROOT/requirements
    ])

    if sys.platform != "darwin":
        call([
            python, "-m", "pip", "install",
            "-r", ROOT/"requirements-report.txt",
            "-r", ROOT/"requirements-plots.txt"
        ])

    call([python, "-m", "pip", "check"])


def data_ready():
    try:
        _, manifest = current_manifest(ROOT)
        for name, info in manifest["artifact_files"].items():
            path = (ROOT/name).resolve()
            if (not path.is_relative_to(ROOT) or not path.is_file()
                    or path.stat().st_size != info["size_bytes"]):
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False

def prepare_data(force=False):
    if not force and data_ready():
        print("Using prepared local Phase 1 data; training will verify artifact hashes.", flush=True)
        return
    missing = [name for name in RAW if not (ROOT/"data/raw"/name).is_file()]
    if missing:
        raise ValueError("Place the five original files in data/raw/. Missing: "+", ".join(missing))
    script("rebuild_phase1.py", "--config", ROOT/"configs/phase1.json", "--skip-report")

def fl_config():
    return json.loads((ROOT/"configs/federated.json").read_text(encoding="utf-8-sig"))

def ensure_baseline():
    try:
        return select_baseline(ROOT, fl_config())
    except ValueError:
        print("A compatible full baseline is required; training it before FL.", flush=True)
        script("train_baseline.py", "--mode", "full")
        return select_baseline(ROOT, fl_config())

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("setup", help="Create .venv and install dependencies")
    data = commands.add_parser("data", help="Use prepared data or build it from five raw files")
    data.add_argument("--rebuild", action="store_true")
    baseline = commands.add_parser("baseline", help="Prepare data and train centralized CNN")
    baseline.add_argument("--mode", choices=("smoke", "full"), default="full")
    train = commands.add_parser("train", help="Prepare missing prerequisites and run Docker FL")
    train.add_argument("--mode", choices=("smoke", "full"), default="smoke")
    train.add_argument("--prepare-only", action="store_true", help="Prepare FL without starting Docker/train")
    chain = commands.add_parser("blockchain", help="Manage the independent step-2 blockchain")
    chain.add_argument("operation", choices=("prepare","up","verify","status","down"))
    commands.add_parser("status", help="Show local prerequisites without training")
    args = parser.parse_args()
    if args.action == "setup":
        setup()
    elif args.action == "data":
        prepare_data(args.rebuild)
    elif args.action == "baseline":
        prepare_data()
        script("train_baseline.py", "--mode", args.mode)
    elif args.action == "train":
        # Check Docker before launching potentially expensive preprocessing/baseline.
        if not args.prepare_only:
            call(["docker", "info", "--format", "{{.OSType}}"])
        prepare_data()
        baseline = (select_baseline(ROOT, fl_config()) if args.prepare_only
                    else ensure_baseline())
        print("Selected baseline: "+baseline, flush=True)
        arguments = ["--mode", args.mode]
        if args.prepare_only:
            arguments.append("--prepare-only")
        script("run_federated.py", *arguments)
    elif args.action == "blockchain":
        script("blockchain_network.py", args.operation)
    else:
        print("Environment: "+str(environment_python().is_file()))
        print("Prepared data: "+str(data_ready()))
        try:
            print("Baseline: "+select_baseline(ROOT, fl_config()))
        except (OSError, ValueError, KeyError, TypeError) as error:
            print("Baseline unavailable: "+str(error))

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print("ERROR: "+str(error), file=sys.stderr)
        sys.exit(1)
