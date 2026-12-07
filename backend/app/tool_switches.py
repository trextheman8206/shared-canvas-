"""Which kinds of tool the AI may use: switched by the person only (Settings → AI tools), never by any AI.

The switches apply to every agent and every model, local or not, on top of each agent's own blocked tools. The AI
can't reach them: they aren't a tool, the settings address refuses the app's own internal calls (which is how the
AI's helper programs talk to the app), and it refuses changes while the AI is driving the computer, so it can't click
them either. One honest limit: an AI that is allowed to run arbitrary programs on this computer could edit files
directly; keep the 'code' and 'apps' switches off if that matters.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

GROUPS: dict[str, tuple[str, str]] = {
    "3d": ("3D coding tools", "check three.js against r128, render and measure scenes, tested 3D building blocks"),
    "code": ("Coding tools", "run and test code, look up snippets"),
    "canvas": ("Canvas and Code editor", "change the open canvas tool, write and repair code in Code"),
    "web": ("Web", "search the web and read pages"),
    "making": ("Making media", "pictures, video, speech and apps"),
    "files": ("Files", "your files"),
    "memory": ("Memory", "save things to remember"),
    "apps": ("Apps and connectors", "MCP connectors and controlling apps"),
    "apis": ("APIs", "your API connections"),
    "devices": ("Devices", "your phone and other devices"),
    "notes": ("Voice notes", "search your notes"),
}


class ToolSwitches:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._cache: tuple[float, frozenset[str]] | None = None

    def off(self) -> frozenset[str]:
        """The groups the AI may not use right now (re-read when the file changes)."""
        try:
            stamp = self.path.stat().st_mtime
        except OSError:
            return frozenset()
        if self._cache and self._cache[0] == stamp:
            return self._cache[1]
        try:
            data = json.loads(self.path.read_text("utf-8"))
            off = frozenset(g for g in data.get("off", []) if g in GROUPS)
        except (OSError, ValueError, AttributeError):
            # A damaged file turns nothing back on by itself: keep what was known, else everything stays as set.
            off = self._cache[1] if self._cache else frozenset()
        self._cache = (stamp, off)
        return off

    def state(self) -> list[dict]:
        off = self.off()
        return [{"id": g, "label": label, "about": about, "on": g not in off} for g, (label, about) in GROUPS.items()]

    def set(self, group: str, on: bool) -> list[dict]:
        if group not in GROUPS:
            raise KeyError(group)
        with self._lock:
            off = set(self.off())
            (off.discard if on else off.add)(group)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"off": sorted(off), "changed_at": time.time()}, indent=1), "utf-8")
            tmp.replace(self.path)
            self._cache = None
        return self.state()


# The app's own copy, next to its other settings (backend/data).
switches = ToolSwitches(Path(__file__).resolve().parents[1] / "data" / "tool_switches.json")
