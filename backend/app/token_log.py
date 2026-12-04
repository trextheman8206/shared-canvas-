"""Persistent log of the live token meter, independent of completed local-run timings."""
from __future__ import annotations

from collections import deque
from contextlib import closing
from pathlib import Path
import sqlite3
import threading
import time


SCHEMA = """CREATE TABLE IF NOT EXISTS speed_samples (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, speed REAL NOT NULL, total INTEGER NOT NULL, model TEXT
)"""
MAX_PENDING = 4096


class TokenLog:
    def __init__(self, path: Path, total: int = 0) -> None:
        self.path = path
        self._pending: deque[tuple[float, float, int, str | None]] = deque(maxlen=MAX_PENDING)
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._last_speed = 0.0
        self._last_total = total
        self.model: str | None = None  # the model writing right now (set as each request starts), kept with each speed
        self._ready = False

    def _table(self, db) -> None:
        if self._ready:
            return
        db.execute(SCHEMA)
        if "model" not in {row[1] for row in db.execute("PRAGMA table_info(speed_samples)")}:
            db.execute("ALTER TABLE speed_samples ADD COLUMN model TEXT")  # logs from before models were kept
        db.execute("CREATE INDEX IF NOT EXISTS speed_peak ON speed_samples(speed)")
        self._ready = True

    @property
    def active(self) -> bool:
        return self._last_speed > 0

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def observe(self, speed: float, total: int, at: float | None = None) -> None:
        """Record each change reported by the sampled meter, including a return to idle."""
        speed = round(float(speed), 1)
        with self._lock:
            if speed == self._last_speed and (speed != 0 or total <= self._last_total):
                return
            self._last_speed, self._last_total = speed, total
            self._pending.append((time.time() if at is None else at, speed, total, self.model if speed else None))

    def flush(self) -> None:
        """Batch disk writes. This runs on a worker, away from token streaming and UI requests."""
        with self._flush_lock:
            with self._lock:
                if not self._pending:
                    return
                rows = list(self._pending)
                self._pending.clear()
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
                    self._table(db)
                    db.executemany("INSERT INTO speed_samples(at, speed, total, model) VALUES (?, ?, ?, ?)", rows)
            except (OSError, sqlite3.Error):
                with self._lock:
                    self._pending = deque((*rows, *self._pending), maxlen=MAX_PENDING)

    def page(self, before: int | None = None, limit: int = 100) -> dict:
        self.flush()
        if not self.path.is_file():
            return {"rows": [], "before": None, "peak": 0, "peak_model": None, "models": []}
        limit = max(1, min(limit, 200))
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            self._table(db)
            db.row_factory = sqlite3.Row
            if before is None:
                rows = db.execute("SELECT * FROM speed_samples ORDER BY id DESC LIMIT ?", (limit + 1,)).fetchall()
            else:
                rows = db.execute("SELECT * FROM speed_samples WHERE id < ? ORDER BY id DESC LIMIT ?",
                                  (before, limit + 1)).fetchall()
            top = db.execute("SELECT speed, model FROM speed_samples ORDER BY speed DESC LIMIT 1").fetchone()
            # Each model's best and typical speed, for "which model gets that speed"
            models = [{"model": r[0], "best": r[1], "average": round(r[2], 1), "samples": r[3]} for r in db.execute(
                "SELECT model, MAX(speed), AVG(speed), COUNT(*) FROM speed_samples WHERE model IS NOT NULL AND speed > 0 "
                "GROUP BY model ORDER BY MAX(speed) DESC LIMIT 30")]
        return {"rows": [dict(r) for r in rows[:limit]],
                "before": rows[limit - 1]["id"] if len(rows) > limit else None,
                "peak": top[0] if top else 0, "peak_model": top[1] if top else None, "models": models}
