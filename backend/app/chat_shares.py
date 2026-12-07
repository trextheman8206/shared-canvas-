"""Opt-in plaintext snapshots: no live chat authorization, export or access."""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

CHAT_ID = re.compile(r"[a-f0-9]{12}", re.ASCII)
NOTICE = ("Only the text messages you check will be copied to the Shared Canvas host. "
          "The host will not see other chats, new messages, files, or activity. "
          "You can revoke the copy in Shared Canvas; this cannot undo anything the host has already copied or seen.")
MAX_MESSAGES = 24
MAX_MESSAGE_CHARS = 5000
MAX_BYTES = 96_000
PREVIEW_TTL = 600
SHARE_TTL = 7 * 24 * 3600
MAX_ACTIVE_SHARES = 20


@dataclass(frozen=True)
class Viewer:
    """Provided by the application's verified session, never by a body/query field."""
    actor_id: str
    is_host: bool = False


@dataclass(frozen=True)
class Preview:
    owner: str
    rows: tuple[dict, ...]
    expires: float


class PreviewBody(BaseModel):
    chat_id: str = Field(min_length=12, max_length=12)


class ConfirmBody(BaseModel):
    token: str = Field(min_length=32, max_length=128)
    chosen: list[int] = Field(min_length=1, max_length=MAX_MESSAGES)
    label: str = Field(default="", max_length=80)
    acknowledge: bool = False


def plain_candidates(messages) -> tuple[dict, ...]:
    """Use only visible user/final-assistant text; metadata never crosses the wire."""
    rows = []
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("hidden"):
            continue
        role, text = message.get("role"), message.get("content")
        if (role not in ("user", "assistant") or not isinstance(text, str) or not text.strip()
                or message.get("partial") or message.get("tool_calls") or message.get("action")
                or (isinstance(message.get("meta"), dict) and message["meta"].get("phase"))):
            continue
        if len(text) > MAX_MESSAGE_CHARS:
            continue  # never silently truncate what someone explicitly shares
        rows.append({"role": role, "text": text})
        if len(rows) == MAX_MESSAGES:
            break
    return tuple(reversed(rows))


class Snapshots:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path, self.clock = path, clock
        self._lock = threading.Lock()
        self._previews: dict[str, Preview] = {}

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=3)
        try:
            conn.execute("PRAGMA secure_delete=ON")
            with conn:
                conn.execute("""CREATE TABLE IF NOT EXISTS shares (
                  id TEXT PRIMARY KEY, owner TEXT NOT NULL, label TEXT NOT NULL,
                  created REAL NOT NULL, expires REAL NOT NULL, body TEXT NOT NULL
                )""")
                conn.execute("DELETE FROM shares WHERE expires <= ?", (self.clock(),))
                yield conn
        finally:
            conn.close()

    def preview(self, guest: str, rows: tuple[dict, ...]) -> str:
        if not rows:
            raise HTTPException(400, "No eligible text messages to share.")
        with self._lock:
            now = self.clock()
            self._previews = {k: v for k, v in self._previews.items()
                              if v.expires > now and v.owner != guest}
            while len(self._previews) >= 128:
                self._previews.pop(next(iter(self._previews)))
            token = secrets.token_urlsafe(32)
            self._previews[token] = Preview(guest, rows, now + PREVIEW_TTL)
            return token

    def share(self, guest: str, body: ConfirmBody) -> str:
        if not body.acknowledge:
            raise HTTPException(400, "Review the privacy notice and confirm sharing.")
        with self._lock:
            preview = self._previews.get(body.token)
            if not preview or preview.owner != guest or preview.expires <= self.clock():
                raise HTTPException(404, "Preview not found. Start a new preview.")
            if len(body.chosen) != len(set(body.chosen)) or any(
                i < 0 or i >= len(preview.rows) for i in body.chosen
            ):
                raise HTTPException(400, "Select valid messages from this preview.")
            selected = [preview.rows[i] for i in sorted(body.chosen)]
            packed = json.dumps(selected, ensure_ascii=False)
            if len(packed.encode("utf-8")) > MAX_BYTES:
                raise HTTPException(400, "Select fewer messages to keep the share within 96 KB.")
            ident, now = secrets.token_hex(16), self.clock()
            with self._db() as db:
                if db.execute("SELECT count(*) FROM shares WHERE owner = ?", (guest,)).fetchone()[0] >= MAX_ACTIVE_SHARES:
                    raise HTTPException(409, "Revoke an existing share first.")
                db.execute("INSERT INTO shares VALUES (?, ?, ?, ?, ?, ?)", (
                    ident, guest, body.label.strip() or "Shared messages", now, now + SHARE_TTL, packed))
            del self._previews[body.token]
            return ident

    def own(self, guest: str):
        with self._db() as db:
            return [{"id": i, "label": label, "created": created, "expires": expires}
                    for i, label, created, expires in db.execute(
                        "SELECT id,label,created,expires FROM shares WHERE owner=? ORDER BY created DESC", (guest,))]

    def received(self, guest: str):
        # No resolver here can see the chats table, files, logs, or preview tokens.
        with self._db() as db:
            return [{"id": i, "guest": owner, "label": label, "created": created, "expires": expires,
                     "messages": json.loads(body)} for i, owner, label, created, expires, body in db.execute(
                         "SELECT id,owner,label,created,expires,body FROM shares WHERE owner=? ORDER BY created DESC", (guest,))]

    def revoke(self, guest: str, ident: str) -> None:
        with self._db() as db:
            changed = db.execute("DELETE FROM shares WHERE owner=? AND id=?", (guest, ident)).rowcount
            if not changed:
                raise HTTPException(404, "Share not found.")


