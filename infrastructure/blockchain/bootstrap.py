"""Finish a freshly generated QBFT network; never print private keys."""
from pathlib import Path
from eth_account import Account
import argparse
import hashlib
import ipaddress
import json
import os
import shutil

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def write_json(path, value):
    path.write_text(json.dumps(value, indent=2)+"\n", encoding="utf-8")

def prepare(directory):
    cfg = read_json(directory/"settings.json")
    generated = directory/"generated"
    genesis = read_json(generated/"genesis.json")
    folders = sorted((generated/"keys").iterdir())
    if len(folders) != 4 or (directory/"public.json").exists():
        raise ValueError("Expected four freshly generated validator keys")
    secrets = directory/"secrets"
    secrets.mkdir()
    accounts = {}
    for role in ("admin", "server", "client_1", "client_2", "client_3", "denied"):
        account = Account.create()
        path = secrets/(role+".key")
        path.write_text(account.key.hex(), encoding="ascii")
        path.chmod(0o600)
        os.chown(path, 10001, 10001)
        accounts[role] = account.address
    addresses = [address for role,address in accounts.items() if role != "denied"]
    # Fund the denied test sender too, so insufficient funds cannot explain rejection.
    genesis["alloc"] = {address.removeprefix("0x").lower(): {
        "balance": str(10**24)} for address in accounts.values()}
    write_json(directory/"genesis.json", genesis)
    network = ipaddress.ip_network(cfg["subnet"])
    validators = []
    for number, folder in enumerate(folders, 1):
        name = f"validator{number}"
        public_key = (folder/"key.pub").read_text().strip().removeprefix("0x")
        if len(public_key) != 128:
            raise ValueError("Unexpected validator public key format")
        ip = str(network.network_address + 10 + number)
        enode = f"enode://{public_key}@{ip}:30303"
        shutil.copyfile(folder/"key", secrets/(name+".key"))
        (secrets/(name+".key")).chmod(0o600)
        os.chown(secrets/(name+".key"), 1000, 1000)
        validators.append({"name":name, "address":folder.name,
                           "ip":ip, "enode":enode})
    enodes = [v["enode"] for v in validators]
    permissions = ("nodes-allowlist="+json.dumps(enodes)+"\n"+
                   "accounts-allowlist="+json.dumps(addresses)+"\n")
    for validator in validators:
        node = directory/"nodes"/validator["name"]
        node.mkdir(parents=True)
        (node/"permissions_config.toml").write_text(permissions, encoding="utf-8")
        write_json(node/"static-nodes.json", [
            v["enode"] for v in validators if v != validator])
        options = {
            "data-path":"/var/lib/besu",
            "genesis-file":"/genesis.json",
            "node-private-key-file":"/run/secrets/validator_key",
            "profile":"ENTERPRISE",
            "sync-mode":"FULL",
            "rpc-http-enabled":True,
            "rpc-http-host":"0.0.0.0",
            "rpc-http-api":["ETH","NET","WEB3","QBFT","PERM"],
            "host-allowlist":["localhost", "127.0.0.1"]+[v["name"] for v in validators],
            "discovery-enabled":False,
            "p2p-host":validator["ip"],
            "nat-method":"DOCKER",
            "min-gas-price":0,
            "permissions-nodes-config-file-enabled":True,
            "permissions-accounts-config-file-enabled":True
        }
        (node/"node.toml").write_text("\n".join(
            key+"="+json.dumps(value) for key,value in options.items())+"\n",
            encoding="utf-8")
    public = {
        "chain_id":cfg["chain_id"], "validators":validators, "accounts":accounts,
        "settings":cfg,
        "genesis_sha256":hashlib.sha256((directory/"genesis.json").read_bytes()).hexdigest(),
        "scope":"Local step-2 network. No model contract or Flower integration yet."
    }
    write_json(directory/"public.json", public)
    print("Prepared four validators and five authorized application accounts; keys were not printed.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    prepare(Path(parser.parse_args().directory))
