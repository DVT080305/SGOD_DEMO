"""Build or independently verify the complete phase-one dataset."""
from pathlib import Path
import argparse
import json
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from sgod.preprocessing.phase1 import build_phase1, verify_phase1
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--config", type=Path)
    group.add_argument("--verify-manifest", type=Path)
    args = parser.parse_args()
    if args.config:
        build_phase1(ROOT, args.config)
    else:
        print(json.dumps(verify_phase1(ROOT, args.verify_manifest), indent=2))
if __name__ == "__main__":
    main()
