"""Bug reports from the bug button. Anyone can file one; only the host can act on it."""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

STATUSES = {"new", "fixing", "fixed", "wontfix"}
MAX_PER_DAY = 10  # per user; the host isn't limited
MAX_REPORTS = 500


class BugBook:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.bugs: list[dict] = []
        try:
            self.bugs = json.loads(path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.bugs, indent=1), "utf-8")

    def add(self, actor: str | None, reporter: str, text, where="", errors=()) -> dict:
        text = str(text).strip()[:4000]
        if len(text) < 3:
            raise ValueError("Say what went wrong")
        now = time.time()
        with self._lock:
            if actor and sum(b.get("actor") == actor and now - b["ts"] < 86400 for b in self.bugs) >= MAX_PER_DAY:
                raise ValueError(f"You can report up to {MAX_PER_DAY} bugs a day")
            bug = {"id": uuid.uuid4().hex[:10], "actor": actor, "reporter": reporter if actor else "", "text": text,
                   "where": str(where)[:200], "errors": [str(e)[:300] for e in list(errors)[:5]], "status": "new", "ts": now}
            self.bugs = [*self.bugs, bug][-MAX_REPORTS:]
            self._save()
        return bug

    def list(self, actor: str | None) -> list[dict]:
        """The host sees every report; a user sees their own."""
        return [b for b in reversed(self.bugs) if not actor or b.get("actor") == actor]

    def open_count(self) -> int:
        return sum(b["status"] in ("new", "fixing") for b in self.bugs)

    def get(self, bug_id: str) -> dict:
        for bug in self.bugs:
            if bug["id"] == bug_id:
                return bug
        raise KeyError(bug_id)

    def set_status(self, bug_id: str, status) -> dict:
        if status not in STATUSES:
            raise ValueError("unknown status")
        with self._lock:
            bug = self.get(bug_id)
            bug["status"] = status
            self._save()
        return bug

    def delete(self, bug_id: str) -> dict:
        with self._lock:
            bug = self.get(bug_id)
            self.bugs = [b for b in self.bugs if b is not bug]
            self._save()
        return bug
