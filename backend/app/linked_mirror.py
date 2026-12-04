"""Live both ways for chats linked to a Claude Code conversation: what's said in the Claude app shows in Shared Canvas
within a second or so.

It watches each linked conversation's file (the same file the app writes, see gateway/cli._link_file). New messages
written by the app (you typing in the Claude app, and its replies) go into the linked Shared Canvas chat. Messages Shared
Canvas wrote itself (its own runs, marked "sdk-cli" in the file) are already in the chat, so they're skipped, as is
everything while Shared Canvas is the one waiting for a reply in that conversation (it shows that as it's written).
Only the end of each file is read, from where it was last time: nothing is read twice.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

from . import outside_chats

EVERY = 1.0  # seconds between looks


class LinkedMirror:
    def __init__(self, chats, broadcast: Callable[[dict], Awaitable[None]], owners: tuple = (None,)) -> None:
        self.chats, self.broadcast, self.owners = chats, broadcast, owners
        self.offsets: dict[str, int] = {}
        self.answering: set[str] = set()  # conversation files Shared Canvas itself is waiting on a reply in

    def done_answering(self, path: str, offset: int) -> None:
        """Shared Canvas has shown the reply up to `offset` itself: carry on from there, so nothing is shown twice."""
        for _, _, chat, linked_path in self.linked():
            if linked_path == path:
                self.offsets[chat["id"]] = max(self.offsets.get(chat["id"], 0), offset)
        self.answering.discard(path)

    def linked(self):
        for owner in self.owners:
            book = self.chats.book(owner)
            for chat in list(book.index["chats"]):
                link = chat.get("link") or {}
                if link.get("source") == "claude" and link.get("path"):
                    yield owner, book, chat, link["path"]

    async def look(self) -> int:
        """One pass over every linked chat. How many messages came in."""
        added = 0
        for owner, book, chat, path in self.linked():
            now = outside_chats.size(path)
            start = self.offsets.setdefault(chat["id"], now)  # from when it's first seen: what was before is already in
            if now <= start:
                if now < start:  # the file was replaced: start again from its end
                    self.offsets[chat["id"]] = now
                continue
            entries, self.offsets[chat["id"]] = await asyncio.to_thread(outside_chats.new_entries, path, start)
            if path in self.answering:
                continue
            for entry in entries:
                if entry.get("entrypoint") == "sdk-cli" or entry.get("isSidechain"):
                    continue
                said = outside_chats.claude_said(entry)
                if not said:
                    continue
                role, text, _ = said
                meta = {"via": "Claude app"}
                book.messages(chat["id"]).append({"role": role, "content": text, "ts": time.time(), "meta": meta})
                book.save(chat["id"])
                message = {"type": "chat", "role": role, "text": text, "chat_id": chat["id"], "meta": meta}
                if owner:
                    message["actor_id"] = owner
                await self.broadcast(message)
                added += 1
        return added

    async def run(self) -> None:
        while True:
            try:
                await self.look()
            except Exception:
                pass  # a file that's gone or half-written: next time
            await asyncio.sleep(EVERY)
