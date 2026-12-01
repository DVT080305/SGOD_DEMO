"""Train CNN baseline; defaults to a few diagnostic batches."""
from pathlib import Path
import argparse
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src"))
from sgod.training.baseline import train_baseline

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="configs/baseline.json")
    parser.add_argument("--mode", choices=("smoke", "full"), default="smoke")
    args = parser.parse_args()
    config = Path(args.config)
    train_baseline(ROOT, config if config.is_absolute() else ROOT/config, args.mode)
