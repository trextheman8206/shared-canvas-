"""What the dashboard shows: CPU, RAM, every GPU, temperatures, and tokens written.

Windows offers GPU load and a temperature sensor as performance counters, readable without admin rights and
without starting another program. Everything's read only when a screen asks, so a closed dashboard costs nothing.
"""
from __future__ import annotations

import json
import re
import os
import platform
import subprocess
from functools import lru_cache
import sys
import threading
import time
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

MIN_READ_SECONDS = 1.5  # however many screens are asking


FRIENDLY = {"llama-server": "Shared Canvas: your AI model", "voice_helper": "Shared Canvas: voice keys", "msedgewebview2": "Web page windows", "claude": "Claude", "msedge": "Microsoft Edge", "chrome": "Google Chrome", "discord": "Discord",
            "pen": "Pen", "explorer": "Windows: File Explorer and taskbar", "dwm": "Windows: drawing the screen", "memcompression": "Windows: compressed memory", "memory compression": "Windows: compressed memory", "searchhost": "Windows: Search", "system": "Windows: core system", "svchost": "Windows: background services"}
# Reading a program's full command line is the slow part on Windows, so it's only done for the kinds that could be this app, once each.
MIGHT_BE_US = {"python", "pythonw", "msedgewebview2", "shared canvas", "node", "llama-server"}
TOP_FRESH_SECONDS = 2.0
_last_cpu: dict[int, float] = {}
_last_read = 0.0
_labels: dict[tuple[int, str], str] = {}
_top_cache: tuple[float, int, dict] | None = None
_top_lock = threading.Lock()


def _who(info: dict) -> str:
    name = (info.get("name") or "?").removesuffix(".exe")
    line = " ".join(info.get("cmdline") or [])
    if "Shared Canvas" in line or "SharedCanvas" in line or "my ai app computer use" in line:
        for marker, label in (("app.main", "Shared Canvas: main server"), ("backend.main", "Shared Canvas: phone server"), ("voice_helper", "Shared Canvas: voice keys"), ("app_window", "Shared Canvas: window"), ("msedgewebview2", "Shared Canvas: window")):
            if marker in line or marker in name.lower():
                return label
        return "Shared Canvas"
    return FRIENDLY.get(name.lower(), name)


def _label(pid: int, name: str) -> str:
    info = {"name": name}
    if name.removesuffix(".exe").lower() not in MIGHT_BE_US:
        return _who(info)
    key = (pid, name)
    if key not in _labels:
        try:
            _labels[key] = _who({"name": name, "cmdline": psutil.Process(pid).cmdline()})
        except psutil.Error:
            return _who(info)
    return _labels[key]


def _windows_snapshot() -> dict[int, tuple[str, float, float]] | None:
    """Every program's name, memory and processor time, in one call to Windows.

    Asking per program, as psutil does, makes Windows build this same list once per program: about 3 seconds for 400 of them.
    """
    if sys.platform != "win32" or sys.maxsize <= 2 ** 32:
        return None
    import ctypes
    size = 1 << 20
    for _ in range(4):
        buffer = ctypes.create_string_buffer(size)
        needed = ctypes.c_ulong()
        status = ctypes.windll.ntdll.NtQuerySystemInformation(5, buffer, size, ctypes.byref(needed)) & 0xFFFFFFFF  # 5: SystemProcessInformation
        if status != 0xC0000004:  # not "too small"
            break
        size = max(size * 2, needed.value + 65536)
    if status != 0:
        return None
    raw, base = buffer.raw, ctypes.addressof(buffer)
    read = int.from_bytes
    found, at = {}, 0
    while True:
        pid = read(raw[at + 0x50:at + 0x58], "little")
        length, where = read(raw[at + 0x38:at + 0x3A], "little"), read(raw[at + 0x40:at + 0x48], "little")
        name = raw[where - base:where - base + length].decode("utf-16-le", "replace") if where else "System"
        seconds = (read(raw[at + 0x28:at + 0x30], "little") + read(raw[at + 0x30:at + 0x38], "little")) / 1e7
        found[pid] = (name, read(raw[at + 0x90:at + 0x98], "little") / 1048576, seconds)
        step = read(raw[at:at + 4], "little")
        if not step:
            return found
        at += step


