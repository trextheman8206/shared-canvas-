"""Persistent per-workspace code checkpoints and safe source ZIP packaging."""
from __future__ import annotations

import difflib
import gzip
import hashlib
import io
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

CODE_FIELDS = ("code", "language", "assets")
MAX_CHECKPOINT = 12 * 1024 * 1024
MAX_HISTORY = 64 * 1024 * 1024
KEEP = 40


def project_state(state: dict) -> dict:
    return {key: state.get(key) for key in CODE_FIELDS}


def signature(state: dict) -> str:
    assets = state.get("assets")
    sources = {k: {f: row.get(f) for f in ("code", "name", "title", "mode", "kind")}
               for k, row in assets.items() if isinstance(row, dict)} if isinstance(assets, dict) else {}
    text = json.dumps([state.get("code"), state.get("language"), sources], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CodeHistory:
    def __init__(self, path: Path):
        self.path = path

    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=2)
        db.execute("""CREATE TABLE IF NOT EXISTS checkpoint(
          id TEXT PRIMARY KEY, owner TEXT NOT NULL, at REAL NOT NULL, label TEXT NOT NULL,
          digest TEXT NOT NULL, payload BLOB NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS checkpoints_by_owner ON checkpoint(owner, at DESC)")
        return db

    def add(self, owner: str | None, state: dict, label: str) -> str:
        current = project_state(state)
        if not isinstance(current["code"], str):
            current["code"] = ""
        body = json.dumps(current, ensure_ascii=False).encode("utf-8")
        if len(body) > MAX_CHECKPOINT:
            raise ValueError("Project exceeds the 12 MiB checkpoint limit.")
        digest = signature(current)
        who = owner or "host"
        db = self._db()
        try:
            with db:
                latest = db.execute(
                    "SELECT id,digest FROM checkpoint WHERE owner=? ORDER BY at DESC,rowid DESC LIMIT 1", (who,)
                ).fetchone()
                if latest and latest[1] == digest:
                    return latest[0]
                checkpoint_id = uuid.uuid4().hex[:16]
                db.execute("INSERT INTO checkpoint VALUES(?,?,?,?,?,?)",
                           (checkpoint_id, who, time.time(), label[:100], digest, gzip.compress(body, compresslevel=3)))
                rows = db.execute(
                    "SELECT id,length(payload) FROM checkpoint WHERE owner=? ORDER BY at DESC,rowid DESC", (who,)
                ).fetchall()
                total = 0
                old = []
                for i, (entry_id, size) in enumerate(rows):
                    total += size
                    if i >= KEEP or total > MAX_HISTORY:
                        old.append((entry_id,))
                db.executemany("DELETE FROM checkpoint WHERE id=?", old)
                return checkpoint_id
        finally:
            db.close()

    def list(self, owner: str | None) -> list[dict]:
        db = self._db()
        try:
            return [{"id": i, "at": at, "label": label} for i, at, label in db.execute(
                "SELECT id,at,label FROM checkpoint WHERE owner=? ORDER BY at DESC,rowid DESC LIMIT ?",
                (owner or "host", KEEP))]
        finally:
            db.close()

    def read(self, owner: str | None, checkpoint_id: str) -> dict | None:
        db = self._db()
        try:
            row = db.execute("SELECT payload FROM checkpoint WHERE owner=? AND id=?",
                             (owner or "host", checkpoint_id)).fetchone()
            return json.loads(gzip.decompress(row[0])) if row else None
        finally:
            db.close()


def source_zip(main: str, language: str, html: str, assets: dict[str, str]) -> bytes:
    suffix = {"html": "html", "javascript": "js", "python": "py", "rust": "rs"}.get(language)
    if not suffix:
        raise ValueError("Unsupported source language.")
    if len(assets) > 100 or any(not re.fullmatch(r"[a-z_][a-z0-9_]{0,31}", key) for key in assets):
        raise ValueError("Project contains too many asset files or an invalid asset name.")
    out = io.BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as z:
        if html:
            z.writestr("index.html", html)
        z.writestr(f"src/main.{suffix}", main)
        for name, code in sorted(assets.items()):
            z.writestr(f"src/assets/{name}.js", code)
        intro = ("Open index.html in your browser. External dependencies may require internet access.\\n"
                 if html else "This project contains source code. Open it with the appropriate language tools.\\n")
        z.writestr("README.txt", intro + "Editable project sources are under src/.\\n")
    return out.getvalue()

def compare_project(old: dict, current: dict) -> str:
    """A bounded, local diff for humans. No project contents are sent to an AI."""
    def files(state):
        suffix = {"html": "html", "javascript": "js", "python": "py", "rust": "rs"}.get(state.get("language"), "txt")
        assets = state.get("assets") or {}
        return {f"main.{suffix}": str(state.get("code") or ""),
                **{f"assets/{key}.js": str(item.get("code") or "")
                   for key, item in assets.items() if isinstance(item, dict)}}

    a, b = files(old), files(current)
    out = []
    for key in sorted(a.keys() | b.keys()):
        before, after = a.get(key, ""), b.get(key, "")
        if before == after and (key in a) == (key in b):
            continue
        if key not in a or key not in b:
            out.append(f"{'Added' if key not in a else 'Removed'}: {key}")
        if max(len(before), len(after)) > 200000 or max(before.count("\n"), after.count("\n")) > 1800:
            out.append(f"{key}: changed; this file is too large for an inline diff.")
        else:
            for line in difflib.unified_diff(before.splitlines(), after.splitlines(),
                                             f"checkpoint/{key}", f"current/{key}", lineterm=""):
                out.append(line[:400] + (" ..." if len(line) > 400 else ""))
                if len(out) >= 180:
                    break
        if len(out) >= 180:
            return "\n".join(out[:180] + ["[Diff preview limited to 180 lines.]"])
    return "\n".join(out) if out else "No source differences."
