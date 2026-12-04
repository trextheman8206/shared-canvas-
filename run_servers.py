from __future__ import annotations

import contextlib
import ctypes
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONTROL_DIR = ROOT / "control_mesh"
HOST_CHANGE_SECONDS = 5
CONTROL_ENV = CONTROL_DIR / ".env"


LID_RESTORE_FILE = ROOT / "backend" / "data" / "lid_restore.json"
LID_NO_READ = "Could not read the lid-close setting; set it to Do nothing in Windows Power Options to use the laptop closed."
LID_NO_WRITE = "Could not change the lid-close setting; set it to Do nothing in Windows Power Options to use the laptop closed."


def stay_on_as_server(data_dir: Path) -> bool:
    """Settings' "keep this laptop on as a server": your phone can reach the AI and tools even with the window closed and the lid down."""
    try:
        return bool(json.loads((data_dir / "settings.json").read_text("utf-8")).get("stay_on"))
    except (OSError, ValueError):
        return False


class AwakeGuard:
    """Keep Windows awake while serving and temporarily ignore lid close."""

    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    ES_AWAYMODE_REQUIRED = 0x00000040

    def __init__(self, on_battery: bool = True, restore_file: Path = LID_RESTORE_FILE) -> None:
        self.on_battery = on_battery
        self.restore_file = restore_file
        self.execution_state_active = False
        self.lid_setting: tuple[str, dict[str, int]] | None = None
        self._released = False

    def acquire(self) -> None:
        if os.name != "nt":
            return
        self._restore_after_crash()
        try:
            result = ctypes.windll.kernel32.SetThreadExecutionState(
                self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED | self.ES_AWAYMODE_REQUIRED
            )
            self.execution_state_active = bool(result)
        except (AttributeError, OSError):
            self.execution_state_active = False
        if self.execution_state_active:
            print("Windows sleep prevention and away-mode are active while this server runs.", flush=True)
        else:
            print("Windows did not enable sleep prevention; check power policy permissions.", flush=True)
        self._set_lid_action()

    def _powercfg(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["powercfg", *args], capture_output=True, text=True, timeout=8)

    def _read_lid_setting(self, scheme: str) -> dict[str, int] | None:
        """The lid action is a hidden setting on many laptops, and /query leaves those out; /qh includes them."""
        try:
            query = self._powercfg("/qh", scheme, "SUB_BUTTONS", "LIDACTION")
            if query.returncode:
                return None
            found = re.findall(r"Current (AC|DC) Power Setting Index:\s*0x([0-9a-fA-F]+)", query.stdout, re.I)
            values = {power.upper(): int(index, 16) for power, index in found}
            return values if "AC" in values and "DC" in values else None
        except (OSError, subprocess.SubprocessError):
            return None

    def _active_scheme(self) -> str | None:
        try:
            active = self._powercfg("/getactivescheme")
            match = re.search(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", active.stdout)
            return match.group(0) if match and not active.returncode else None
        except (OSError, subprocess.SubprocessError):
            return None

    def _write_lid(self, scheme: str, values: dict[str, int]) -> bool:
        flags = {"AC": "/setacvalueindex", "DC": "/setdcvalueindex"}
        ok = all(self._powercfg(flags[power], scheme, "SUB_BUTTONS", "LIDACTION", str(index)).returncode == 0
                 for power, index in values.items())
        return ok and self._powercfg("/setactive", scheme).returncode == 0

    def _set_lid_action(self) -> None:
        scheme = self._active_scheme()
        previous = self._read_lid_setting(scheme) if scheme else None
        if previous is None:
            print(LID_NO_READ, flush=True)
            return
        wanted = ("AC", "DC") if self.on_battery else ("AC",)
        changed = {power: previous[power] for power in wanted if previous[power] != 0}
        if not changed:
            print("Lid close is already set to Do nothing.", flush=True)
            return
        try:
            # Saved first: if this process is killed, the next launch can still put it back.
            self.restore_file.parent.mkdir(parents=True, exist_ok=True)
            self.restore_file.write_text(json.dumps({"scheme": scheme, "values": changed}), "utf-8")
            if self._write_lid(scheme, {power: 0 for power in changed}):
                self.lid_setting = (scheme, changed)
                where = "plugged in and on battery" if self.on_battery else "plugged in"
                print(f"Lid close is temporarily set to Do nothing ({where}); the previous setting comes back when the server stops.", flush=True)
                if self.on_battery:
                    print("Careful: a closed laptop keeps running and using battery. Don't put it in a bag while serving.", flush=True)
                return
            self._write_lid(scheme, changed)  # roll back a partially applied change
            self.restore_file.unlink(missing_ok=True)
            print(LID_NO_WRITE, flush=True)
        except (OSError, subprocess.SubprocessError):
            print(LID_NO_WRITE, flush=True)

    def _restore_lid(self, scheme: str, values: dict[str, int]) -> None:
        current = self._read_lid_setting(scheme) or {}
        # Preserve a user's own change made while the server was running.
        back = {power: index for power, index in values.items() if current.get(power) == 0}
        if back and self._write_lid(scheme, back):
            print("Restored the previous lid-close setting.", flush=True)

    def _restore_after_crash(self) -> None:
        try:
            saved = json.loads(self.restore_file.read_text("utf-8"))
            self._restore_lid(saved["scheme"], saved["values"])
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            print("Could not restore the earlier lid-close setting; review Windows Power Options.", flush=True)
        try:
            self.restore_file.unlink(missing_ok=True)
        except OSError:
            pass

    def release(self) -> None:
        if os.name != "nt" or self._released:
            return
        self._released = True
        if self.lid_setting:
            scheme, values = self.lid_setting
            try:
                self._restore_lid(scheme, values)
                self.restore_file.unlink(missing_ok=True)
            except (OSError, subprocess.SubprocessError):
                print("Could not restore the prior lid-close setting automatically; review Windows Power Options.", flush=True)
        if self.execution_state_active:
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(self.ES_CONTINUOUS)
            except (AttributeError, OSError):
                pass


def run_on_console_close(cleanup) -> object | None:
    """Closing the window skips `finally`, so Windows has to tell us. Keep the returned handler alive."""
    if os.name != "nt":
        return None
    handler_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

    def on_event(event: int) -> int:
        if event in (2, 5, 6):  # window closed, logoff, shutdown; Ctrl+C still arrives as KeyboardInterrupt
            cleanup()
        return 0

    handler = handler_type(on_event)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True)
    return handler


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text("utf-8").splitlines():
            row = line.strip()
            if row and not row.startswith("#") and "=" in row:
                key, _, value = row.partition("=")
                values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def ensure_control_config() -> dict[str, str]:
    values = read_env(CONTROL_ENV)
    token = values.get("CONTROL_TOKEN", "")
    if len(token) < 32 or token.startswith("replace-with-"):
        token = secrets.token_urlsafe(48)
    values["CONTROL_TOKEN"] = token
    for retired in ("MOBILE_PAIRING_KEY", "GOOGLE_CLIENT_ID", "ALLOW_GUEST_LOGIN"):
        values.pop(retired, None)
    values.setdefault("MESH_NODE_TOKEN", "")
    values.setdefault("HF_ALLOWED_MODELS", "Qwen/Qwen2.5-1.5B-Instruct")
    values.setdefault("HF_CACHE_DIR", "./model-cache")
    values.setdefault("CONTROL_HOST", "0.0.0.0")
    values.setdefault("CONTROL_PORT", "8765")
    values.setdefault("TELEMETRY_INTERVAL_SECONDS", "1")
    values.setdefault("MAX_NEW_TOKENS", "1024")
    values.setdefault("KEEP_AWAKE_ON_BATTERY", "1")
    values.setdefault("CLOUDFLARE_TUNNEL_TOKEN", "")
    values.setdefault("PUBLIC_URL", "")
    CONTROL_ENV.write_text("\n".join(f"{key}={value}" for key, value in values.items()) + "\n", encoding="utf-8")
    return values


