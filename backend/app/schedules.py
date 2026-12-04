"""Scheduled prompts: "at 7am, check my Gmail" or "every day at 9pm, sum up my notes". At that time the AI wakes up and does it.

Each one is a message the AI gets at a set time, as if you'd typed it then, sent to the agent you chose. The laptop has to be
on: if it was asleep or the app was closed at that time, it runs as soon as it's back, if that's within a few hours; anything
older is marked missed rather than run out of the blue.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

REPEATS = ("once", "hourly", "daily", "weekdays", "weekly")
LATE_LIMIT = 3 * 3600  # run a missed one this late at most
MAX = 100

WORDS = {"tomorrow", "tonight", "today", "noon", "midnight", "morning", "evening"}


def parse_when(text: str, now: datetime | None = None) -> datetime:
    """'7pm', '19:30', 'tomorrow 8am', 'in 20 minutes', 'in 2 hours', 'noon', or '2026-11-12 08:00'. The next one that hasn't passed."""
    now = (now or datetime.now()).replace(microsecond=0)
    t = (text or "").strip().lower().replace(".", "")
    if not t:
        raise ValueError("When? Say a time like 7pm, 19:30, tomorrow 8am or in 20 minutes")
    if m := re.fullmatch(r"in\s+(\d+(?:\s*\.\s*\d+)?|an?|one|half an?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)", t):
        amount = {"a": 1, "an": 1, "one": 1, "half a": 0.5, "half an": 0.5}.get(m[1]) or float(m[1].replace(" ", ""))
        unit = m[2][0]
        delta = {"s": timedelta(seconds=amount), "m": timedelta(minutes=amount), "h": timedelta(hours=amount), "d": timedelta(days=amount)}[unit]
        return now + delta
    try:
        return datetime.fromisoformat(t.replace(" ", "T", 1) if re.match(r"\d{4}-\d\d-\d\d \d", t) else t)
    except ValueError:
        pass
    day = 0
    if "tomorrow" in t:
        day, t = 1, t.replace("tomorrow", "")
    t = t.replace("today", "").replace("at ", "").strip()
    if t in ("", "morning") and day:
        t = "8am"
    t = {"noon": "12pm", "midday": "12pm", "midnight": "12am", "tonight": "8pm", "morning": "8am", "evening": "6pm"}.get(t, t)
    m = re.fullmatch(r"(\d{1,2})(?::(\d\d))?\s*(am|pm)?", t.strip())
    if not m:
        raise ValueError(f"I couldn't tell when “{text}” is. Say a time like 7pm, 19:30, tomorrow 8am or in 20 minutes")
    hour, minute, half = int(m[1]), int(m[2] or 0), m[3]
    if half == "pm" and hour < 12:
        hour += 12
    if half == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        raise ValueError(f"“{text}” isn't a time of day")
    when = (now + timedelta(days=day)).replace(hour=hour, minute=minute, second=0)
    if when <= now and not day:
        when += timedelta(days=1)  # 7am when it's already 9am means tomorrow
    return when


def next_after(when: float, repeat: str, now: float) -> float | None:
    """The next time a repeating one comes round, after now."""
    if repeat == "once":
        return None
    at = datetime.fromtimestamp(when)
    step = {"hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekdays": timedelta(days=1), "weekly": timedelta(weeks=1)}[repeat]
    while at.timestamp() <= now or (repeat == "weekdays" and at.weekday() >= 5):
        at += step
    return at.timestamp()


class Schedules:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.items: list[dict] = []
        try:
            self.items = [i for i in json.loads(path.read_text("utf-8")) if isinstance(i, dict) and i.get("id")]
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=1), "utf-8")
        tmp.replace(self.path)

    def describe(self) -> list[dict]:
        with self._lock:
            return sorted((dict(i) for i in self.items), key=lambda i: (not i.get("enabled"), i.get("next") or 9e12))

    def add(self, text: str, when: str | float, repeat: str = "once", agent: str | None = None, now: float | None = None) -> dict:
        text = " ".join(str(text or "").split())[:2000]
        if not text:
            raise ValueError("What should the AI do then?")
        repeat = repeat if repeat in REPEATS else "once"
        at = float(when) if isinstance(when, (int, float)) else parse_when(str(when), datetime.fromtimestamp(now) if now else None).timestamp()
        if repeat == "weekdays" and datetime.fromtimestamp(at).weekday() >= 5:
            at = next_after(at, "weekdays", at)
        item = {"id": uuid.uuid4().hex[:10], "text": text, "next": at, "repeat": repeat, "agent": (agent or None),
                "enabled": True, "created": now or time.time(), "last_run": None, "last_result": ""}
        with self._lock:
            if len(self.items) >= MAX:
                raise ValueError(f"That's {MAX} scheduled already. Remove some first.")
            self.items.append(item)
            self._save()
        return dict(item)

    def remove(self, item_id: str) -> bool:
        with self._lock:
            before = len(self.items)
            self.items = [i for i in self.items if i["id"] != item_id]
            if len(self.items) != before:
                self._save()
            return len(self.items) != before

    def set_enabled(self, item_id: str, on: bool, now: float | None = None) -> dict | None:
        now = now or time.time()
        with self._lock:
            for i in self.items:
                if i["id"] == item_id:
                    i["enabled"] = bool(on)
                    if on and i["next"] <= now:
                        i["next"] = next_after(i["next"], i["repeat"], now) or now + 60
                    self._save()
                    return dict(i)
        return None

    def due(self, now: float | None = None) -> list[dict]:
        """What's to run now. Ones missed by more than a few hours are marked missed (and repeating ones move on)."""
        now = now or time.time()
        ready = []
        with self._lock:
            changed = False
            for i in self.items:
                if not i.get("enabled") or i["next"] > now:
                    continue
                if now - i["next"] > LATE_LIMIT:
                    i["last_result"] = f"Missed at {datetime.fromtimestamp(i['next']).strftime('%a %d %b %H:%M')}: the laptop was off or asleep"
                    following = next_after(i["next"], i["repeat"], now)
                    i["next"], i["enabled"] = (following, True) if following else (i["next"], False)
                    changed = True
                    continue
                ready.append(dict(i))
            if changed:
                self._save()
        return ready

    def ran(self, item_id: str, result: str, now: float | None = None) -> None:
        now = now or time.time()
        with self._lock:
            for i in self.items:
                if i["id"] == item_id:
                    i["last_run"], i["last_result"] = now, result[:300]
                    following = next_after(i["next"], i["repeat"], now)
                    if following:
                        i["next"] = following
                    else:
                        i["enabled"] = False
                    self._save()
                    return