def _snapshot() -> dict[int, tuple[str, float, float]]:
    fast = None
    try:
        fast = _windows_snapshot()
    except (OSError, ValueError):
        pass
    if fast:
        return fast
    found = {}
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            memory = p.info.get("memory_info")
            found[p.info["pid"]] = (p.info.get("name") or "?", memory.rss / 1048576 if memory else 0.0, sum(p.cpu_times()[:2]))
        except psutil.Error:
            continue
    return found


# Closing these would stop Windows, its antivirus or this app itself.
PROTECTED = ("Windows", "System", "Secure System", "Registry", "MsMpEng", "Shared Canvas", "Memory Compression", "csrss", "wininit", "winlogon",
             "smss", "lsass", "services", "fontdrvhost", "dwm", "sihost", "ctfmon", "audiodg", "spoolsv", "SecurityHealthService", "NisSrv")


def closable(name: str) -> bool:
    return not any(name == p or name.startswith(p + ":") or name.startswith(p + " ") for p in PROTECTED)


def close_group(name: str, force: bool = False) -> dict:
    """Closes every program in one row of the gauges' list: politely first, so it can ask to save. Only yours, never Windows'."""
    import subprocess
    if psutil is None or not closable(name):
        raise ValueError(f"{name} keeps Windows or this app running, so it can't be closed from here.")
    me = psutil.Process().username()
    pids = []
    for pid, (exe, _, _) in _snapshot().items():
        if pid and _label(pid, exe) == name:
            try:
                if psutil.Process(pid).username() == me:
                    pids.append(pid)
            except psutil.Error:
                pass
    if not pids:
        raise ValueError(f"Nothing called {name} that's yours is running.")
    for pid in pids:
        try:
            if force:
                psutil.Process(pid).kill()
            else:  # like clicking its X: a program with unsaved work gets to ask
                subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, creationflags=0x08000000, timeout=10)
        except (psutil.Error, subprocess.SubprocessError, OSError):
            pass
    time.sleep(3)
    left = sum(1 for pid in pids if psutil.pid_exists(pid))
    global _top_cache
    _top_cache = None
    return {"name": name, "asked": len(pids), "still_running": left}


def top_users(limit: int = 8) -> dict:
    """What's using the memory, the processor and the graphics card. Asked only while a gauge is hovered."""
    global _top_cache
    with _top_lock:  # several screens hovering share one reading
        if _top_cache and _top_cache[1] == limit and time.monotonic() - _top_cache[0] < TOP_FRESH_SECONDS:
            return _top_cache[2]
        result = _read_top(limit)
        _top_cache = (time.monotonic(), limit, result)
        return result


def _read_top(limit: int) -> dict:
    global _last_read
    if psutil is None:
        return {}
    now = time.monotonic()
    wait = now - _last_read > 30 or not _last_cpu
    groups: dict[str, dict] = {}
    pid_label: dict[int, str] = {}
    fresh: dict[int, float] = {}
    if wait:  # no earlier reading to compare with, so take one
        _last_cpu.update({pid: row[2] for pid, row in _snapshot().items()})
        _last_read = now
        time.sleep(0.4)
        now = time.monotonic()
    span = max(0.05, now - _last_read) * (psutil.cpu_count() or 1)
    for pid, (name, ram_mb, used) in _snapshot().items():
        if pid == 0:  # "System Idle Process" is the unused part, not a program using it
            continue
        fresh[pid] = used
        label = _label(pid, name)
        pid_label[pid] = label
        row = groups.setdefault(label, {"name": label, "ram_mb": 0.0, "cpu": 0.0, "vram_mb": 0.0, "count": 0})
        row["count"] += 1
        row["ram_mb"] += ram_mb
        row["cpu"] += max(0.0, used - _last_cpu.get(pid, used)) / span * 100
    _last_cpu.clear()
    _last_cpu.update(fresh)
    _last_read = now
    for key in [k for k in _labels if k[0] not in fresh]:
        del _labels[key]
    gpu_ok = False
    try:
        import pynvml
        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        seen = set()
        for proc in [*pynvml.nvmlDeviceGetComputeRunningProcesses(handle), *pynvml.nvmlDeviceGetGraphicsRunningProcesses(handle)]:
            if proc.pid in seen:
                continue
            seen.add(proc.pid)
            memory = proc.usedGpuMemory
            if memory and proc.pid in pid_label:
                groups[pid_label[proc.pid]]["vram_mb"] += memory / 1048576
                gpu_ok = True
    except Exception:
        pass
    def best(key: str, least: float) -> list[dict]:
        rows = [{"name": g["name"], "value": round(g[key], 1), "count": g["count"], "closable": closable(g["name"])} for g in groups.values() if g[key] >= least]
        return sorted(rows, key=lambda r: -r["value"])[:limit]
    return {"ram": best("ram_mb", 20), "cpu": best("cpu", 0.1), "vram": best("vram_mb", 1), "vram_known": gpu_ok}