def offer_host_change(store, username: str) -> str:
    """A few seconds to change the host sign-in at launch, without holding up an unattended start."""
    if os.name != "nt" or not sys.stdin or not sys.stdin.isatty():
        return username
    import msvcrt
    from set_host_password import prompt_for_host
    print(f"Host sign-in: {username}. Press C within {HOST_CHANGE_SECONDS:g} seconds to change the username or password, or any other key to skip.", flush=True)
    deadline = time.monotonic() + HOST_CHANGE_SECONDS
    while time.monotonic() < deadline:
        if msvcrt.kbhit():
            key = msvcrt.getwch()
            if key == "\x03":
                raise KeyboardInterrupt
            return prompt_for_host(store) if key in "cC" else username
        time.sleep(0.05)
    return username


def ensure_host_account() -> str | None:
    """The host signs in with a username and password; the first launch on a laptop sets them."""
    sys.path.insert(0, str(CONTROL_DIR))
    from set_host_password import ACCOUNTS_DB, prompt_for_host
    from backend.accounts import AccountStore
    store = AccountStore(ACCOUNTS_DB)
    if store.has_host():
        return offer_host_change(store, store.host_username())
    if sys.stdin and sys.stdin.isatty():
        print("Create your host account. Only you should know this password.", flush=True)
        return prompt_for_host(store)
    print("No host account yet. Open Shared Canvas on this laptop and it will ask you to make one.", flush=True)
    return None


