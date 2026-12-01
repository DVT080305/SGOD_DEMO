"""Isolated CNN evaluation so Flower heartbeat threads stay responsive."""
from pathlib import Path
import argparse
import torch
from sgod.models.cnn_1d import CANConv1D
from sgod.training.engine import seed_everything, make_loader, run_epoch
from sgod.federated.common import local_context, validate_state, write_json


def evaluate(weights_path, output_path):
    config, data = local_context()
    if config["role"] != "server":
        raise ValueError("Central evaluation is only allowed on the server")
    seed_everything(config["seed"], config["threads"])
    model = CANConv1D()
    state = torch.load(weights_path, map_location="cpu", weights_only=True)
    validate_state(state, model.state_dict())
    model.load_state_dict(state, strict=True)
    metrics = run_epoch(model, make_loader(data, config["batch_size"], False, config["seed"]),
                        "cpu", torch.tensor(config["class_weights"]), config["class_names"])
    write_json(output_path, metrics)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    evaluate(args.weights, args.output)
