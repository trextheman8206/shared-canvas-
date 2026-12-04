"""Automations: "when this happens, do that". When a new file lands in Downloads, a program opens, the battery runs low,
you come back to the laptop, the laptop starts, or a smart-home device changes, the AI gets your instruction (with what
happened) as if you'd typed it then. Scheduled prompts are the "at this time" kind; these are the "when this happens" kind.

Checking is cheap: a look every few seconds at only what some automation is waiting for (a folder's names, the program
list, the battery, how long since the last key press). Nothing is watched when nothing is waiting for it.
Whatever an automation does still asks for your OK where the AI would ask anyway.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

TRIGGERS = {
    "file_added": "a new file appears in a folder",
    "app_opened": "a program opens",
    "battery_low": "the battery drops below a level",
    "plugged_in": "the charger is plugged in",
    "unplugged": "the charger is unplugged",
    "back_at_laptop": "you come back after being away",
    "laptop_starts": "the laptop (Shared Canvas) starts",
    "home_change": "a smart-home device changes",
}
MAX = 50
COOLDOWN = 60  # seconds: one automation runs at most once a minute, so a burst of files is one run, not fifty
MAX_FILES_TOLD = 10
SKIP_FILES = re.compile(r"(\.(crdownload|part|partial|tmp|download|opdownload)|~\$.*|desktop\.ini|thumbs\.db)$", re.I)

TOOL = {"name": "automation", "description": "Set up \"when this happens, do that\": when a new file appears in a folder (Downloads, Desktop, "
        "Documents, Pictures or a path), a program opens, the battery drops below a %, the charger is plugged in or unplugged, the person "
        "comes back after being away N minutes, the laptop starts, or a smart-home device changes state. Then you get the prompt, with what "
        "happened. Also lists or removes them. Write the prompt as the instruction you'll get then.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["add", "list", "remove"]},
            "when": {"type": "string", "enum": sorted(TRIGGERS)},
            "what": {"type": "string", "description": "file_added: the folder. app_opened: the program, e.g. spotify. battery_low: the %. "
                     "back_at_laptop: minutes away. home_change: the device name, then optionally ' = state' (e.g. 'Front door = open')"},
            "prompt": {"type": "string", "description": "What to do then, e.g. Sort this file into the right folder"},
            "agent": {"type": "string"}, "id": {"type": "string", "description": "For remove: the id from list"}}, "required": ["action"]}}
WORDS = re.compile(r"\b(automat\w*|whenever|when ?ever|every ?time|each time|as soon as|when (a|an|i|my|the|someone|something)\b|"
                   r"if (a|an|my|the) .{0,30}\b(opens?|appears?|arrives?|drops?|gets?|lands?|changes?|starts?))", re.I)


def describe(item: dict) -> str:
    what = item.get("what") or ""
    return {"file_added": f"When a new file appears in {what}", "app_opened": f"When {what} opens",
            "battery_low": f"When the battery drops below {what}%", "plugged_in": "When the charger is plugged in",
            "unplugged": "When the charger is unplugged", "back_at_laptop": f"When you come back after {what} minutes away",
            "laptop_starts": "When the laptop starts", "home_change": f"When {what} changes"}.get(item.get("when"), item.get("when", ""))


class Automations:
    def __init__(self, path: Path, folders: dict[str, str] | None = None) -> None:
        self.path = Path(path)
        self.folders = {k.lower(): v for k, v in (folders or {}).items()}  # "downloads" -> its real place
        self._lock = threading.Lock()
        self.items: list[dict] = []
        self._seen: dict = {}  # what each kind looked like last time: the baseline nothing fires on
        try:
            self.items = [i for i in json.loads(self.path.read_text("utf-8")) if isinstance(i, dict) and i.get("id")]
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1), "utf-8")
        tmp.replace(self.path)

    def list(self) -> list[dict]:
        with self._lock:
            return [dict(i, says=describe(i)) for i in self.items]

    def folder(self, what: str) -> str:
        what = what.strip().strip('"')
        path = self.folders.get(what.lower().removeprefix("my ").removesuffix(" folder").strip(), what)
        if not Path(path).is_dir():
            raise ValueError(f"There's no folder “{what}”. Say Downloads, Desktop, Documents, Pictures, or a full path.")
        return str(Path(path))

    def add(self, when: str, what: str, prompt: str, agent: str | None = None) -> dict:
        prompt = " ".join(str(prompt or "").split())[:2000]
        what = " ".join(str(what or "").split())[:200]
        if when not in TRIGGERS:
            raise ValueError("When what? One of: " + ", ".join(f"{k} ({v})" for k, v in TRIGGERS.items()))
        if not prompt:
            raise ValueError("What should the AI do then?")
        if when == "file_added":
            what = self.folder(what or "downloads")
        elif when == "app_opened":
            what = what.lower().removesuffix(".exe").strip()
            if not what:
                raise ValueError("Which program? e.g. spotify, steam, chrome")
        elif when in ("battery_low", "back_at_laptop"):
            try:
                number = int(re.sub(r"[^\d]", "", what) or (20 if when == "battery_low" else 15))
            except ValueError:
                number = 20
            what = str(max(1, min(99 if when == "battery_low" else 24 * 60, number)))
        elif when == "home_change" and not what:
            raise ValueError("Which device? e.g. Front door, or Front door = open")
        item = {"id": uuid.uuid4().hex[:10], "when": when, "what": what, "prompt": prompt, "agent": agent or None,
                "enabled": True, "created": time.time(), "last_run": None, "runs": 0}
        with self._lock:
            if len(self.items) >= MAX:
                raise ValueError(f"That's {MAX} automations already. Remove some first.")
            self.items.append(item)
            self._save()
        return dict(item, says=describe(item))

    def remove(self, item_id: str) -> bool:
        with self._lock:
            before = len(self.items)
            self.items = [i for i in self.items if i["id"] != item_id]
            if len(self.items) != before:
                self._save()
            return len(self.items) != before

    def set_enabled(self, item_id: str, on: bool) -> dict | None:
        with self._lock:
            for i in self.items:
                if i["id"] == item_id:
                    i["enabled"] = bool(on)
                    self._save()
                    return dict(i, says=describe(i))
        return None

    def ran(self, item_id: str, now: float | None = None) -> None:
        with self._lock:
            for i in self.items:
                if i["id"] == item_id:
                    i["last_run"], i["runs"] = now or time.time(), i.get("runs", 0) + 1
                    self._save()
                    return

    # -- what to look at, and what happened ----------------------------------------------------------------------
    def wanted(self) -> dict:
        """Only what some switched-on automation waits for: {'folders': {...}, 'processes': bool, 'battery': bool, 'idle': bool, 'home': bool}."""
        with self._lock:
            on = [i for i in self.items if i.get("enabled")]
        return {"folders": {i["what"] for i in on if i["when"] == "file_added"},
                "processes": any(i["when"] == "app_opened" for i in on),
                "battery": any(i["when"] in ("battery_low", "plugged_in", "unplugged") for i in on),
                "idle": any(i["when"] == "back_at_laptop" for i in on),
                "home": any(i["when"] == "home_change" for i in on)}

    def tick(self, seen: dict, now: float | None = None) -> list[tuple[dict, str]]:
        """seen: what was looked at just now ({'files': {folder: set of names}, 'processes': set, 'battery': (percent, plugged),
        'idle': seconds, 'home': {name: state}, 'started': True}). Returns (automation, what happened) to run. The first look at
        anything is only remembered: an automation fires on a change, never on how things already were."""
        now = now or time.time()
        events: list[tuple[str, str, str]] = []  # (trigger, key it matches, what happened)
        last = self._seen
        if seen.get("started"):
            events.append(("laptop_starts", "", "The laptop just started (Shared Canvas opened)."))
        for folder, names in (seen.get("files") or {}).items():
            before = last.get(("files", folder))
            if before is not None:
                new = sorted(n for n in names - before if not SKIP_FILES.search(n))
                if new:
                    shown = ", ".join(str(Path(folder) / n) for n in new[:MAX_FILES_TOLD]) + (f" and {len(new) - MAX_FILES_TOLD} more" if len(new) > MAX_FILES_TOLD else "")
                    events.append(("file_added", folder, f"New in {folder}: {shown}"))
            last[("files", folder)] = set(names)
        if (procs := seen.get("processes")) is not None:
            before = last.get("processes")
            if before is not None:
                for name in procs - before:
                    events.append(("app_opened", name, f"{name} just opened."))
            last["processes"] = set(procs)
        if (battery := seen.get("battery")) is not None:
            percent, plugged = battery
            before = last.get("battery")
            if before is not None:
                if plugged and not before[1]:
                    events.append(("plugged_in", "", f"The charger was plugged in ({percent}%)."))
                if before[1] and not plugged:
                    events.append(("unplugged", "", f"The charger was unplugged ({percent}%)."))
                if not plugged and percent < before[0]:
                    events.append(("battery_low", f"{before[0]}>{percent}", f"The battery is at {percent}% and not charging."))
            last["battery"] = (percent, plugged)
        if (idle := seen.get("idle")) is not None:
            away = last.get("away", 0.0)
            if idle < 5 and away >= 60:
                events.append(("back_at_laptop", str(int(away // 60)), f"The person is back after {int(away // 60)} minutes away."))
            last["away"] = idle if idle >= 5 else 0.0
        if (home := seen.get("home")) is not None:
            before = last.get("home")
            if before is not None:
                for name, state in home.items():
                    if name in before and before[name] != state:
                        events.append(("home_change", f"{name} = {state}", f"{name} changed from {before[name]} to {state}."))
            last["home"] = dict(home)

        fired = []
        with self._lock:
            items = [dict(i) for i in self.items if i.get("enabled")]
        for item in items:
            if item.get("last_run") and now - item["last_run"] < COOLDOWN:
                continue
            for trigger, key, happened in events:
                if trigger == item["when"] and self._matches(item, key):
                    fired.append((item, happened))
                    item["last_run"] = now
                    break
        for item, _ in fired:
            self.ran(item["id"], now)
        return fired

    @staticmethod
    def _matches(item: dict, key: str) -> bool:
        what = (item.get("what") or "").lower()
        when = item["when"]
        if when == "file_added":
            return Path(key) == Path(item["what"])
        if when == "app_opened":
            return what in key.lower()
        if when == "battery_low":  # crossed below the level just now
            was, _, now = key.partition(">")
            return int(now) < int(what) <= int(was)
        if when == "back_at_laptop":
            return int(key or 0) >= int(what or 1)
        if when == "home_change":
            name, _, state = what.partition("=")
            got_name, _, got_state = key.lower().partition(" = ")
            return name.strip() in got_name and (not state.strip() or state.strip() == got_state.strip())
        return True
