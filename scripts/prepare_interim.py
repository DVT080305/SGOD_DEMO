"""Convert raw CAN data using an explicit verified cleaning plan, or verify a run."""
from pathlib import Path
import argparse
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sgod.preprocessing.interim import convert_dataset, verify_saved_manifest

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--cleaning-plan", type=Path)
    actions.add_argument("--verify-manifest", type=Path)
    args = parser.parse_args()
    if args.cleaning_plan:
        convert_dataset(ROOT, args.cleaning_plan)
    else:
        result = verify_saved_manifest(ROOT, args.verify_manifest)
        print(json.dumps(result, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
