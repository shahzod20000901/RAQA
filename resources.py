"""Realtime resurs monitoringi: CPU, RAM, GPU va jarayon yuklamasi."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections import deque
from typing import Any

import psutil

SAMPLE_INTERVAL = 1.0
HISTORY_SIZE = 60


def _run_nvidia_smi() -> dict[str, Any]:
    fields = [
        "utilization.gpu",
        "memory.used",
        "memory.total",
        "temperature.gpu",
        "power.draw",
        "name",
    ]
    try:
        proc = subprocess.run(
            ["nvidia-smi", f"--query-gpu={','.join(fields)}", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
    except Exception:
        return {"available": False}
    if proc.returncode != 0:
        return {"available": False}
    line = (proc.stdout or "").strip().splitlines()
    if not line:
        return {"available": False}
    parts = [p.strip() for p in line[0].split(",")]
    if len(parts) < 5:
        return {"available": False}

    def number(value: str):
        try:
            return float(value)
        except Exception:
            return None

    return {
        "available": True,
        "utilization": number(parts[0]),
        "memory_used_mb": number(parts[1]),
        "memory_total_mb": number(parts[2]),
        "temperature": number(parts[3]),
        "power_w": number(parts[4]),
        "name": parts[5] if len(parts) > 5 else "GPU",
    }


class ResourcesMonitor:
    def __init__(self, interval: float = SAMPLE_INTERVAL):
        self.interval = interval
        self.lock = threading.RLock()
        self.process = psutil.Process(os.getpid())
        self.latest: dict[str, Any] = {}
        self.history = {
            "cpu": deque(maxlen=HISTORY_SIZE),
            "gpu": deque(maxlen=HISTORY_SIZE),
            "ram": deque(maxlen=HISTORY_SIZE),
        }
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="resources-monitor"
        )
        self._started = False

    def start(self):
        if not self._started:
            self._started = True
            self.process.cpu_percent(None)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._sample()
            except Exception as exc:
                print(f"[resources] sample xatosi: {exc}")
            self._stop.wait(self.interval)

    def _sample(self):
        cpu = psutil.cpu_percent(interval=None)
        per_cpu = psutil.cpu_percent(interval=None, percpu=True)
        memory = psutil.virtual_memory()
        swap = psutil.swap_memory()
        gpu = _run_nvidia_smi()
        proc_cpu = self.process.cpu_percent(None)
        proc_mem = self.process.memory_info().rss
        try:
            disk = shutil.disk_usage(os.path.abspath(os.path.join(os.path.dirname(__file__))))
            disk_percent = round(disk.used / disk.total * 100, 1) if disk.total else 0.0
        except Exception:
            disk_percent = 0.0

        sample = {
            "timestamp": time.time(),
            "cpu": {
                "percent": round(cpu, 1),
                "cores": per_cpu,
                "count": psutil.cpu_count(logical=True) or 1,
                "load_1": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
            },
            "ram": {
                "percent": round(memory.percent, 1),
                "used_mb": round(memory.used / 1024 / 1024, 0),
                "total_mb": round(memory.total / 1024 / 1024, 0),
            },
            "swap": {
                "percent": round(swap.percent, 1),
                "used_mb": round(swap.used / 1024 / 1024, 0),
                "total_mb": round(swap.total / 1024 / 1024, 0),
            },
            "gpu": gpu,
            "process": {
                "pid": self.process.pid,
                "cpu_percent": round(proc_cpu, 1),
                "ram_mb": round(proc_mem / 1024 / 1024, 0),
                "threads": self.process.num_threads(),
            },
            "disk": {"percent": disk_percent},
        }
        with self.lock:
            self.latest = sample
            self.history["cpu"].append(sample["cpu"]["percent"])
            self.history["ram"].append(sample["ram"]["percent"])
            if gpu.get("available"):
                self.history["gpu"].append(gpu.get("utilization") or 0.0)

    def snapshot(self, camera_stats: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.lock:
            data = dict(self.latest) if self.latest else {}
            history = {key: list(values) for key, values in self.history.items()}
        if not data:
            data = {
                "timestamp": time.time(),
                "cpu": {"percent": 0, "cores": [], "count": psutil.cpu_count() or 1},
                "ram": {"percent": 0, "used_mb": 0, "total_mb": 0},
                "swap": {"percent": 0, "used_mb": 0, "total_mb": 0},
                "gpu": {"available": False},
                "process": {"pid": os.getpid(), "cpu_percent": 0, "ram_mb": 0, "threads": 0},
                "disk": {"percent": 0},
            }
        data["history"] = history
        data["cameras"] = camera_stats or {}
        data["server_time"] = time.time()
        return data


RESOURCES = ResourcesMonitor()