def local_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            address = probe.getsockname()[0]
            if ipaddress.ip_address(address).is_private:
                return address
    except OSError:
        pass
    return "127.0.0.1"


def find_cloudflared() -> str | None:
    found = shutil.which("cloudflared")
    if found:
        return found
    # The installer updates PATH only for windows opened after it ran.
    for base in (os.getenv("ProgramFiles(x86)"), os.getenv("ProgramFiles")):
        candidate = Path(base or "") / "cloudflared" / "cloudflared.exe"
        if base and candidate.exists():
            return str(candidate)
    return None


def start_tunnel(config: dict[str, str], log, flags: int, *, launch=None) -> subprocess.Popen | None:
    """Run the Cloudflare Tunnel set up in the dashboard, if this .env has its token."""
    token = config.get("CLOUDFLARE_TUNNEL_TOKEN", "")
    if not token:
        return None
    cloudflared = find_cloudflared()
    if not cloudflared:
        print("CLOUDFLARE_TUNNEL_TOKEN is set, but cloudflared isn't installed; the public address is offline.", flush=True)
        return None
    # Passed by environment so the token never shows up in a process listing.
    process = (launch or subprocess.Popen)([cloudflared, "tunnel", "--no-autoupdate", "run"],
                                          cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                          creationflags=flags, env={**os.environ, "TUNNEL_TOKEN": token})
    public_url = config.get("PUBLIC_URL", "")
    print(f"Public address: {public_url}/mobile" if public_url else "Cloudflare Tunnel is starting.", flush=True)
    return process


def trim_log(path: Path, keep: int = 2_000_000) -> None:
    """Logs only ever grow, and this folder may be synced by OneDrive: keep the recent end."""
    try:
        if path.stat().st_size > keep * 2:
            with path.open("rb") as f:
                f.seek(-keep, os.SEEK_END)
                tail = f.read()
            path.write_bytes(tail)
    except OSError:
        pass


class ServerProcesses:
    """Keep both services, their workers and the tunnel in one Windows job."""

    def __init__(self) -> None:
        self._handle = None
        self._lock = threading.Lock()
        if os.name != "nt":
            return
        from ctypes import wintypes as wt

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                ("flags", wt.DWORD), ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
                ("active_process_limit", wt.DWORD), ("affinity", ctypes.c_size_t),
                ("priority_class", wt.DWORD), ("scheduling_class", wt.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
                        ("memory_limits", ctypes.c_size_t * 4)]

        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateJobObjectW.restype = wt.HANDLE
        self._kernel.OpenProcess.restype = wt.HANDLE
        self._kernel.CloseHandle.argtypes = [wt.HANDLE]
        self._kernel.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        self._kernel.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
        handle = self._kernel.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK.
        # A personal editor explicitly opened on the desktop keeps its unsaved work.
        limits.basic.flags = 0x2000 | 0x0800
        if not self._kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            self._kernel.CloseHandle(handle)
            raise ctypes.WinError(error)
        self._handle = handle

    def launch(self, command: list[str], *, creationflags: int = 0, **kwargs) -> subprocess.Popen:
        if os.name != "nt":
            return subprocess.Popen(command, creationflags=creationflags, **kwargs)

        import psutil

        with self._lock:
            if self._handle is None:
                raise RuntimeError("Shared Canvas is shutting down")
            # The venv wrapper and the server can spawn children as soon as their first thread runs.
            process = subprocess.Popen(command, creationflags=creationflags | 0x4, **kwargs)  # CREATE_SUSPENDED
            try:
                handle = self._kernel.OpenProcess(0x0101, False, process.pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
                if not handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    if not self._kernel.AssignProcessToJobObject(self._handle, handle):
                        raise ctypes.WinError(ctypes.get_last_error())
                finally:
                    self._kernel.CloseHandle(handle)
                psutil.Process(process.pid).resume()
            except BaseException:
                with contextlib.suppress(OSError):
                    process.kill()
                process.wait(timeout=5)
                raise
            return process

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                self._kernel.CloseHandle(self._handle)
                self._handle = None


def stop_processes(processes: list[subprocess.Popen]) -> None:
    for process in processes:
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
    deadline = time.monotonic() + 3
    for process in processes:
        if process.poll() is None:
            try:
                process.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)


