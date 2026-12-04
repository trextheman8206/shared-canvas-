"""The head and eye mouse, from the app's side: setting it up once, starting and stopping it, and its settings.

It runs in a small Python of its own (MediaPipe needs Python 3.10–3.12; the app's own is newer), set up the first time
with one button: about 800 MB (measured 766 MB, 2.5 minutes). Only on this laptop, for whoever is sitting at it.
"""
from __future__ import annotations

import asyncio
import json
import math
import subprocess
import sys
import time
from pathlib import Path

import httpx

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
PACKAGES = ["mediapipe==0.10.21"]  # pinned: Google's face tracker (Apache 2.0), with OpenCV for the camera
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
SETTING_KEYS = {"mode": ("eyes", "head"), "click": ("blink", "dwell", "mouth", "none")}
NUMBERS = {"speed": (0.3, 3.0), "dwell_ms": (400, 3000), "smoothing": (0.0, 1.0), "camera": (0, 5), "scroll_speed": (0.2, 4.0), "blink_min": (0.12, 0.9)}
SWITCHES = ("right_click", "head_scroll")


def clean_settings(found: dict) -> dict:
    out = {}
    for key, allowed in SETTING_KEYS.items():
        if found.get(key) in allowed:
            out[key] = found[key]
    for key, (low, high) in NUMBERS.items():
        if key in found:
            try:
                value = float(found[key])
            except (TypeError, ValueError):
                continue
            out[key] = int(min(high, max(low, value))) if key in ("dwell_ms", "camera") else round(min(high, max(low, value)), 2)
    for key in SWITCHES:
        if key in found:
            out[key] = bool(found[key])
    cal = found.get("calibration")  # what the 9-dot calibration learned: two rows of numbers, or None to start over
    if cal is None and "calibration" in found:
        out["calibration"] = None
    elif (isinstance(cal, list) and len(cal) == 2 and all(isinstance(r, list) and len(r) == 6 for r in cal)
          and all(isinstance(v, (int, float)) and math.isfinite(v) for r in cal for v in r)):
        out["calibration"] = [[float(v) for v in r] for r in cal]
    return out


class FaceMouse:
    """root: its folder. maker(): the command for a Python 3.10–3.12 (training.Trainer.worker_python)."""

    def __init__(self, root: Path, maker) -> None:
        self.root = root
        self.maker = maker
        self.proc: subprocess.Popen | None = None
        self.state: dict = {"stage": "off"}
        self.setup_state: dict = {"working": False, "step": "", "error": ""}
        self._reader: asyncio.Task | None = None
        self.clicks = 0

    @property
    def python(self) -> Path:
        return self.root / "env" / "Scripts" / "python.exe"

    @property
    def model(self) -> Path:
        return self.root / "face_landmarker.task"

    def ready(self) -> bool:
        return self.python.exists() and self.model.exists() and (self.root / "env" / "Lib" / "site-packages" / "mediapipe").exists()

    def settings(self) -> dict:
        try:
            return clean_settings(json.loads((self.root / "settings.json").read_text("utf-8")))
        except (OSError, ValueError):
            return {}

    def _store(self, changes: dict) -> dict:
        merged = {**self.settings(), **clean_settings(changes)}
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "settings.json").write_text(json.dumps(merged), "utf-8")
        return merged

    def save_settings(self, changes: dict) -> dict:
        merged = self._store(changes)
        self.send({"set": merged})
        return merged

    def running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def describe(self) -> dict:
        return {"ready": self.ready(), "running": self.running(), "state": self.state, "setup": self.setup_state,
                "settings": self.settings(), "clicks": self.clicks}

    # -- the one-time setup -----------------------------------------------------------------------
    async def setup(self) -> None:
        if self.setup_state["working"]:
            return
        self.setup_state = {"working": True, "step": "Starting", "error": ""}
        try:
            if not self.python.exists():
                maker = await asyncio.to_thread(self.maker)
                if not maker:
                    raise RuntimeError("This needs Python 3.10, 3.11 or 3.12 installed (from python.org).")
                self.root.mkdir(parents=True, exist_ok=True)
                self.setup_state["step"] = "Making a place for the face tracker"
                await self._run([*maker, "-m", "venv", str(self.root / "env")])
            self.setup_state["step"] = "Getting the face tracker (about 800 MB)"
            await self._run([str(self.python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *PACKAGES])
            if not self.model.exists():
                self.setup_state["step"] = "Getting the face model (4 MB)"
                part = self.model.with_suffix(".part")
                async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
                    r = await client.get(MODEL_URL)
                    r.raise_for_status()
                part.write_bytes(r.content)
                part.replace(self.model)
            self.setup_state = {"working": False, "step": "Ready", "error": ""}
        except Exception as e:
            self.setup_state = {"working": False, "step": "", "error": str(e)[:300]}

    @staticmethod
    async def _run(command: list[str]) -> None:
        proc = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, creationflags=NO_WINDOW)
        out, _ = await proc.communicate()
        if proc.returncode:
            raise RuntimeError((out or b"").decode("utf-8", "replace").strip().splitlines()[-1][:300] if out else "setup failed")

    # -- running it ---------------------------------------------------------------------------------
    async def start(self) -> None:
        if self.running():
            return
        if not self.ready():
            raise ValueError("Set it up first: press Set up.")
        here = Path(__file__).parent
        self.proc = subprocess.Popen([str(self.python), "-I", str(here / "face_mouse_worker.py"), "--model", str(self.model),
                                      "--settings", json.dumps(self.settings())],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                     creationflags=NO_WINDOW, bufsize=1)
        self.state = {"stage": "starting", "at": time.time()}
        self._reader = asyncio.create_task(asyncio.to_thread(self._read, self.proc))

    def _read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            try:
                found = json.loads(line)
            except ValueError:
                continue
            if found.get("stage") == "click":
                self.clicks += 1
            elif found.get("stage") == "calibrated":  # kept, so it doesn't need doing again next time
                self._store({"calibration": found.get("calibration")})
                self.state = {"stage": "calibrated", "at": time.time()}
            else:
                self.state = {**found, "at": time.time()}
        if self.state.get("stage") != "error":
            self.state = {"stage": "off"}

    def send(self, command) -> None:
        if self.running():
            try:
                self.proc.stdin.write((json.dumps(command) if isinstance(command, dict) else command) + "\n")
                self.proc.stdin.flush()
            except OSError:
                pass

    def stop(self) -> None:
        if self.running():
            self.send("stop")
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        self.state = {"stage": "off"}