TRAINERS = {"vision_train_worker.py": "Vision model", "train_worker.py": "Text model", "scratch_worker.py": "New model from scratch"}
TRAINING_FRESH_SECONDS = 10.0
_trainer_lines: dict[int, list[str] | None] = {}
_training_cache: tuple[float, list[dict]] | None = None


RECENT_STEPS = 20  # the finish time follows the speed over about this many recent steps


def _last_progress(log: Path) -> dict:
    """The newest step line a trainer printed to its log (they print one JSON line per few steps), plus `eta`: when it
    should finish (epoch seconds), from the speed over the last ~20 steps and counted from when that line was written,
    so it moves as soon as the speed does instead of following the whole run's average."""
    try:
        with log.open("rb") as f:
            size = log.stat().st_size
            f.seek(max(0, size - 8192))
            lines = f.read().decode("utf-8", "replace").splitlines()
        written = log.stat().st_mtime
    except OSError:
        return {}
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("step") and isinstance(row.get("seconds"), (int, float)):
            rows.append(row)
    if not rows:
        return {}
    last = dict(rows[-1])
    earlier = next((r for r in reversed(rows[:-1]) if last["step"] - r["step"] >= RECENT_STEPS), rows[0] if len(rows) > 1 else None)
    if earlier and last["step"] > earlier["step"] and last["seconds"] > earlier["seconds"]:
        per_step = (last["seconds"] - earlier["seconds"]) / (last["step"] - earlier["step"])
    else:
        per_step = last["seconds"] / last["step"]
    if last.get("total"):
        last["eta"] = round(written + per_step * max(0, last["total"] - last["step"]), 1)
        last["per_step"] = round(per_step, 2)
    return last


def training_runs() -> list[dict]:
    """Models being trained on this laptop right now, whether the app started them or something else did.

    A trainer is found by its worker script on its command line; its progress comes from `<--out>.log` when it writes one
    (the app's own runs report theirs over the app's live channel instead). Which trainers are running is checked at most
    every 10 seconds; their logs are read on every call (the last 8 KB of a file).
    """
    global _training_cache
    if _training_cache and time.monotonic() - _training_cache[0] < TRAINING_FRESH_SECONDS:
        return [_with_progress(run) for run in _training_cache[1]]
    runs: list[dict] = []
    alive: set[int] = set()
    try:
        snapshot = _snapshot() if psutil else {}
    except Exception:
        snapshot = {}
    for pid, (name, _, _) in snapshot.items():
        if not name.lower().startswith("python"):
            continue
        alive.add(pid)
        if pid not in _trainer_lines:
            try:
                _trainer_lines[pid] = psutil.Process(pid).cmdline()
            except psutil.Error:
                _trainer_lines[pid] = None
        line = _trainer_lines[pid]
        if not line:
            continue
        script = next((Path(part).name for part in line if Path(part).name in TRAINERS), None)
        if not script and ("app.cu_practice" in line or any(Path(part).name == "cu_practice.py" for part in line)):
            runs.append(_practice_run(pid, line))
            continue
        if not script:
            continue
        out = line[line.index("--out") + 1] if "--out" in line[:-1] else ""
        run = {"pid": pid, "kind": TRAINERS[script], "name": Path(out).name or script, "started": None, "log": out + ".log" if out else ""}
        try:
            run["started"] = psutil.Process(pid).create_time()
        except psutil.Error:
            pass
        runs.append(run)
    for pid in [p for p in _trainer_lines if p not in alive]:
        del _trainer_lines[pid]
    # The venv launcher and the real Python it starts carry the same command line: keep one.
    seen, unique = set(), []
    for run in sorted(runs, key=lambda r: (-bool(r["log"]), -bool(r["started"]))):
        if run["name"] not in seen:
            seen.add(run["name"])
            unique.append(run)
    _training_cache = (time.monotonic(), unique)
    return [_with_progress(run) for run in unique]


