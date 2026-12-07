"""WebSocket hub: tracks connected clients and fans messages out to them."""
from __future__ import annotations

import asyncio
import json
import uuid

from fastapi import WebSocket

from .chats import PHONE_HOST

SEND_TIMEOUT = 5.0
MAX_PENDING_SENDS = 8


def owner_chat_event(msg: dict) -> bool:
    kind = msg.get("type")
    return kind in ("chats", "agent_status") or (kind in ("chat", "chat_delta", "thinking", "context_usage") and bool(msg.get("chat_id")))


class Hub:
    on_actor_gone = None  # called when a user's last connection closes

    def __init__(self) -> None:
        self._clients: dict[str, WebSocket] = {}
        self._send_locks: dict[str, asyncio.Lock] = {}
        self._actors: dict[str, str] = {}  # client -> phone user; everyone else is the host's side
        self._pending_sends: dict[str, int] = {}

    async def connect(self, ws: WebSocket, actor: str | None = None) -> str:
        await ws.accept()
        cid = uuid.uuid4().hex[:8]
        self._clients[cid] = ws
        self._send_locks[cid] = asyncio.Lock()
        self._pending_sends[cid] = 0
        if actor:
            self._actors[cid] = actor
        return cid

    def disconnect(self, cid: str) -> None:
        self._clients.pop(cid, None)
        self._send_locks.pop(cid, None)
        self._pending_sends.pop(cid, None)
        actor = self._actors.pop(cid, None)
        if actor and self.on_actor_gone and actor not in self._actors.values():
            self.on_actor_gone(actor)

    def _wants(self, cid: str, msg: dict) -> bool:
        """A user's connection only hears about that user, plus which model is in use."""
        actor = self._actors.get(cid)
        source = msg.get("actor_id")
        if actor == PHONE_HOST and source is None and owner_chat_event(msg):
            return True
        return actor is None or source == actor or msg.get("type") == "gateway"

    async def send(self, cid: str, msg: dict) -> None:
        await self._send_text(cid, json.dumps(msg, separators=(",", ":"), ensure_ascii=False))

    async def _send_text(self, cid: str, text: str) -> None:
        ws, lock = self._clients.get(cid), self._send_locks.get(cid)
        if ws is None or lock is None:
            return
        if self._pending_sends.get(cid, 0) >= MAX_PENDING_SENDS:
            self.disconnect(cid)
            return
        self._pending_sends[cid] = self._pending_sends.get(cid, 0) + 1
        try:
            async with asyncio.timeout(SEND_TIMEOUT):
                async with lock:
                    await ws.send_text(text)
        except Exception:
            self.disconnect(cid)
        finally:
            if cid in self._pending_sends:
                self._pending_sends[cid] -= 1

    async def broadcast(self, msg: dict, exclude: str | None = None) -> None:
        targets = [cid for cid in list(self._clients) if cid != exclude and self._wants(cid, msg)]
        if not targets:
            return
        text = json.dumps(msg, separators=(",", ":"), ensure_ascii=False)  # once, however many are listening
        same_owner = msg.get("actor_id") == PHONE_HOST and owner_chat_event(msg)
        desktop_text = json.dumps({k: v for k, v in msg.items() if k != "actor_id"}, separators=(",", ":"), ensure_ascii=False) if same_owner else text
        await asyncio.gather(*(self._send_text(cid, desktop_text if same_owner and cid not in self._actors else text) for cid in targets))

    async def to_one_of(self, actor: str, msg: dict) -> None:
        """Just one of a user's connections: for something that must only happen once."""
        cid = next((c for c, who in self._actors.items() if who == actor), None)
        if cid:
            await self.send(cid, {**msg, "actor_id": actor})

    async def to_actor(self, actor: str, msg: dict, exclude: str | None = None) -> None:
        """One account's devices see its chat events; all other events stay on the requesting device."""
        if actor == PHONE_HOST and owner_chat_event(msg):
            await self.broadcast({**msg, "actor_id": actor}, exclude=exclude)
            return
        await asyncio.gather(*(self.send(cid, {**msg, "actor_id": actor}) for cid, who in list(self._actors.items())
                               if who == actor and cid != exclude))
