"""Build/start four Docker nodes and explicitly run a one-round or full FL experiment."""
from pathlib import Path
import argparse
import sys
import subprocess
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src"))
from sgod.federated.launch import prepare, run_docker

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="configs/federated.json")
    parser.add_argument("--mode", choices=("smoke","full"), default="smoke")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--run", help="Execute a previously prepared, not-yet-started run")
    parser.add_argument("--keep-running", action="store_true", help="Leave this run's containers up after training")
    args = parser.parse_args()
    if args.run:
        directory = Path(args.run)
        directory = directory if directory.is_absolute() else ROOT/directory
    else:
        config = Path(args.config)
        directory = prepare(ROOT, config if config.is_absolute() else ROOT/config, args.mode)
    if not args.prepare_only:
        run_docker(ROOT, directory, args.keep_running)
        import json
        acceptance = json.loads((directory/"acceptance.json").read_text(encoding="utf-8"))
        if acceptance["mode"] == "full":
            print("Generating Validation charts for this run...", flush=True)
            try:
                subprocess.run([sys.executable, str(ROOT/"scripts/report_fl_charts.py"),
                                "--run", str(directory)], cwd=ROOT, check=True)
            except (OSError, subprocess.SubprocessError) as error:
                raise SystemExit(f"Training passed but chart generation failed: {error}. "
                                 f"Retry: python scripts/report_fl_charts.py --run {directory}")