def _practice_run(pid: int, line: list[str]) -> dict:
    """A computer-use practice run (cu_practice): it makes training examples rather than training, for a set time."""
    def arg(name: str, default: str = "") -> str:
        return line[line.index(name) + 1] if name in line[:-1] else default
    out = arg("--out")
    try:
        minutes = float(arg("--minutes", "60"))
    except ValueError:
        minutes = 60.0
    run = {"pid": pid, "kind": "Computer-use practice" + (" (hidden browser)" if "--private" in line else " (on your screen)"),
           "name": Path(out).name if out else "practice", "started": None, "log": "", "practice": out, "minutes": minutes}
    try:
        run["started"] = psutil.Process(pid).create_time()
    except psutil.Error:
        pass
    return run


def _practice_progress(run: dict) -> dict:
    """How far a practice run is: by the clock (it runs for a set time), plus what it has made so far."""
    folder, out = Path(run["practice"]), {}
    try:
        out.update({k: v for k, v in json.loads((folder / "progress.json").read_text("utf-8")).items()
                    if k in ("tries", "wins", "examples", "task")})
    except (OSError, ValueError, AttributeError):
        try:  # runs started before progress.json existed: count the examples it kept
            with (folder / "train.jsonl").open("rb") as f:
                out["examples"] = sum(1 for _ in f)
        except OSError:
            pass
    if run.get("started") and run.get("minutes"):
        span = run["minutes"] * 60
        out["pct"] = round(min(100.0, 100 * (time.time() - run["started"]) / span), 1)
        out["eta"] = round(run["started"] + span, 1)
    return out


def _with_progress(run: dict) -> dict:
    out = {k: v for k, v in run.items() if k not in ("log", "practice")}
    if run.get("practice"):
        out.update(_practice_progress(run))
        return out
    if run.get("log"):
        progress = _last_progress(Path(run["log"]))
        for key in ("step", "total", "loss", "val_loss", "seconds", "peak_gb", "eta", "per_step", "learning"):
            if key in progress:
                out[key] = progress[key]
    return out


class Counters:
    """Windows performance counters (PDH), kept open because the first read of each is the slow one."""

    def __init__(self) -> None:
        self.query = None
        self.items: dict[str, object] = {}
        if os.name != "nt":
            return
        import ctypes
        self._ctypes = ctypes
        self.pdh = ctypes.windll.pdh
        query = ctypes.c_void_p()
        if self.pdh.PdhOpenQueryW(None, None, ctypes.byref(query)) != 0:
            return
        self.query = query
        # The same counters Task Manager reads, so the numbers here match it.
        for name, path in (("thermal", r"\Thermal Zone Information(*)\High Precision Temperature"),
                           ("gpu", r"\GPU Engine(*)\Utilization Percentage"),
                           ("vram", r"\GPU Adapter Memory(*)\Dedicated Usage"),
                           ("shared", r"\GPU Adapter Memory(*)\Shared Usage"),
                           ("cpu", r"\Processor Information(_Total)\% Processor Utility"),
                           ("disk", r"\PhysicalDisk(*)\% Idle Time")):
            counter = ctypes.c_void_p()
            if self.pdh.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter)) == 0:
                self.items[name] = counter
        self.pdh.PdhCollectQueryData(query)

    def read(self) -> dict[str, dict[str, float]]:
        if not self.query:
            return {}
        ctypes = self._ctypes
        if self.pdh.PdhCollectQueryData(self.query) != 0:
            return {}
        out: dict[str, dict[str, float]] = {}

        class Value(ctypes.Structure):
            _fields_ = [("status", ctypes.c_uint32), ("value", ctypes.c_double)]

        class Item(ctypes.Structure):
            _fields_ = [("name", ctypes.c_wchar_p), ("value", Value)]

        for name, counter in self.items.items():
            size, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
            status = self.pdh.PdhGetFormattedCounterArrayW(counter, 0x200, ctypes.byref(size), ctypes.byref(count), None)
            if status & 0xFFFFFFFF != 0x800007D2 or not size.value:  # PDH_MORE_DATA
                continue
            buffer = ctypes.create_string_buffer(size.value)
            if self.pdh.PdhGetFormattedCounterArrayW(counter, 0x200, ctypes.byref(size), ctypes.byref(count), buffer) != 0:
                continue
            rows = ctypes.cast(buffer, ctypes.POINTER(Item))
            out[name] = {rows[i].name: rows[i].value.value for i in range(count.value) if rows[i].value.status in (0, 1)}
        return out


