"""The Terminal: a fixed set of commands that only look, on the laptop or the phone.

Nothing here is a real shell. Each command is a small function that reads something (memory, processor, storage, battery,
network) and writes the answer as text. There's no way to run anything else through it, by the person or by the AI, so it
can't change or break anything on either device. ping is the one that reaches outside, and only takes a plain host name.
"""
from __future__ import annotations

import datetime as dt
import platform
import re
import socket
import subprocess
import time

try:
    import psutil
except ImportError:
    psutil = None

LAPTOP = {
    "help": "Every command, for the laptop and the phone",
    "status": "Memory, processor, graphics, disk and battery at a glance",
    "ram": "Memory in use, like Task Manager, and what's using the most",
    "cpu": "Processor use, speed, temperature, and what's using the most",
    "gpu": "Each graphics card: how busy, its memory and temperature",
    "disk": "Each drive: how full, and how busy right now",
    "processes": "The 10 programs using the most memory",
    "battery": "Charge, plugged in or not, and time left",
    "network": "This laptop's addresses, Wi-Fi name and Tailscale name",
    "ping": "ping <name>: can the laptop reach it, and how fast (e.g. ping google.com)",
    "system": "Windows version, processor, memory and the laptop's name",
    "uptime": "How long since the laptop started",
    "temps": "Processor and graphics temperatures",
    "time": "The laptop's date and time",
}
PHONE = {
    "status": "Memory, storage and battery at a glance",
    "ram": "The phone's memory in use",
    "storage": "How full the phone is",
    "battery": "Charge, charging or not, and temperature",
    "cpu": "Processor cores and roughly how busy it is",
    "device": "Phone model and Android version",
    "network": "Wi-Fi or mobile data, and the phone's address",
    "uptime": "How long since the phone started",
    "apps": "How many apps are installed",
}
HOST_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
NO_WINDOW = 0x08000000


def _gb(mb: float) -> str:
    return f"{mb / 1024:.1f} GB"


def help_text(topic: str = "") -> str:
    from . import terminal_library as lib
    topic = (topic or "").strip().lower()
    if topic in lib.GROUPS:
        return "\n".join(f"  {n.ljust(24)}{a}" for n, (g, a, _) in lib.C.items() if g == topic)
    width = max(map(len, [*LAPTOP, *PHONE])) + 2
    return "\n".join(["Commands for the laptop:", *[f"  {k.ljust(width)}{v}" for k, v in LAPTOP.items()], "",
                      lib.help_text(), "",
                      f"{len(LAPTOP) + len(lib.C)} laptop commands. Type help security, help defense, help pentest, help network or help system for one group.", "",
                      "Commands for the phone:", *[f"  {k.ljust(width)}{v}" for k, v in PHONE.items()]])