def main(stop=None) -> int:
    """`stop` is set by the desktop window when it closes."""
    for stream in (sys.stdout, sys.stderr):  # a Windows console's codepage can't print every character
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    python_path = ROOT / "backend" / ".venv" / "Scripts" / "python.exe"
    python = str(python_path if python_path.exists() else Path(sys.executable))
    try:
        config = ensure_control_config()
        host_username = ensure_host_account()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as exc:
        print(f"Control server setup failed: {exc}", file=sys.stderr, flush=True)
        return 2
    canvas_host = os.getenv("CW_HOST", "127.0.0.1")
    canvas_port = os.getenv("CW_PORT", "8000")
    control_host = config["CONTROL_HOST"]
    control_port = config["CONTROL_PORT"]
    protocol = "https" if config.get("CONTROL_TLS_CERTFILE") and config.get("CONTROL_TLS_KEYFILE") else "http"
    mobile_url = f"{protocol}://{local_lan_ip()}:{control_port}/mobile"

    data_dir = ROOT / "backend" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    for old_log in ("server.log", "control_server.log", "tunnel.log"):
        trim_log(data_dir / old_log)
    canvas_log = (data_dir / "server.log").open("a", encoding="utf-8")
    control_log = (data_dir / "control_server.log").open("a", encoding="utf-8")
    tunnel_log = (data_dir / "tunnel.log").open("a", encoding="utf-8")
    processes: list[subprocess.Popen] = []
    tunnel_processes: list[subprocess.Popen] = []  # apart: a dropped tunnel must not stop the local servers
    awake_guard = AwakeGuard(on_battery=config.get("KEEP_AWAKE_ON_BATTERY", "1") != "0")
    flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0
    # No per-request logging: it's disk writes for every call, and the files only get read when something's wrong.
    canvas_command = [python, "-m", "uvicorn", "app.main:app", "--app-dir", str(ROOT / "backend"),
                      "--host", canvas_host, "--port", canvas_port, "--no-access-log", "--log-level", "warning"]
    control_command = [python, "-m", "uvicorn", "backend.main:app", "--app-dir", str(CONTROL_DIR),
                       "--host", control_host, "--port", control_port, "--no-access-log", "--log-level", "warning"]
    # The two servers on this computer use this to talk about connected devices. New on every start.
    internal = {"CW_INTERNAL_TOKEN": secrets.token_urlsafe(32), "CW_CONTROL_URL": f"{protocol}://127.0.0.1:{control_port}",
                "CW_PUBLIC_BASE": f"{protocol}://{local_lan_ip()}:{control_port}"}
    canvas_process_env = {**os.environ, **internal}
    if os.name == "nt":
        canvas_process_env["CW_MANAGED_SERVER_JOB"] = "1"
    control_process_env = os.environ.copy()
    control_process_env.update(config)
    control_process_env.update(internal)
    if protocol == "https":
        control_command += ["--ssl-certfile", config["CONTROL_TLS_CERTFILE"], "--ssl-keyfile", config["CONTROL_TLS_KEYFILE"]]

    owned = ServerProcesses()

    def cleanup() -> None:
        try:
            owned.close()
            stop_processes(processes + tunnel_processes)
        finally:
            awake_guard.release()

    console_handler = run_on_console_close(cleanup)
    try:
        awake_guard.acquire()
        processes.append(owned.launch(canvas_command, cwd=ROOT, stdout=canvas_log, stderr=subprocess.STDOUT,
                                      creationflags=flags, env=canvas_process_env))
        processes.append(owned.launch(control_command, cwd=CONTROL_DIR, stdout=control_log, stderr=subprocess.STDOUT,
                                      creationflags=flags, env=control_process_env))
        tunnel = start_tunnel(config, tunnel_log, flags, launch=owned.launch)
        if tunnel:
            tunnel_processes.append(tunnel)
        print(f"Shared Canvas: http://localhost:{canvas_port}", flush=True)
        print(f"Mobile Control Center: {mobile_url}", flush=True)
        if host_username:
            print(f"Host sign-in: {host_username}. Anyone else can tap Create account and joins as a user.", flush=True)
        print("Keep this window open; closing it stops both servers.", flush=True)
        closed_flag = data_dir / "window_closed"
        closed_flag.unlink(missing_ok=True)
        awake = True
        while not (stop and stop.is_set()):
            for process in processes:
                if process.poll() is not None:
                    return process.returncode or 0
            # With the window closed the laptop is only waiting for your voice keys, so it's free to sleep, and its lid works as normal.
            closed = closed_flag.exists() and not stay_on_as_server(data_dir)
            if closed and awake:
                awake_guard.release()
                awake = False
            elif not closed and not awake:
                awake_guard = AwakeGuard(on_battery=config.get("KEEP_AWAKE_ON_BATTERY", "1") != "0")
                awake_guard.acquire()
                awake = True
            time.sleep(0.4)
        return 0
    except KeyboardInterrupt:
        print("Stopping both servers…", flush=True)
        return 0
    finally:
        cleanup()
        del console_handler
        canvas_log.close()
        control_log.close()
        tunnel_log.close()


if __name__ == "__main__":
    raise SystemExit(main())