def _adapter_names() -> dict[str, str]:
    """Windows names its GPU counters by a code. The registry says which graphics card each code means."""
    if os.name != "nt":
        return {}
    import winreg
    names: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\DirectX") as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                    try:
                        description = winreg.QueryValueEx(key, "Description")[0]
                        luid = winreg.QueryValueEx(key, "AdapterLuid")[0]
                    except OSError:
                        continue
                    if "Basic Render" not in description:
                        names[f"{luid & 0xffffffff:08x}"] = description
    except OSError:
        pass
    return names


def _adapter_memory() -> dict[str, tuple[int, int]]:
    """Each graphics card's own memory and how much of the laptop's RAM it may borrow (MB), by counter code: the
    figures Task Manager shows. Built-in graphics (the Radeon 740M) have little of their own and borrow the rest."""
    if os.name != "nt":
        return {}
    import winreg
    sizes: dict[str, tuple[int, int]] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\DirectX") as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                    try:
                        luid = winreg.QueryValueEx(key, "AdapterLuid")[0]
                        own = int(winreg.QueryValueEx(key, "DedicatedVideoMemory")[0])
                        shared = int(winreg.QueryValueEx(key, "SharedSystemMemory")[0])
                    except (OSError, ValueError, TypeError):
                        continue
                    sizes[f"{luid & 0xffffffff:08x}"] = (round(own / 1048576), round(shared / 1048576))
    except OSError:
        pass
    return sizes


_LAPTOP_CHASSIS = {8, 9, 10, 14, 30, 31, 32}
_DESKTOP_CHASSIS = {3, 4, 5, 6, 7, 13, 15, 16, 17, 23, 24, 35, 36}
_DEVICE_LABELS = {"desktop": "This desktop PC", "laptop": "This laptop", "tablet": "This tablet", "computer": "This computer"}


def _form_factor(chassis, category, has_battery=False):
    def numbers(vals):
        out = set()
        for value in vals:
            try:
                out.add(int(value))
            except (ValueError, TypeError):
                pass
        return out

    types = numbers(chassis if isinstance(chassis, (tuple, list)) else [chassis])
    category = numbers([category])
    if 30 in types:
        return "tablet"
    if types & _LAPTOP_CHASSIS:
        return "laptop"
    if types & _DESKTOP_CHASSIS:
        return "desktop"  # a UPS must not turn a desktop into a laptop
    if 2 in category:
        return "laptop"
    if category & {1, 3, 4, 5, 6, 7}:
        return "desktop"
    return "laptop" if has_battery else "computer"


def _windows_inventory() -> dict:
    """Read only the fields shown in the UI; no serials or identifiers."""
    script = (
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new(); "
        "$ErrorActionPreference='SilentlyContinue'; "
        "$system=Get-CimInstance Win32_ComputerSystem; "
        "$chassis=@(Get-CimInstance Win32_SystemEnclosure | ForEach-Object { $_.ChassisTypes }); "
        "$cpu=Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name; "
        "$gpu=@(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name); "
        "@{category=$system.PCSystemType; chassis=$chassis; cpu=$cpu; gpus=$gpu} | ConvertTo-Json -Compress"
    )
    try:
        # Select the built-in Windows PowerShell, not an executable in the project or PATH.
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        r = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                           check=True, timeout=5, encoding="utf-8-sig", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = json.loads(r.stdout)
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _windows_cpu_name() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except (OSError, ImportError):
        return ""


@lru_cache(maxsize=1)
def hardware_info() -> dict:
    inventory = _windows_inventory() if os.name == "nt" else {}
    battery = False
    if os.name == "nt" and not inventory.get("chassis") and not inventory.get("category") and psutil:
        try:
            battery = psutil.sensors_battery() is not None
        except (OSError, AttributeError, NotImplementedError):
            pass
    kind = _form_factor(inventory.get("chassis"), inventory.get("category"), battery)
    name = (_windows_cpu_name() if os.name == "nt" else "") or str(inventory.get("cpu") or "").strip() or platform.processor()
    gpus = inventory.get("gpus")
    gpus = gpus if isinstance(gpus, list) else [gpus]
    return {"os": platform.system(), "form_factor": kind, "device_label": _DEVICE_LABELS[kind],
            "cpu_model": name or None,
            "cpu_cores": psutil.cpu_count(logical=False) if psutil else None,
            "cpu_threads": (psutil.cpu_count() if psutil else os.cpu_count()),
            "gpu_names": list(dict.fromkeys(str(g).strip() for g in gpus if isinstance(g, str)
                                           and g.strip() and "basic render" not in g.lower()))}