def build_router(store: Snapshots, verified_viewer, own_chat_messages) -> APIRouter:
    """
    verified_viewer: async dependency returning Viewer from the authenticated session only.
    own_chat_messages: (guest id, chat id) -> owned visible chat rows; raise KeyError otherwise.
    The caller should reject cross-origin state changes as for its other cookie-auth APIs.
    """
    router = APIRouter(prefix="/api/me/chat-shares")
    safe_headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

    def guest(viewer: Viewer) -> str:
        if viewer.is_host or not viewer.actor_id:
            raise HTTPException(403, "Only a signed-in guest can offer their own messages.")
        return viewer.actor_id

    @router.get("/ready")
    def ready(viewer: Viewer = Depends(verified_viewer)):
        if not viewer.actor_id:
            raise HTTPException(401, "Sign in to continue.")
        # Capability discovery has no access to an existing chat or snapshot.
        return JSONResponse({"mode": "host" if viewer.is_host else "guest", "version": 1}, headers=safe_headers)

    @router.post("/preview")
    def preview(body: PreviewBody, viewer: Viewer = Depends(verified_viewer)):
        actor = guest(viewer)
        if not CHAT_ID.fullmatch(body.chat_id):
            raise HTTPException(404, "Chat not found.")
        try:
            choices = plain_candidates(own_chat_messages(actor, body.chat_id))
        except KeyError:
            raise HTTPException(404, "Chat not found.") from None
        token = store.preview(actor, choices)
        return JSONResponse({"notice": NOTICE, "token": token, "messages": choices,
                             "expires_in": PREVIEW_TTL, "maximum_share_days": 7}, headers=safe_headers)

    @router.post("/confirm")
    def confirm(body: ConfirmBody, viewer: Viewer = Depends(verified_viewer)):
        return JSONResponse({"id": store.share(guest(viewer), body)}, status_code=201, headers=safe_headers)

    @router.get("/mine")
    def mine(viewer: Viewer = Depends(verified_viewer)):
        return JSONResponse({"shares": store.own(guest(viewer))}, headers=safe_headers)

    @router.delete("/{ident}")
    def revoke(ident: str, viewer: Viewer = Depends(verified_viewer)):
        store.revoke(guest(viewer), ident)
        return JSONResponse({"revoked": True}, headers=safe_headers)

    @router.get("/received/{guest_id}")
    def received(guest_id: str, viewer: Viewer = Depends(verified_viewer)):
        if not viewer.is_host or not viewer.actor_id:
            raise HTTPException(403, "Only the host can view messages shared with them.")
        return JSONResponse({"shares": store.received(guest_id)}, headers=safe_headers)

    return router

