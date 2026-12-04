from __future__ import annotations

import subprocess
import time
from collections import deque
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None

_nvml_module = None
_nvml_unavailable = False
_temperature_cache: dict[str, float | None] = {"cpu": None, "ram": None}
_temperature_cache_at = 0.0


def _system_temperatures() -> dict[str, float | None]:
    """Read temperatures only where the OS exposes them; Windows commonly needs a sensor driver."""
    global _temperature_cache_at
    now = time.monotonic()
    if now - _temperature_cache_at < 5:
        return _temperature_cache
    result: dict[str, list[float]] = {"cpu": [], "ram": []}
    sensor_reader = getattr(psutil, "sensors_temperatures", None) if psutil else None
    if sensor_reader:
        try:
            for sensor, entries in sensor_reader(fahrenheit=False).items():
                for entry in entries:
                    value = getattr(entry, "current", None)
                    if value is None or not 0 < float(value) < 125:
                        continue
                    label = f"{sensor} {getattr(entry, 'label', '')}".lower()
                    if any(tag in label for tag in ("coretemp", "k10temp", "zenpower", "cpu", "core", "package", "tctl", "tdie")):
                        result["cpu"].append(float(value))
                    if any(tag in label for tag in ("dimm", "memory", "ram")):
                        result["ram"].append(float(value))
        except Exception:
            pass
    _temperature_cache.update({key: round(max(values), 1) if values else None for key, values in result.items()})
    _temperature_cache_at = now
    return _temperature_cache


def _windows_memory() -> tuple[int, int, float] | None:
    try:
        import ctypes
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            total_mb = round(stat.ullTotalPhys / 1024**2)
            avail_mb = round(stat.ullAvailPhys / 1024**2)
            used_mb = total_mb - avail_mb
            return used_mb, total_mb, float(stat.dwMemoryLoad)
    except Exception:
        pass
    return None


class TokenMeter:
    def __init__(self) -> None:
        self.history: deque[tuple[float, str]] = deque(maxlen=200)
        self.counts: deque[tuple[float, int]] = deque(maxlen=4096)
        self._last_speed: float = 0.0
        self._last_speed_time: float = 0.0

    def add(self, text: str) -> None:
        words = [w for w in text.split() if w]
        now = time.monotonic()
        if words:
            for w in words[-40:]:
                self.history.append((now, w))
        elif text:
            self.history.append((now, text))

    def add_count(self, count: int) -> None:
        self.counts.append((time.monotonic(), max(0, count)))

    def record_generation(self, tokens: int, duration_sec: float) -> None:
        now = time.monotonic()
        speed = round(tokens / max(duration_sec, 0.1), 1)
        self._last_speed = speed
        self._last_speed_time = now
        self.counts.append((now, tokens))

    def tokens_per_second(self) -> float:
        now = time.monotonic()
        cutoff = now - 12
        recent = [(t, count) for t, count in self.counts if t >= cutoff]
        if len(recent) >= 2:
            elapsed = max(recent[-1][0] - recent[0][0], 0.001)
            calc = round(sum(count for _, count in recent) / elapsed, 1)
            if calc > 0:
                self._last_speed = calc
                self._last_speed_time = now
                return calc
        if now - self._last_speed_time < 10:
            return self._last_speed
        return 0.0

    def last_speed(self) -> float:
        return self._last_speed

    def recent_text(self) -> list[str]:
        return [text for _, text in self.history]


def _nvidia_smi_snapshot() -> dict[str, Any] | None:
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=1.5
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().split(",")]
            if len(parts) >= 5:
                return {
                    "name": parts[0],
                    "vram_used_mb": int(parts[1]),
                    "vram_total_mb": int(parts[2]),
                    "gpu_usage_percent": int(parts[3]),
                    "temperature_c": float(parts[4]),
                }
    except Exception:
        pass
    return None


def gpu_snapshot() -> dict[str, Any] | None:
    global _nvml_module, _nvml_unavailable
    if not _nvml_unavailable:
        try:
            if _nvml_module is None:
                import pynvml
                pynvml.nvmlInit()
                _nvml_module = pynvml
            handle = _nvml_module.nvmlDeviceGetHandleByIndex(0)
            mem = _nvml_module.nvmlDeviceGetMemoryInfo(handle)
            util = _nvml_module.nvmlDeviceGetUtilizationRates(handle)
            name = _nvml_module.nvmlDeviceGetName(handle)
            try:
                temperature = float(_nvml_module.nvmlDeviceGetTemperature(handle, _nvml_module.NVML_TEMPERATURE_GPU))
            except Exception:
                temperature = None
            if isinstance(name, bytes):
                name = name.decode("utf-8", "replace")
            return {
                "name": name,
                "vram_used_mb": round(mem.used / 1024**2),
                "vram_total_mb": round(mem.total / 1024**2),
                "gpu_usage_percent": int(util.gpu),
                "temperature_c": temperature,
            }
        except Exception:
            _nvml_unavailable = True

    # Fallback to nvidia-smi if NVML module is not available or throws
    return _nvidia_smi_snapshot()


def system_snapshot(token_meter: TokenMeter, generation_state: str, model_id: str | None) -> dict[str, Any]:
    try:
        vm = psutil.virtual_memory() if psutil else None
        cpu_percent = psutil.cpu_percent(interval=None) if psutil else None
    except Exception:
        vm, cpu_percent = None, None

    if vm:
        ram_used = round(vm.used / 1024**2)
        ram_total = round(vm.total / 1024**2)
        ram_percent = vm.percent
    else:
        win_mem = _windows_memory()
        if win_mem:
            ram_used, ram_total, ram_percent = win_mem
        else:
            ram_used, ram_total, ram_percent = None, None, None

    temperatures = _system_temperatures()
    return {
        "type": "telemetry",
        "time": time.time(),
        "cpu_percent": cpu_percent,
        "cpu_temperature_c": temperatures["cpu"],
        "ram_used_mb": ram_used,
        "ram_total_mb": ram_total,
        "ram_percent": ram_percent,
        "ram_temperature_c": temperatures["ram"],
        "gpu": gpu_snapshot(),
        "tokens_per_second": token_meter.tokens_per_second(),
        "last_tokens_per_second": token_meter.last_speed(),
        "token_history": token_meter.recent_text(),
        "generation_state": generation_state,
        "model_id": model_id,
    }
