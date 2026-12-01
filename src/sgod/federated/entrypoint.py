"""Verify the node's data before starting its Flower infrastructure process."""
from pathlib import Path
import os
from sgod.federated.common import local_context, write_json


def main():
    config, data = local_context()
    write_json("/tmp/sgod_ready.json", dict(run_id=config["run_id"], role=config["role"],
                                           verified_sequences=len(data)))
    if config["role"] == "server":
        flower_home = Path(os.environ["FLWR_HOME"])
        flower_home.mkdir(parents=True, exist_ok=True)
        (flower_home/"config.toml").write_text(
            '[superlink]\ndefault = "sgod-local"\n[superlink.sgod-local]\n'
            'address = "127.0.0.1:8000"\ninsecure = true\n', encoding="utf-8")
        args = ["flower-superlink", "--insecure", "--host", "0.0.0.0",
                "--disable-runtime-dependency-installation"]
    else:
        args = ["flower-supernode", "--insecure", "--superlink", "server:8000", "--max-wait-time", "180"]
    print(f"Verified {config['role']}: {len(data)} local sequences; starting Flower", flush=True)
    os.execvp(args[0], args)


if __name__ == "__main__":
    main()
