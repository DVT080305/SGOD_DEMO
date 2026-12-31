"""Start one fixed local experiment at a time and inspect its Docker services."""
from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from dashboard.services.results import (EXPERIMENTS, ROOT, list_compatible_baselines,
                                        run_path, tail)


class RunManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.output_path = None
        self.mode = None
        self.run_mode = None
        self.launch_error = None

    def start(self, mode: str, ratio: float, run_mode: str, baseline_run: str):
        if mode not in ("honest", "poison_before_commit"):
            raise ValueError("Kịch bản không hợp lệ")
        if not math.isfinite(ratio) or not 1 < ratio <= 1000:
            raise ValueError("Ngưỡng phải lớn hơn 1 và không quá 1000")
        if run_mode not in ("smoke", "full"):
            raise ValueError("Chế độ chạy không hợp lệ")
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                raise RuntimeError("Một phiên đã được bắt đầu từ giao diện")
            if not (ROOT / "data/manifests/phase1_current.json").is_file():
                raise RuntimeError("Chưa có dữ liệu đã chuẩn bị. Hãy chạy python scripts/project.py data trước.")
            if not (ROOT / "reports/blockchain_current.json").is_file():
                raise RuntimeError("Chưa có mạng blockchain đã chuẩn bị. Hãy chạy python scripts/project.py blockchain prepare trước.")
            if baseline_run not in list_compatible_baselines():
                raise ValueError("Baseline đã chọn không tương thích hoặc chưa nghiệm thu.")
            try:
                check = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"],
                                       capture_output=True, timeout=12)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise RuntimeError("Không thể kết nối Docker. Hãy mở Docker Desktop và chờ Engine sẵn sàng.") from error
            if check.returncode:
                raise RuntimeError("Docker Engine chưa sẵn sàng. Hãy mở Docker Desktop và thử lại.")
            log_dir = EXPERIMENTS / "dashboard_logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            self.output_path = log_dir / f"dashboard_{uuid.uuid4().hex}.log"
            actual_run_mode = "smoke" if mode == "poison_before_commit" else run_mode
            args = [sys.executable, "-u", str(ROOT / "scripts" / "run_phase3.py"),
                    "--mode", actual_run_mode, "--update-norm-ratio", str(ratio),
                    "--baseline-run", baseline_run]
            if mode == "poison_before_commit":
                args += ["--attack", "poison_before_commit"]
            # No shell, no arbitrary command, no global process termination.
            env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1")
            self.mode = mode
            self.run_mode = actual_run_mode
            self.launch_error = None
            try:
                with self.output_path.open("wb") as output:
                    self.process = subprocess.Popen(args, cwd=ROOT, env=env,
                        stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                self.process = None
                self.launch_error = str(exc)
                raise

    def info(self) -> dict:
        with self.lock:
            process, output_path, mode, launch_error = self.process, self.output_path, self.mode, self.launch_error
        if process is None:
            return {"state": "idle", "error": launch_error, "run": None, "log": ""}
        log = tail(output_path, 120) if output_path else ""
        # The launcher prints the directory it created; never guess from the latest run.
        match = re.search(r"(?m)^Prepared:\s*(.+?)\s*$", log)
        directory = run_path(Path(match.group(1).strip()).name) if match else None
        code = process.poll()
        return {"state": "running" if code is None else ("finished" if code == 0 else "failed"),
                "returncode": code, "mode": mode, "run_mode": self.run_mode,
                "run": directory.name if directory else None,
                "log": log, "error": launch_error}


def docker_services(project: str | None) -> dict:
    if not project:
        return {"available": None, "services": {}, "message": "Chưa có phiên để đối chiếu."}
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        return {"available": False, "services": {}, "message": "Tên dự án Docker không hợp lệ."}
    args = ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={project}",
            "--format", '{{.Label "com.docker.compose.service"}}|{{.State}}|{{.Status}}']
    try:
        result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False, "services": {}, "message": "Không truy cập được Docker."}
    if result.returncode:
        return {"available": False, "services": {}, "message": "Không truy cập được Docker Engine."}
    services = {}
    for line in result.stdout.splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3 and parts[0] in {"server", "client_1", "client_2", "client_3", "validator1", "validator2", "validator3", "validator4"}:
            services[parts[0]] = {"state": parts[1], "status": parts[2]}
    return {"available": True, "services": services, "message": ""}
