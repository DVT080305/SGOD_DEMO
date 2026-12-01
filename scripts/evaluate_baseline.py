"""Evaluate a saved CNN checkpoint, using Validation by default."""
from pathlib import Path
import argparse
import json
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src"))
from sgod.training.baseline import evaluate_checkpoint

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--split", choices=("validation", "test"), default="validation")
    parser.add_argument("--output", help="Optional JSON path; also writes a confusion-matrix CSV")
    args = parser.parse_args()
    checkpoint = Path(args.checkpoint)
    output = None if args.output is None else Path(args.output)
    if output is not None and not output.is_absolute():
        output = ROOT/output
    result = evaluate_checkpoint(ROOT, checkpoint if checkpoint.is_absolute() else ROOT/checkpoint,
                                 args.split, output)
    print(json.dumps(result, indent=2))
