"""Each person's own choices: thinking level, the planning step, and their app background."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .chats import owner_key

COLOR = re.compile(r"#[0-9a-fA-F]{6}")
THINKING = {"off", "low", "medium", "high", "extra", "max"}
BACKGROUND_TYPES = {"default", "black", "white", "gradient", "image"}
GRADIENT_SHAPES = {"linear", "radial", "conic"}
DEFAULTS = {"thinking": "medium", "plan": False, "background": {"type": "default"}, "temp_unit": "C", "compute": "", "accent": "", "mode": "system", "headless": False, "steps": 0, "auto_plan": False, "low_memory": False, "compress": True, "compress_chat": True, "compress_prompt": False, "model": None, "helpers": [], "roles": {}, "agent": None}
COMPUTE = re.compile(r"[a-f0-9]{12}::[^\n]{1,300}")


def clean_background(value: dict) -> dict:
    if not isinstance(value, dict) or value.get("type") not in BACKGROUND_TYPES:
        raise ValueError("unknown background type")
    kind = value["type"]
    if kind == "gradient":
        stops = []
        for stop in (value.get("stops") or [])[:8]:
            if not COLOR.fullmatch(str(stop.get("color", ""))):
                raise ValueError("gradient colors must look like #336699")
            stops.append({"color": stop["color"], "at": max(0, min(100, float(stop.get("at", 0))))})
        if len(stops) < 2:
            raise ValueError("a gradient needs at least two colors")
        shape = value.get("shape", "linear")
        if shape not in GRADIENT_SHAPES:
            raise ValueError("unknown gradient shape")
        return {"type": kind, "shape": shape, "angle": float(value.get("angle", 135)) % 360,
                "stops": sorted(stops, key=lambda s: s["at"])}
    if kind == "image":
        asset = str(value.get("asset", ""))
        if not re.fullmatch(r"[a-f0-9]{12}", asset):
            raise ValueError("pick an image for the background")
        return {"type": kind, "asset": asset, "opacity": max(0, min(100, float(value.get("opacity", 100)))),
                "blur": max(0, min(40, float(value.get("blur", 0))))}
    return {"type": kind}


class Prefs:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, actor: str | None) -> Path:
        return self.root / owner_key(actor) / "prefs.json"

    def get(self, actor: str | None) -> dict:
        data = dict(DEFAULTS)
        try:
            data.update(json.loads(self._path(actor).read_text("utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
        data["auto_plan"] = False  # older clients may still read this retired preference
        picture = self.avatar_path(actor)
        data["avatar"] = int(picture.stat().st_mtime) if picture.exists() else 0  # also what makes browsers refetch it
        return data

    def avatar_path(self, actor: str | None) -> Path:
        return self._path(actor).with_name("avatar")

    def update(self, actor: str | None, changes: dict) -> dict:
        data = self.get(actor)
        data.pop("avatar", None)
        for key, value in changes.items():
            if key == "thinking":
                if value not in THINKING:
                    raise ValueError("unknown thinking level")
            elif key == "plan":
                value = bool(value)
            elif key == "background":
                value = clean_background(value)
            elif key == "accent":
                value = str(value or "")
                if value and not COLOR.fullmatch(value):
                    raise ValueError("colors must look like #336699")
            elif key == "mode":
                if value not in ("system", "dark", "light"):
                    raise ValueError("unknown mode")
            elif key == "model":
                value = {"provider": str(value["provider"])[:80], "model": str(value["model"])[:300]} if value else None
            elif key == "helpers":  # the Helpers menu: which AIs help, repeats allowed; empty lets the AI choose
                from .teamwork import clean_helpers
                value = clean_helpers(value)
            elif key == "roles":  # who does what: for each kind of work, AIs in the order to try them
                from .teamwork import clean_roles
                value = clean_roles(value)
            elif key == "agent":  # who answers them: a host agent's id, "own:<id>", "" for none, None for the host's active one
                value = None if value is None else str(value)[:50]
                if value and not re.fullmatch(r"(own:)?[A-Za-z0-9_-]{1,40}", value):
                    raise ValueError("unknown agent")
            elif key == "auto_plan":
                value = False
            elif key in ("headless", "low_memory", "compress", "compress_chat", "compress_prompt"):
                value = bool(value)
            elif key == "steps":
                value = max(0, min(1000, int(value or 0)))
            elif key == "temp_unit":
                if value not in ("C", "F"):
                    raise ValueError("use C or F")
            elif key == "compute":
                value = str(value or "")
                if value and not COMPUTE.fullmatch(value):
                    raise ValueError("unknown device")
            else:
                raise ValueError(f"unknown preference {key!r}")
            data[key] = value
        path = self._path(actor)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), "utf-8")
        return self.get(actor)
