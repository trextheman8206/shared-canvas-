"""TritMind's own model: llama.cpp's ``llama-server`` running on this computer.

    brain = local_brain(data_dir)          # finds the engine and a model; nothing starts yet
    brain.chat([Message.user("hi")])       # the first message starts the model (a few seconds), later ones reuse it

* **The engine.** Shared Canvas downloads llama.cpp (``%LOCALAPPDATA%\\SharedCanvas\\runtime\\b<build>\\cuda``). TritMind
  runs its *own copy* of that folder, made on first use in ``TritMind\\runtime``: before loading a model, Shared Canvas
  stops any stray copy of its own runner (matched by file path), which would otherwise include TritMind's.
* **The model.** A GGUF file already on this computer (Shared Canvas's or LM Studio's model folders): the first of
  ``PREFERRED_MODELS`` that is found, or the file named by the ``local_model`` setting / ``TRITMIND_LOCAL_MODEL``.
* **Safety and memory.** It listens on 127.0.0.1 only, behind a random key, with no web page. ``--fit`` fits it into
  whatever graphics memory is free. It stops after ``idle_minutes`` without use (freeing the graphics card for Shared
  Canvas's own models) and starts again when needed. On Windows it sits in a job object that ends it when TritMind's
  process ends, even after a crash, so it never keeps holding the graphics card on its own.
"""
from __future__ import annotations

import atexit
import contextlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterator

from ..log import LogFn, ensure_log
from .base import BrainError
from .openai_compat import OpenAICompatBrain

TRITMIND_ROOT = Path(__file__).resolve().parents[2]  # the TritMind folder: its copy of the engine lives in runtime\
SC_DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SharedCanvas"
MODEL_FOLDERS = [SC_DATA / "models", Path.home() / ".lmstudio" / "models", Path.home() / "SharedCanvasData" / "models"]
# The first one found is used. Measured as TritMind's brain on an RTX 3050 6 GB laptop (2026-11-25): TwIL-LM3 answered
# all four checks (chat, tool call, thinking, correct Python) at ~40 tokens/s, ready in 8 s; Qwen3.5-4B Q6_K also passed
# but at ~13 tokens/s, ready in 20 s.
PREFERRED_MODELS = ["TwIL-LM3-Q4_K_M.gguf", "Qwen3.5-4B-Q6_K.gguf", "Qwen3.5-4B-UD-Q4_K_XL.gguf", "Qwen3.5-4B-Q4_K_M.gguf"]
CONTEXT = 24576  # Shared Canvas's own local models get 16,384 for the same chats and tools; TritMind adds its skills
MIN_CONTEXT = 8192
THINKING_BUDGET = 1536  # thinking tokens before the model is told to answer (Qwen-style models otherwise think at length)
IDLE_MINUTES = 10.0
START_SECONDS = 300.0


# --------------------------------------------------------------------------- finding the engine and a model
def find_runtime_source(root: Path | None = None) -> Path | None:
    """Shared Canvas's newest stock llama.cpp build (CUDA first, then Vulkan/CPU): the folder holding llama-server.exe."""
    root = Path(root or SC_DATA / "runtime")
    exe_name = "llama-server.exe" if os.name == "nt" else "llama-server"
    builds = []
    for folder in root.glob("b*") if root.is_dir() else []:
        match = re.fullmatch(r"b(\d+)", folder.name)  # "prism-..." builds are special-purpose (1-bit Bonsai): skipped
        if match:
            builds.append((int(match.group(1)), folder))
    for _, build in sorted(builds, reverse=True):
        for variant in ("cuda", "vulkan", "cpu"):
            if (build / variant / exe_name).is_file():
                return build / variant
    return None


