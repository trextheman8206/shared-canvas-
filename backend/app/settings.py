"""App settings the human changes in the Settings panel (stored in data/settings.json)."""
from __future__ import annotations

import json
import os
import shlex
import re
import threading
from pathlib import Path

from .usage import DEFAULT_LIMITS, clean_limits

BORDER_STYLES = {
    "aurora": "Aurora — flowing cyan, blue, violet and pink",
    "neon": "Neon pulse — one bright magenta glow that breathes",
    "ocean": "Ocean — calm teal and deep-blue waves",
    "ember": "Ember — warm orange and red flicker",
    "matrix": "Matrix — falling green 1s and 0s",
    "techno": "Techno — circuits with racing pulses",
}
SPEEDS = {"normal": "Normal — easy to follow", "fast": "Fast — shorter pauses and quicker mouse moves"}
THINKING_MODES = {
    "off": "Off — act directly",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "extra": "Extra",
    "max": "Max",
}

from .shortcuts import DEFAULTS as SHORTCUT_DEFAULTS, clean as clean_shortcuts  # noqa: E402

DEFAULTS = {
    "speed": "normal",
    "thinking": "medium",
    "border": "aurora",
    "voice_keys": True,      # hold Ctrl+V to talk to the AI, Ctrl+C to type by voice, Ctrl+N for notes
    "noise_filter": True,    # takes background noise out of what the microphone hears
    "voice_only_me": True,   # once it knows your voice, ignores other people talking near you
    "keep_running": True,    # closing the window leaves your voice keys and notes working
    "voice_pill": True,      # the little voice box stays on screen, ready for hovering
    "away_notes": True,      # away from Shared Canvas: a note in the corner when the AI finishes or asks, answerable there
    "voice_color": "#22d3ee",
    "voice_box_at": None,    # where you dragged it
    "character": "hologram", # who shows up for Ctrl+V: hologram, fox, or bars for just the voice box
    "character_look": {},    # size, colors and clothes: see holo3d.clean_look
    "max_elements": 50,      # elements listed to the model per screenshot (fewer = faster local models)
    "mcp_servers": [],       # [{"name", "command", "args": [...], "env": {...}, "enabled": true}]
    "favorite_tools": [],    # starred in the tool list
    "hidden_tools": [],      # built-in ones you removed from the list (they can come back)
    "wake_words": False,     # "Hey Loona" / "Hi Nova" / "What's up, <agent>" starts a voice call with that agent
    "stay_on": False,        # keep the laptop awake as a server, even with the window closed and the lid down
    "apps_off": [],          # which of Blender, Godot and Obsidian the AI isn't to connect to
    "shared_mcp": [],        # names of the host's MCP servers that phone users may use too
    "app_access": [],        # which of Blender, Godot and Obsidian the host lets users into
    "users_can_add_mcp": None,  # None = yes on a home network, no once a public address is set up
    "capture_hotkey": True,  # Ctrl+S opens the arrow tool
    "auto_compact": True,    # when a chat nearly fills the model's memory, compress it, leaving the AI a handoff note
    "shortcuts": dict(SHORTCUT_DEFAULTS),
    "claude_budget": dict(DEFAULT_LIMITS),
}


class Settings:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.data = dict(DEFAULTS)
        if path.exists():
            try:
                self.data.update(json.loads(path.read_text("utf-8")))
            except (OSError, json.JSONDecodeError):
                pass

    def get(self, key: str):
        return self.data.get(key, DEFAULTS.get(key))

    def update(self, changes: dict) -> dict:
        """Apply validated changes and save; raises ValueError for bad values."""
        clean = {}
        for key, value in changes.items():
            if key == "speed":
                if value not in SPEEDS:
                    raise ValueError(f"speed must be one of {', '.join(SPEEDS)}")
            elif key == "thinking":
                if value not in THINKING_MODES:
                    raise ValueError(f"thinking must be one of {', '.join(THINKING_MODES)}")
            elif key == "border":
                if value not in BORDER_STYLES:
                    raise ValueError(f"border must be one of {', '.join(BORDER_STYLES)}")
            elif key in ("voice_keys", "keep_running", "noise_filter", "voice_only_me", "voice_pill", "capture_hotkey", "users_can_add_mcp", "away_notes", "auto_compact"):
                value = bool(value)
            elif key == "shortcuts":
                value = clean_shortcuts(value)
            elif key == "voice_color":
                if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(value)):
                    raise ValueError("That isn't a color")
            elif key == "voice_box_at":
                value = [int(value[0]), int(value[1])] if value else None
            elif key == "character":
                if value not in ("hologram", "fox", "bars"):
                    raise ValueError("Pick the hologram, the fox or the bars")
            elif key == "character_look":
                from .holo3d import clean_look
                value = clean_look(value)
            elif key == "app_access":
                value = [str(name)[:40] for name in value]
            elif key in ("favorite_tools", "hidden_tools"):
                value = list(dict.fromkeys(str(v)[:120] for v in value))[:500]
            elif key in ("stay_on", "wake_words", "quick_keys", "clipboard_history", "rust_harness_offered", "coding_harness"):
                value = bool(value)
            elif key == "apps_off":
                value = [str(name) for name in value if str(name) in ("Blender", "Godot", "Obsidian")]
            elif key == "shared_mcp":
                value = [str(name)[:40] for name in value]
            elif key == "claude_budget":
                value = clean_limits(value)
            elif key == "max_elements":
                value = max(15, min(150, int(value)))
            elif key == "mcp_servers":
                value = [_clean_server(s) for s in value]
            else:
                raise ValueError(f"unknown setting {key!r}")
            clean[key] = value
        with self._lock:
            self.data.update(clean)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2), "utf-8")
        return self.describe()

    def describe(self) -> dict:
        return {**self.data, "border_styles": BORDER_STYLES, "speeds": SPEEDS,
                "thinking_modes": THINKING_MODES}


def _clean_server(s: dict) -> dict:
    name = str(s.get("name", "")).strip()
    command = str(s.get("command", "")).strip()
    if not name or not command:
        raise ValueError("each MCP server needs a name and a command")
    if not all(c.isalnum() or c in "-_" for c in name):
        raise ValueError("MCP server names may only use letters, numbers, - and _")
    args = s.get("args") or []
    if isinstance(args, str):
        text = args.strip()
        if text.startswith("["):
            args = json.loads(text)
        elif os.name == "nt":
            import ctypes
            count = ctypes.c_int()
            parse = ctypes.windll.shell32.CommandLineToArgvW
            parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
            parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
            parsed = parse("mcp " + text, ctypes.byref(count))
            if not parsed:
                raise ValueError("Couldn't read those MCP arguments")
            try:
                args = [parsed[i] for i in range(1, count.value)]
            finally:
                ctypes.windll.kernel32.LocalFree(ctypes.cast(parsed, ctypes.c_void_p))
        else:
            args = shlex.split(text)
    if not isinstance(args, list) or len(args) > 128:
        raise ValueError("MCP arguments must be a list of at most 128 values")
    env = s.get("env") or {}
    when = str(s.get("when") or "").strip()[:500]  # only listed when a message is about it, so small local models aren't slowed by every tool
    if when:
        try:
            re.compile(when)
        except re.error as e:
            raise ValueError(f"The MCP server's 'when' isn't a valid pattern: {e}") from e
    return {"name": name[:40], "command": command, "args": [str(a) for a in args],
            "env": {str(k): str(v) for k, v in env.items()}, "enabled": s.get("enabled", True) is not False,
            **({"when": when} if when else {})}