def run_laptop(line: str, monitor=None) -> str:
    """One command, already split from its words. Raises ValueError for anything that isn't one of the commands."""
    from . import terminal_library as lib
    words = (line or "").strip().split()
    if not words:
        return ""
    name, rest = words[0].lower(), words[1:]
    if name in lib.C and name not in LAPTOP:
        return lib.run(name, " ".join(rest))
    if name not in LAPTOP:
        raise ValueError(f"'{words[0]}' isn't a command here. Type help to see them all.")
    stats = monitor.read() if monitor else {}
    if name == "help":
        return help_text(rest[0] if rest else "")
    if name == "time":
        return dt.datetime.now().strftime("%A %d %B %Y, %H:%M:%S")
    if name == "uptime":
        up = time.time() - psutil.boot_time()
        return f"Up {int(up // 86400)} days, {int(up % 86400 // 3600)} hours, {int(up % 3600 // 60)} minutes (since {dt.datetime.fromtimestamp(psutil.boot_time()):%d %b %H:%M})"
    if name == "ram":
        ram = stats.get("ram", {})
        lines = [f"Memory: {_gb(ram.get('used_mb', 0))} of {_gb(ram.get('total_mb', 0))} in use ({ram.get('usage', 0):.0f}%)"]
        return "\n".join(lines + _top("ram", 5))
    if name == "cpu":
        cpu = stats.get("cpu", {})
        freq = psutil.cpu_freq()
        lines = [f"Processor: {cpu.get('usage', 0):.0f}% busy, {psutil.cpu_count(False)} cores / {psutil.cpu_count()} threads"
                 + (f", {freq.current / 1000:.2f} GHz" if freq else "") + (f", {cpu['temp_c']:.0f}°C" if cpu.get("temp_c") else "")]
        return "\n".join(lines + _top("cpu", 5))
    if name == "gpu":
        return "\n".join(_gpu_line(g) for g in stats.get("gpus", [])) or "No graphics card could be read."
    if name == "disk":
        disk = stats.get("disk", {})
        lines = [f"{d['name']}  {d['used_gb']} of {d['total_gb']} GB used ({d['usage']:.0f}%), {d['total_gb'] - d['used_gb']:.1f} GB free" for d in disk.get("drives", [])]
        if disk.get("usage") is not None:
            lines.append(f"Busy {disk['usage']:.0f}% of the time right now")
        return "\n".join(lines) or "No drives could be read."
    if name == "processes":
        return "\n".join(["The programs using the most memory:", *_top("ram", 10)])
    if name == "battery":
        b = psutil.sensors_battery()
        if not b:
            return "No battery: this is plugged in all the time, or Windows doesn't report it."
        left = "" if b.power_plugged or b.secsleft in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) else f", about {b.secsleft // 3600}h {b.secsleft % 3600 // 60}m left"
        return f"Battery {b.percent:.0f}%, {'plugged in' if b.power_plugged else 'on battery'}{left}"
    if name == "network":
        return _network()
    if name == "ping":
        if not rest or not HOST_NAME.match(rest[0]):
            raise ValueError("ping needs a name or address, like: ping google.com")
        out = subprocess.run(["ping", "-n", "4", rest[0]], capture_output=True, text=True, timeout=25, creationflags=NO_WINDOW)
        return "\n".join(line for line in out.stdout.splitlines() if line.strip()) or "No answer."
    if name == "system":
        ram = stats.get("ram", {})
        return (f"{platform.system()} {platform.release()} (build {platform.version()})\n{_cpu_name()}\n"
                f"Memory {_gb(ram.get('total_mb', 0))}\nName: {socket.gethostname()}")
    if name == "temps":
        lines = [f"Processor: {stats.get('cpu', {}).get('temp_c') or '–'}°C"]
        lines += [f"{g['name']}: {g['temp_c']}°C" for g in stats.get("gpus", []) if g.get("temp_c") is not None]
        return "\n".join(lines)
    # status
    return "\n".join([run_laptop("ram", monitor).splitlines()[0], run_laptop("cpu", monitor).splitlines()[0],
                      *[_gpu_line(g) for g in stats.get("gpus", [])], *run_laptop("disk", monitor).splitlines(), run_laptop("battery", monitor)])


def _gpu_line(g: dict) -> str:
    memory = f", memory {_gb(g['memory_used_mb'])}" + (f" of {_gb(g['memory_total_mb'])}" if g.get("memory_total_mb") else "") if g.get("memory_used_mb") is not None else ""
    return f"{g['name']}: {g.get('usage', 0):.0f}% busy{memory}" + (f", {g['temp_c']}°C" if g.get("temp_c") is not None else "")


def _top(kind: str, count: int) -> list[str]:
    from .sysmon import top_users
    rows = top_users(count).get(kind, [])
    unit = (lambda v: f"{v:.1f}%") if kind == "cpu" else (lambda v: _gb(v) if v >= 1024 else f"{v:.0f} MB")
    return [f"  {r['name']}" + (f" ({r['count']})" if r["count"] > 1 else "") + f": {unit(r['value'])}" for r in rows]


def _cpu_name() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except OSError:
        return platform.processor()


def _network() -> str:
    lines = []
    for name, addresses in psutil.net_if_addrs().items():
        up = psutil.net_if_stats().get(name)
        for a in addresses:
            if a.family == socket.AF_INET and up and up.isup and not a.address.startswith("127."):
                lines.append(f"{name}: {a.address}")
    try:
        wifi = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=8, creationflags=NO_WINDOW).stdout
        if found := re.search(r"^\s*SSID\s*:\s*(.+)$", wifi, re.M):
            lines.append(f"Wi-Fi: {found.group(1).strip()}")
    except (OSError, subprocess.SubprocessError):
        pass
    return "\n".join(lines) or "No network connection."


def phone_command(line: str) -> str:
    """Checks a phone command and returns what to ask the phone for."""
    name = (line or "").strip().split()[0].lower() if (line or "").strip() else ""
    if name == "help":
        return "help"
    if name not in PHONE:
        raise ValueError(f"'{name}' isn't a phone command. Type help to see them.")
    return name