def ensure_runtime(dest_root: Path, source: Path | None = None, log: LogFn | None = None) -> Path:
    """TritMind's own copy of the engine (made once, ~0.8 GB), so Shared Canvas never mistakes it for its own runner."""
    log = ensure_log(log)
    source = source or find_runtime_source()
    if source is None:
        raise BrainError("TritMind couldn't find llama.cpp. Open Shared Canvas once and load any local model there "
                         "(it downloads the engine), then try again.")
    exe_name = "llama-server.exe" if os.name == "nt" else "llama-server"
    dest = Path(dest_root) / f"llama-{source.parent.name}-{source.name}"
    done = dest / ".complete"
    if done.is_file() and (dest / exe_name).is_file():
        return dest / exe_name
    log("brain", f"copying llama.cpp ({source.parent.name}, {source.name}) for TritMind's own model - first time only", "info")
    temp = dest.with_name(dest.name + f".partial-{os.getpid()}")
    shutil.rmtree(temp, ignore_errors=True)
    shutil.copytree(source, temp)
    shutil.rmtree(dest, ignore_errors=True)
    os.replace(temp, dest)
    done.write_text(json.dumps({"from": str(source), "copied": time.strftime("%Y-%m-%d %H:%M:%S")}), "utf-8")
    return dest / exe_name


def find_model(choice: str | None = None, folders: list[Path] | None = None) -> Path | None:
    """A model file: ``choice`` (a path, or a file name to look for), else the first of PREFERRED_MODELS found."""
    folders = [Path(f) for f in (folders or MODEL_FOLDERS)]
    if choice:
        path = Path(choice).expanduser()
        if path.is_file():
            return path
        names = [path.name]
    else:
        names = PREFERRED_MODELS
    found: dict[str, Path] = {}
    for folder in folders:
        if folder.is_dir():
            for file in folder.rglob("*.gguf"):
                if file.name in names and "mmproj" not in file.name.lower():
                    found.setdefault(file.name, file)
    return next((found[n] for n in names if n in found), None)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


# --------------------------------------------------------------------------- ending the engine with TritMind (Windows)
class _KillOnCloseJob:
    """A Windows job object: every process in it is ended when the last handle to the job closes, i.e. when this process
    ends for any reason. Elsewhere it does nothing (the server is stopped at exit instead)."""

    def __init__(self) -> None:
        self.handle = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                         "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            return
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):  # extended limits
            return
        self.handle, self._k32 = handle, k32

    def add(self, proc: subprocess.Popen) -> bool:
        if not self.handle:
            return False
        return bool(self._k32.AssignProcessToJobObject(self.handle, int(proc._handle)))  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- the server
