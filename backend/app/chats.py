"""Saved chats: each person's conversations, kept on disk so they survive closing the app.

A chat is either a general chat (no folder) or sits in a folder the person made. Everything is
private to its owner. Layout: <root>/<owner>/chats.json (the index) and <root>/<owner>/<id>.json.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from copy import deepcopy
from pathlib import Path

MAX_SAVED_MESSAGES = 2000
SUBCHAT_CONTEXT = 40
PRIVATE_SECONDS = 24 * 60 * 60  # a private chat goes this long after it was last used
KEEP_LOADED = 3
OWNER = re.compile(r"host|[a-f0-9]{32}")
CHAT_ID = re.compile(r"[a-f0-9]{12}")


# The host on their phone: a workspace of its own, with the laptop as its server. It's still the host for who may do what.
PHONE_HOST = "62ab20158dc44815e9f5b0dca0ac9947"


def owner_key(actor: str | None) -> str:
    owner = actor or "host"
    if not OWNER.fullmatch(owner):
        raise ValueError("unknown account")
    return owner


def _write_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")  # a crash mid-write must not cost someone their history
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(path)


def _summary_index(messages: list[dict]) -> int | None:
    return next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("context_compaction")), None)


def prompt_history(messages: list[dict], limit: int) -> list[dict]:
    at = _summary_index(messages)
    if at is None:
        return messages[-limit:]
    return [messages[at], *messages[max(at + 1, len(messages) - limit + 1):]]


def _saved_messages(messages: list[dict]) -> list[dict]:
    at = _summary_index(messages)
    if at is None:
        return messages[-MAX_SAVED_MESSAGES:]
    tail = messages[-(MAX_SAVED_MESSAGES + 1):]
    return tail if len(messages) - at <= len(tail) else [messages[at], *messages[-MAX_SAVED_MESSAGES:]]


class ChatBook:
    """One person's chats and folders."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.index_path = folder / "chats.json"
        self.index = {"active": None, "folders": [], "chats": []}
        if self.index_path.exists():
            try:
                self.index.update(json.loads(self.index_path.read_text("utf-8")))
            except (OSError, json.JSONDecodeError):
                pass
        self._messages: dict[str, list[dict]] = {}
        if not self._chat(self.index["active"]):
            self.index["active"] = self.index["chats"][0]["id"] if self.index["chats"] else self.new()["id"]

    def _chat(self, chat_id: str | None) -> dict | None:
        return next((c for c in self.index["chats"] if c["id"] == chat_id), None)

    def _save_index(self) -> None:
        _write_json(self.index_path, self.index)

    def describe(self) -> dict:
        chats = sorted(self.index["chats"], key=lambda c: -c["updated"])
        return {"active": self.index["active"], "folders": self.index["folders"], "chats": chats}

    # -- chats ---------------------------------------------------------------------------------
    def new(self, title: str = "", folder: str | None = None, private: bool = False, *, parent: str | None = None,
            ai: dict | None = None, activate: bool = True, blank: bool = False) -> dict:
        """ai: {"provider", "model", "agent"?}: that chat always answers with that model (as that agent). Subchats keep it,
        unless they're given their own. activate=False makes it without opening it (a helper's subchat); blank=True
        starts it empty instead of with the parent's recent messages."""
        source = self.get(parent) if parent is not None else None
        if source:
            title = str(title).strip() or f"Subchat of {source['title']}"
            folder = source["folder"]
            private = private or source.get("private", False)
        snapshot = deepcopy(prompt_history(self.messages(parent), SUBCHAT_CONTEXT)) if source and not blank else []
        now = time.time()
        chat = {"id": uuid.uuid4().hex[:12], "title": str(title).strip()[:80] or ("Private chat" if private else "New chat"),
                "folder": folder if any(f["id"] == folder for f in self.index["folders"]) else None,
                "created": now, "updated": now, **({"private": True} if private else {})}
        if isinstance(ai, dict) and isinstance(ai.get("provider"), str) and isinstance(ai.get("model"), str):
            chat["ai"] = {"provider": ai["provider"][:40], "model": ai["model"][:200],
                          **({"agent": ai["agent"][:40]} if isinstance(ai.get("agent"), str) else {})}
        elif source and source.get("ai"):
            chat["ai"] = dict(source["ai"])
        if source:
            chat["parent"] = source["id"]
            if snapshot:
                _write_json(self.folder / f"{chat['id']}.json", snapshot)
        self.index["chats"].append(chat)
        if activate:
            self.index["active"] = chat["id"]
        self._messages[chat["id"]] = snapshot
        self._save_index()
        return chat

    def get(self, chat_id: str) -> dict:
        chat = self._chat(chat_id)
        if not chat:
            raise KeyError(chat_id)
        return chat

    def messages(self, chat_id: str | None = None) -> list[dict]:
        """The live list for a chat: the agent appends to it, save() writes it out."""
        chat_id = chat_id or self.index["active"]
        if chat_id not in self._messages:
            self.get(chat_id)
            path = self.folder / f"{chat_id}.json"
            try:
                self._messages[chat_id] = json.loads(path.read_text("utf-8")) if path.exists() else []
            except (OSError, json.JSONDecodeError):
                self._messages[chat_id] = []
        return self._messages[chat_id]

    def save(self, chat_id: str) -> None:
        chat = self._chat(chat_id)
        if not chat:
            return  # deleted while a turn was still running
        messages = self.messages(chat_id)
        _write_json(self.folder / f"{chat_id}.json", _saved_messages(messages))
        chat["updated"] = time.time()
        if chat["title"] == "New chat" and messages and not chat.get("private"):
            first = next((m["content"] for m in messages if m.get("role") == "user"), "")
            if first:
                chat["title"] = " ".join(first.split())[:60]
        self._save_index()

    def compaction(self, chat_id: str) -> dict | None:
        messages = self.messages(chat_id)
        at = _summary_index(messages)
        return messages[at]["context_compaction"] if at is not None else None

    def save_compaction(self, chat_id: str, keep: int, summary: str, tokens_saved: int) -> dict:
        messages = self.messages(chat_id)
        originals = [m for m in messages if not m.get("context_compaction")]
        info = {"at": time.time(), "kept": keep, "tokens_saved": tokens_saved}
        originals.insert(len(originals) - keep, {"role": "assistant", "content": summary, "hidden": True,
                                                   "context_compaction": info})
        _write_json(self.folder / f"{chat_id}.json", _saved_messages(originals))
        messages[:] = originals
        return info

    def open(self, chat_id: str) -> dict:
        chat = self.get(chat_id)
        # Chats are on disk. Only the open one and the last couple stay in memory, in case a turn is still writing to them.
        for old in list(self._messages)[:-KEEP_LOADED]:
            if old not in (chat_id, self.index["active"]):
                self.save(old)
                self._messages.pop(old, None)
        self.index["active"] = chat_id
        self._save_index()
        return chat

    def update(self, chat_id: str, changes: dict) -> dict:
        chat = self.get(chat_id)
        if "title" in changes:
            title = str(changes["title"]).strip()[:80]
            if not title:
                raise ValueError("a chat needs a name")
            chat["title"] = title
        if "folder" in changes:
            folder = changes["folder"] or None
            if folder and not any(f["id"] == folder for f in self.index["folders"]):
                raise ValueError("no such folder")
            if chat.get("parent"):
                raise ValueError("Move the parent chat to move its subchats.")
            descendants = [chat]
            for ancestor in descendants:
                ancestor["folder"] = folder
                descendants.extend(c for c in self.index["chats"] if c.get("parent") == ancestor["id"])
        if "team" in changes:  # this chat's (project's) paid AIs, in order: the next one is offered when one runs out
            team = changes["team"] if isinstance(changes["team"], list) else []
            chat["team"] = [{"provider": str(t["provider"])[:80], "model": str(t["model"])[:300]} for t in team[:5]
                            if isinstance(t, dict) and isinstance(t.get("provider"), str) and isinstance(t.get("model"), str)]
        if "on_out" in changes:  # when its AI runs out: ask, switch to the next by itself, or wait for a reset
            if changes["on_out"] not in ("ask", "switch", "wait"):
                raise ValueError("ask, switch or wait")
            chat["on_out"] = changes["on_out"]
        if "polish" in changes:  # in a linked chat, what another AI picked for it does to your message first
            if changes["polish"] not in ("both", "grammar", "extend"):
                raise ValueError("both, grammar or extend")
            chat["polish"] = changes["polish"]
        if "ai" in changes:  # which AI this chat uses now (one of its team, or none: the usual model)
            ai = changes["ai"]
            if ai is None:
                chat.pop("ai", None)
                chat.pop("link", None)
            elif isinstance(ai, dict) and isinstance(ai.get("provider"), str) and isinstance(ai.get("model"), str):
                if chat.get("link") and not chat["link"].get("ai") and chat.get("ai"):
                    # A linked conversation keeps the AI it was linked through doing the work. Another AI picked for
                    # the chat becomes its prompt helper (agent.py); one of the same kind takes over the work.
                    chat["link"]["ai"] = dict(chat["ai"])
                chat["ai"] = {"provider": ai["provider"][:80], "model": ai["model"][:300]}
        self._save_index()
        return chat

    def delete(self, chat_id: str) -> None:
        self.get(chat_id)
        for chat in self.index["chats"]:
            if chat.get("parent") == chat_id:
                chat.pop("parent")
        self.index["chats"] = [c for c in self.index["chats"] if c["id"] != chat_id]
        self._messages.pop(chat_id, None)
        (self.folder / f"{chat_id}.json").unlink(missing_ok=True)
        if self.index["active"] == chat_id:
            rest = sorted(self.index["chats"], key=lambda c: -c["updated"])
            if rest:
                self.index["active"] = rest[0]["id"]
            else:
                self.new()
        self._save_index()

    def forget_old_private(self, now: float | None = None) -> int:
        """Private chats are throwaways: gone 24 hours after they were last used. How many went."""
        now = now or time.time()
        old = [c["id"] for c in self.index["chats"] if c.get("private") and now - c["updated"] > PRIVATE_SECONDS and c["id"] != self.index["active"]]
        for chat_id in old:
            self.delete(chat_id)
        return len(old)

    def text_of(self, chat_id: str) -> str:
        """The chat as plain words: who said what."""
        lines = []
        for m in self.messages(chat_id):
            content = m.get("content")
            if (not m.get("context_compaction") and m.get("role") in ("user", "assistant")
                    and isinstance(content, str) and content.strip()):
                lines.append(f"{'Me' if m['role'] == 'user' else 'AI'}: {content.strip()}")
        return "\n\n".join(lines)

    def _saved(self, chat_id: str) -> list[dict]:
        """A chat's messages without keeping it loaded: from memory if it's open, or straight from its file."""
        if chat_id in self._messages:
            return self._messages[chat_id]
        try:
            data = json.loads((self.folder / f"{chat_id}.json").read_text("utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    @staticmethod
    def agents_of(messages: list[dict]) -> set[str]:
        """The agents who answered in a chat, by name."""
        return {str(m["meta"]["agent"]) for m in messages if m.get("role") == "assistant" and isinstance(m.get("meta"), dict) and m["meta"].get("agent")}

    def search(self, query: str, limit: int = 30, agent: str = "", within: set[str] | None = None, folder: str | None = None) -> list[dict]:
        """Chats and folders by name, then by what was said. Private chats stay out of it.
        agent: only chats that agent answered in. within: only these chats. folder: only that folder ("" for general chats)."""
        words = [w for w in str(query).lower().split() if w]
        agent = str(agent or "").strip().lstrip("@").lower()
        if not words and not agent and folder is None:
            return []
        folders = {f["id"]: f["name"] for f in self.index["folders"]}
        found = []
        for chat in sorted(self.index["chats"], key=lambda c: -c["updated"]):
            if chat.get("private") or (within is not None and chat["id"] not in within):
                continue
            if folder is not None and (chat.get("folder") or "") != folder:
                continue
            label = f"{chat['title']} {folders.get(chat.get('folder'), '')}".lower()
            snippet = ""
            saved = None
            if agent:
                saved = self._saved(chat["id"])
                if agent not in {a.lower() for a in self.agents_of(saved)}:
                    continue
            if words and not all(w in label for w in words):
                saved = saved if saved is not None else self._saved(chat["id"])
                said = [m["content"] for m in saved if not m.get("context_compaction") and isinstance(m.get("content"), str)]
                whole = "\n".join(said).lower()
                if not all(w in whole for w in words):
                    continue
                hit = next((s for s in said if words[0] in s.lower()), "")
                at = hit.lower().find(words[0])
                snippet = " ".join(hit[max(0, at - 50):at + 90].split())
            found.append({"id": chat["id"], "title": chat["title"], "folder": folders.get(chat.get("folder"), ""), "folder_id": chat.get("folder") or "",
                          "snippet": snippet, "updated": chat["updated"],
                          **({"agents": sorted(self.agents_of(saved))} if saved is not None else {})})
            if len(found) >= limit:
                break
        return found

    # -- what the AI may look back through ---------------------------------------------------
    def _folder_of(self, folder_id: str | None) -> dict | None:
        return next((f for f in self.index["folders"] if f["id"] == folder_id), None)

    def memory_scope(self, chat_id: str | None) -> set[str]:
        """The other chats the AI may read from while it's in this one.
        In a folder kept private: only the chats in that folder. Anywhere else: every chat that isn't in a private folder.
        Private (throwaway) chats are never read, and never read from."""
        chat = self._chat(chat_id)
        if chat is not None and chat.get("private"):
            return set()
        here = (chat or {}).get("folder")
        home = self._folder_of(here)
        out = set()
        for other in self.index["chats"]:
            if other["id"] == chat_id or other.get("private"):
                continue
            if home and home.get("private"):
                if other.get("folder") == here:
                    out.add(other["id"])
            elif not (self._folder_of(other.get("folder")) or {}).get("private"):
                out.add(other["id"])
        return out

    def excerpt(self, chat_id: str, query: str = "", limit: int = 6000) -> str:
        """A chat's words for the AI: the parts about the question first, or the most recent if nothing matches."""
        self.get(chat_id)
        lines = []
        for m in self._saved(chat_id):
            content = m.get("content")
            if not m.get("context_compaction") and m.get("role") in ("user", "assistant") and isinstance(content, str) and content.strip():
                who = "Me" if m["role"] == "user" else str((m.get("meta") or {}).get("agent") or "AI")
                lines.append(f"{who}: {' '.join(content.split())[:1500]}")
        words = [w for w in str(query).lower().split() if len(w) > 2]
        if words:
            hits = [i for i, line in enumerate(lines) if any(w in line.lower() for w in words)]
            keep = sorted({j for i in hits for j in (i - 1, i, i + 1) if 0 <= j < len(lines)})
            if keep:
                lines = [lines[i] for i in keep]
        text = "\n".join(lines)
        return text[-limit:] if len(text) > limit else text

    # -- many at once --------------------------------------------------------------------------
    def delete_many(self, chat_ids: list[str]) -> list[str]:
        ids = [i for i in dict.fromkeys(str(c) for c in chat_ids) if self._chat(i)]
        for chat_id in ids:
            self.delete(chat_id)
        return ids

    def move_many(self, chat_ids: list[str], folder: str | None) -> list[str]:
        """Into a folder, or back to the general chats (folder None). Subchats follow their parent."""
        moved = []
        for chat_id in dict.fromkeys(str(c) for c in chat_ids):
            chat = self._chat(chat_id)
            if chat and not chat.get("parent"):
                self.update(chat_id, {"folder": folder})
                moved.append(chat_id)
        return moved

    # -- folders -------------------------------------------------------------------------------
    def add_folder(self, name: str) -> dict:
        name = str(name).strip()[:50]
        if not name:
            raise ValueError("a folder needs a name")
        folder = {"id": uuid.uuid4().hex[:12], "name": name}
        self.index["folders"].append(folder)
        self._save_index()
        return folder

    def rename_folder(self, folder_id: str, name: str | None = None, private: bool | None = None) -> dict:
        """Rename it, or keep it private: then the AI in its chats only looks back through that folder, and the AI
        anywhere else never looks into it."""
        folder = next((f for f in self.index["folders"] if f["id"] == folder_id), None)
        if not folder:
            raise KeyError(folder_id)
        if name is not None:
            name = str(name).strip()[:50]
            if not name:
                raise ValueError("a folder needs a name")
            folder["name"] = name
        if private is not None:
            if private:
                folder["private"] = True
            else:
                folder.pop("private", None)
        self._save_index()
        return folder

    def delete_folder(self, folder_id: str) -> None:
        """The chats inside aren't lost: they go back to the general chats."""
        self.index["folders"] = [f for f in self.index["folders"] if f["id"] != folder_id]
        for chat in self.index["chats"]:
            if chat["folder"] == folder_id:
                chat["folder"] = None
        self._save_index()


class ChatStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._books: dict[str, ChatBook] = {}

    def forget_old_private(self) -> int:
        gone = 0
        if self.root.exists():
            for folder in self.root.iterdir():
                if folder.is_dir() and OWNER.fullmatch(folder.name):
                    if folder.name == PHONE_HOST:
                        if (folder / "chats.json").is_file():
                            gone += ChatBook(folder).forget_old_private()
                    else:
                        gone += self.book(None if folder.name == "host" else folder.name).forget_old_private()
        return gone

    def book(self, actor: str | None) -> ChatBook:
        owner = owner_key(None if actor == PHONE_HOST else actor)
        if owner not in self._books:
            book = ChatBook(self.root / owner)
            if owner == "host":
                try:
                    self._bring_phone_chats(book)
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    logging.getLogger(__name__).warning("Could not import the old phone library; left its original files intact.")
            self._books[owner] = book
        return self._books[owner]

    def _bring_phone_chats(self, book: ChatBook) -> None:
        """Copy old phone chats once. Keep the existing phone folder as a backup."""
        legacy = self.root / PHONE_HOST
        if book.index.get("phone_chat_sync_v1") or not (legacy / "chats.json").is_file():
            return
        index = json.loads((legacy / "chats.json").read_text("utf-8"))
        folders = deepcopy(book.index["folders"])
        known_folders = {f["id"] for f in folders}
        folder_map = {}
        for folder in index.get("folders", []):
            old_id = folder.get("id")
            if not isinstance(old_id, str) or not CHAT_ID.fullmatch(old_id):
                continue
            new_id = uuid.uuid4().hex[:12] if old_id in known_folders else old_id
            known_folders.add(new_id)
            folder_map[old_id] = new_id
            folders.append({**folder, "id": new_id})
        records = deepcopy(book.index["chats"])
        known_chats = {c["id"] for c in records}
        imports = {}
        for chat in index.get("chats", []):
            old_id = chat.get("id")
            if not isinstance(old_id, str) or not CHAT_ID.fullmatch(old_id) or old_id in imports:
                continue
            path = legacy / f"{old_id}.json"
            if not path.is_file() and chat.get("title") == "New chat":
                continue
            new_id = uuid.uuid4().hex[:12] if old_id in known_chats else old_id
            known_chats.add(new_id)
            imports[old_id] = (new_id, chat, path)
        for new_id, chat, path in imports.values():
            item = {**chat, "id": new_id, "folder": folder_map.get(chat.get("folder"))}
            if "parent" in item:
                parent = imports.get(chat["parent"])
                if parent:
                    item["parent"] = parent[0]
                else:
                    item.pop("parent")
            if path.is_file():
                messages = json.loads(path.read_text("utf-8"))
                _write_json(book.folder / f"{new_id}.json", messages)
            records.append(item)
        updated = {**book.index, "folders": folders, "chats": records, "phone_chat_sync_v1": True}
        _write_json(book.index_path, updated)
        book.index = updated