def _fallback_gpu_rows(rows, names, nvidia):
    known = {" ".join(g["name"].casefold().split()) for g in rows}
    for name in names:
        key = " ".join(name.casefold().split())
        if key not in known:
            row = {"name": name, "usage": None, "temp_c": None}
            if nvidia and "nvidia" in key and not any("nvidia" in other for other in known):
                row.update({k: v for k, v in nvidia.items() if k != "name"})
            rows.append(row)
            known.add(key)
    return rows


class SystemMonitor:
    def __init__(self, odometer_path: Path) -> None:
        self.path = odometer_path
        self._lock = threading.Lock()
        self._last: dict | None = None
        self._last_at = 0.0
        self._counters: Counters | None = None
        self._names: dict[str, str] | None = None
        self._sizes: dict[str, tuple[int, int]] = {}
        self._nvml = None
        self._nvml_failed = 0.0
        self._gpu_known: dict = {}
        self.miles = 0  # every token ever written, like a car's odometer
        self.trip = 0  # since the app started
        self._saved = 0
        self._recent: list[tuple[float, int]] = []
        try:
            self.miles = int(json.loads(odometer_path.read_text("utf-8"))["tokens"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self._saved = self.miles

    def add_tokens(self, count: int) -> None:
        if count > 0:
            self.miles += count
            self.trip += count
            self._recent.append((time.monotonic(), count))

    def _speed(self) -> float:
        now = time.monotonic()
        self._recent = [r for r in self._recent if now - r[0] < 5]
        if not self._recent:
            return 0.0
        return round(sum(c for _, c in self._recent) / max(1.0, now - self._recent[0][0]), 1)

    def save(self) -> None:
        if self.miles != self._saved:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"tokens": self.miles}), "utf-8")
            self._saved = self.miles

    def _nvidia(self) -> dict | None:
        try:
            if self._nvml is None:
                import pynvml
                pynvml.nvmlInit()
                self._nvml = pynvml
            n = self._nvml
            handle = n.nvmlDeviceGetHandleByIndex(0)
            # A laptop card that's asleep can refuse one question and still answer the others. Keep what's known.
            for key, read in (("name", lambda: n.nvmlDeviceGetName(handle)),
                              ("usage", lambda: n.nvmlDeviceGetUtilizationRates(handle).gpu),
                              ("temp_c", lambda: n.nvmlDeviceGetTemperature(handle, 0)),
                              ("memory_used_mb", lambda: round(n.nvmlDeviceGetMemoryInfo(handle).used / 1048576)),
                              ("memory_total_mb", lambda: round(n.nvmlDeviceGetMemoryInfo(handle).total / 1048576))):
                try:
                    value = read()
                    self._gpu_known[key] = value.decode(errors="replace") if isinstance(value, bytes) else value
                except n.NVMLError:
                    pass
            return dict(self._gpu_known)
        except Exception as e:  # a busy driver can refuse once: try again in a while, and say why the first time
            if self._nvml_failed == 0:
                print(f"[sysmon] can't read the NVIDIA card: {e!r}", file=sys.stderr, flush=True)
            self._nvml, self._nvml_failed = None, time.monotonic()
            return None

    def read(self) -> dict:
        """Safe to call from any screen as often as it likes."""
        with self._lock:
            if self._last and time.monotonic() - self._last_at < MIN_READ_SECONDS:
                return {**self._last, **self._live()}
            if self._counters is None:
                self._counters = Counters()
                self._names = _adapter_names()
                self._sizes = _adapter_memory()
            hardware = hardware_info()
            counters = self._counters.read()
            memory = psutil.virtual_memory() if psutil else None
            zones = [k / 10 - 273.15 for k in counters.get("thermal", {}).values() if 2300 < k < 4000]
            # Like Task Manager: each engine's use is added up over every program, and a card is as busy as its busiest engine.
            engines: dict[tuple, float] = {}
            for instance, value in counters.get("gpu", {}).items():
                found = re.search(r"luid_0x[0-9a-f]+_0x([0-9a-f]+)_phys_(\d+)_eng_(\d+)", instance, re.I)
                if found:
                    key = (found.group(1).lower()[-8:].rjust(8, "0"), found.group(2), found.group(3))
                    engines[key] = engines.get(key, 0.0) + value
            usage: dict[str, float] = {}
            for (code, _, _), value in engines.items():
                usage[code] = max(usage.get(code, 0.0), value)
            dedicated: dict[str, float] = {}
            for instance, value in counters.get("vram", {}).items():
                found = re.search(r"luid_0x[0-9a-f]+_0x([0-9a-f]+)", instance, re.I)
                if found:
                    code = found.group(1).lower()[-8:].rjust(8, "0")
                    dedicated[code] = dedicated.get(code, 0.0) + value / 1048576
            borrowed: dict[str, float] = {}
            for instance, value in counters.get("shared", {}).items():
                found = re.search(r"luid_0x[0-9a-f]+_0x([0-9a-f]+)", instance, re.I)
                if found:
                    code = found.group(1).lower()[-8:].rjust(8, "0")
                    borrowed[code] = borrowed.get(code, 0.0) + value / 1048576
            cpu_utility = counters.get("cpu", {})
            idle = counters.get("disk", {})
            disk_busy = max((100 - v for k, v in idle.items() if k != "_Total"), default=None)
            nvidia = self._nvidia() if time.monotonic() - self._nvml_failed > 30 or not self._nvml_failed else None
            gpus = []
            for code, name in (self._names or {}).items():
                row = {"name": name, "usage": round(min(100.0, usage.get(code, 0.0)), 1), "temp_c": None}
                if nvidia and "nvidia" in name.lower():
                    row.update({k: v for k, v in nvidia.items() if k not in ("usage", "name")})
                    # Windows' counters (and Task Manager's 3D graph) leave out CUDA work such as training, so the
                    # card can read 0% while it's flat out. NVIDIA's own figure counts it: take whichever is higher.
                    if nvidia.get("usage") is not None:
                        row["usage"] = round(max(row["usage"], float(nvidia["usage"])), 1)
                if code in dedicated and not row.get("memory_used_mb"):
                    row["memory_used_mb"] = round(dedicated[code])
                own, shared = (getattr(self, "_sizes", None) or {}).get(code, (0, 0))
                if own and not row.get("memory_total_mb"):
                    row["memory_total_mb"] = own
                if shared:  # RAM it's borrowing: most of what built-in graphics use
                    row["shared_used_mb"], row["shared_total_mb"] = round(borrowed.get(code, 0.0)), shared
                gpus.append(row)
            cuda_name = (nvidia or {}).get("name")
            names = hardware["gpu_names"]
            if cuda_name and not any("nvidia" in name.lower() for name in [*names, *(g["name"] for g in gpus)]):
                names = [*names, cuda_name]
            _fallback_gpu_rows(gpus, names, nvidia)
            gpus.sort(key=lambda g: "nvidia" not in g["name"].lower())
            drives = []
            for part in (psutil.disk_partitions(all=False) if psutil else []):
                if "cdrom" in part.opts or not part.fstype:
                    continue
                try:
                    used = psutil.disk_usage(part.mountpoint)
                except OSError:
                    continue
                drives.append({"name": part.mountpoint.rstrip("\\"), "used_gb": round(used.used / 2**30, 1), "total_gb": round(used.total / 2**30, 1), "usage": used.percent})
            self._last = {
                "disk": {"usage": round(min(100.0, max(0.0, disk_busy)), 1) if disk_busy is not None else None, "drives": drives},
                "cpu": {"name": hardware["cpu_model"], "cores": hardware["cpu_cores"], "threads": hardware["cpu_threads"],
                        "usage": round(min(100.0, next(iter(cpu_utility.values()))), 1) if cpu_utility else (psutil.cpu_percent(interval=None) if psutil else None),
                        "temp_c": round(max(zones), 1) if zones else None},
                "ram": {"usage": memory.percent if memory else None, "used_mb": round(memory.used / 1048576) if memory else None,
                        "total_mb": round(memory.total / 1048576) if memory else None, "temp_c": None},
                "gpus": gpus,
                "hardware": hardware,
                "training": training_runs(),
            }
            self._last_at = time.monotonic()
            return {**self._last, **self._live()}

    def _live(self) -> dict:
        return {"tokens": {"total": self.miles, "trip": self.trip, "per_second": self._speed()}}