class LlamaServer:
    """One llama-server for TritMind: started on demand, reused while in use, stopped when idle or when TritMind ends."""

    def __init__(self, command: list[str], model: Path, data_dir: str, *, context: int = CONTEXT,
                 idle_minutes: float = IDLE_MINUTES, start_seconds: float = START_SECONDS, log: LogFn | None = None):
        self.command = [str(c) for c in command]  # the engine (tests pass a stand-in)
        self.model = Path(model)
        self.context = int(context)
        self.idle_seconds = float(idle_minutes) * 60
        self.start_seconds = float(start_seconds)
        self.log = ensure_log(log)
        self.key = secrets.token_urlsafe(24)
        self.port = 0
        self.proc: subprocess.Popen | None = None
        self.log_path = Path(data_dir) / "tritmind-model.log"
        self.starts = 0
        self._lock = threading.RLock()
        self._busy = 0
        self._last_used = 0.0
        self._job = _KillOnCloseJob()
        self._closed = False
        threading.Thread(target=self._idle_watch, name="tritmind-model-idle", daemon=True).start()
        atexit.register(self.stop)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def args(self) -> list[str]:
        return [*self.command, "-m", str(self.model), "--host", "127.0.0.1", "--port", str(self.port), "--api-key", self.key,
                "--no-webui", "--alias", "tritmind", "-c", str(self.context), "--fit", "on", "--fit-ctx", str(MIN_CONTEXT),
                "-np", "1", "--jinja", "--reasoning-budget", str(THINKING_BUDGET),
                "--reasoning-budget-message", "Okay, time to give the answer."]

    @contextlib.contextmanager
    def in_use(self) -> Iterator[str]:
        """Have the server running for one request (started if needed) and keep it from being stopped meanwhile."""
        with self._lock:
            if self._closed:
                raise BrainError("TritMind's own model has been shut down.")
            if not self.alive():
                self._start()
            self._busy += 1
            self._last_used = time.monotonic()
        try:
            yield self.url
        finally:
            with self._lock:
                self._busy -= 1
                self._last_used = time.monotonic()

    def _start(self) -> None:
        self._stop_locked()
        self.port = _free_port()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log("brain", f"starting its own model ({self.model.stem}) - the first answer takes a little longer", "info")
        started = time.monotonic()
        with open(self.log_path, "w", encoding="utf-8", errors="replace") as out:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            cwd = os.path.dirname(self.command[-1]) if self.command[-1].lower().endswith(".exe") else None
            self.proc = subprocess.Popen(self.args(), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         cwd=cwd, creationflags=flags)
        self._job.add(self.proc)
        self.starts += 1
        while time.monotonic() - started < self.start_seconds:
            if self.proc.poll() is not None:
                tail = self._log_tail()
                self.proc = None
                raise BrainError(f"TritMind's own model didn't start ({self.model.name}). Last lines of "
                                 f"{self.log_path.name}:\n{tail}")
            if self._healthy():
                self.log("brain", f"its own model is ready in {time.monotonic() - started:.0f}s", "success")
                return
            time.sleep(0.25)
        tail = self._log_tail()
        self._stop_locked()
        raise BrainError(f"TritMind's own model took over {self.start_seconds:.0f}s to start. Last lines of {self.log_path.name}:\n{tail}")

    def _healthy(self) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=2) as resp:  # noqa: S310 - local
                return resp.status == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def _log_tail(self, lines: int = 12) -> str:
        try:
            text = self.log_path.read_text("utf-8", errors="replace").strip().splitlines()
        except OSError:
            return "(no log)"
        return "\n".join(text[-lines:]) or "(empty log)"

    def _stop_locked(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(5)

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop_locked()

    def _idle_watch(self) -> None:
        while not self._closed:
            time.sleep(max(0.05, min(30.0, self.idle_seconds / 4)))
            with self._lock:
                if self.alive() and not self._busy and time.monotonic() - self._last_used > self.idle_seconds:
                    self.log("brain", "its own model was idle - unloaded it to free the graphics card", "info")
                    self._stop_locked()


# --------------------------------------------------------------------------- the brain
class LocalLlamaBrain(OpenAICompatBrain):
    """An OpenAI-compatible brain whose server is TritMind's own llama-server, started when a message needs it."""

    def __init__(self, server: LlamaServer, *, max_tokens: int = 4096, temperature: float = 0.6, log: LogFn | None = None):
        super().__init__(base_url="http://127.0.0.1:0/v1", model="tritmind", api_key=server.key, max_tokens=max_tokens,
                         temperature=temperature, timeout=600, native_tools=True, vision=False, log=log)
        self.server = server
        self.supports_parallel = False  # one graphics card, one slot
        self.name = f"its own model ({server.model.stem})"
        self.reasoning_budget = 1536

    def chat(self, messages, tools=None, **kwargs):
        with self.server.in_use() as url:
            self.base_url = url.rstrip("/")
            return super().chat(messages, tools, **kwargs)

    def list_models(self) -> list[str]:
        with self.server.in_use() as url:
            self.base_url = url.rstrip("/")
            return super().list_models()


def local_brain(data_dir: str, *, model: str | None = None, runtime_root: str | Path | None = None,
                context: int = CONTEXT, idle_minutes: float = IDLE_MINUTES, log: LogFn | None = None) -> LocalLlamaBrain:
    """TritMind's own model, ready to start on first use. Raises BrainError (with what to do) if it can't be set up."""
    path = find_model(model)
    if path is None:
        wanted = model or " or ".join(PREFERRED_MODELS[:2])
        raise BrainError(f"TritMind couldn't find its model file ({wanted}). Download Qwen3.5-4B with Shared Canvas's Models "
                         "button (or LM Studio), or set TRITMIND_LOCAL_MODEL to a .gguf file.")
    exe = ensure_runtime(Path(runtime_root or TRITMIND_ROOT / "runtime"), log=log)  # one copy, whatever the data folder
    server = LlamaServer([str(exe)], path, data_dir, context=context, idle_minutes=idle_minutes, log=log)
    return LocalLlamaBrain(server, log=log)
