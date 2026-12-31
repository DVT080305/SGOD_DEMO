"""Read the existing experiment evidence without modifying it."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXPERIMENTS = ROOT / "experiments"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def list_compatible_baselines() -> list[str]:
    source_path = str(ROOT / "src")
    if source_path not in sys.path:
        sys.path.insert(0, source_path)
    from sgod.utils.run_selection import compatible_baselines

    config = read_json(ROOT / "configs" / "federated.json")
    if not isinstance(config, dict):
        raise ValueError("Federated configuration is unavailable")
    return compatible_baselines(ROOT, config)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def tail(path: Path, lines: int = 35) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 80000))
            text = stream.read().decode("utf-8", errors="replace")
        return ANSI.sub("", "\n".join(text.splitlines()[-lines:]))
    except OSError:
        return ""


def list_runs() -> list[Path]:
    if not EXPERIMENTS.exists():
        return []
    return sorted((p for p in EXPERIMENTS.glob("federated_*")
                   if p.is_dir() and (p / "run.json").is_file()),
                  key=lambda p: p.name, reverse=True)


def run_path(name: str) -> Path | None:
    if not isinstance(name, str) or not re.fullmatch(r"federated_[A-Za-z0-9_-]+", name):
        return None
    candidate = (EXPERIMENTS / name).resolve()
    return candidate if candidate.parent == EXPERIMENTS.resolve() and candidate.is_dir() else None


def snapshot(directory: Path) -> dict:
    server = directory / "server"
    meta = read_json(directory / "run.json", {}) or {}
    history = read_json(server / "history.json", []) or []
    if not isinstance(history, list):
        history = []
    acceptance = read_json(directory / "acceptance.json", {}) or {}
    server_acceptance = read_json(server / "acceptance.json", {}) or {}
    failure = read_json(server / "integrity_failure.json", {}) or {}
    guard_files = sorted(server.glob("update_guard_round_*.json"))
    guard = read_json(guard_files[-1], {}) if guard_files else {}
    runtime_error = read_json(directory / "FAILED.json", {}) or read_json(server / "FAILED.json", {}) or {}
    return {"name": directory.name, "meta": meta, "history": history,
            "acceptance": acceptance, "server_acceptance": server_acceptance,
            "failure": failure, "guard": guard or {}, "error": runtime_error,
            "ledger": read_json(server / "ledger_state.json", {}) or {},
            "training_log": tail(directory / "training.log"),
            "client_rounds": {str(i): len(list((directory / f"client_{i}").glob("round_*.json")))
                              for i in (1, 2, 3)}}


def result_label(data: dict) -> tuple[str, str]:
    status = data.get("acceptance", {}).get("status")
    if status == "passed":
        return "Hoàn tất", "success"
    if status == "expected_rejection":
        return "Đã chặn theo kịch bản", "warning"
    if data.get("error"):
        return "Có lỗi hoặc chưa hoàn tất", "danger"
    if data.get("server_acceptance", {}).get("status") == "passed":
        return "Đang đối chiếu kết quả", "info"
    return "Chưa có kết quả cuối", "muted"
