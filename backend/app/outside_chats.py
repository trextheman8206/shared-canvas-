"""Conversations you had in other AI apps on this laptop, to carry on inside Shared Canvas.

- Claude Code: ~/.claude/projects/<folder>/<session>.jsonl (the desktop app's Code sessions too)
- Codex (ChatGPT): ~/.codex/sessions/YYYY/MM/DD/rollout-...-<session>.jsonl
- Antigravity (Gemini): ~/.gemini/antigravity*/brain/<conversation>/.system_generated/logs/transcript.jsonl

Only the host's own files, only read, and only text (no tool output). A conversation can be carried on two ways:
copied (its last messages come into a new Shared Canvas chat, and any AI carries on), or linked (Claude Code and
Codex: Shared Canvas carries on in that same conversation, so the app it came from sees the new messages too).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

SCAN_LINES = 400  # enough to find a title and where it ran, without reading a 40 MB file
LIST_CACHE = 30.0
_cache: tuple[float, list[dict]] = (0.0, [])


def home() -> Path:
    return Path.home()


def _text(content) -> str:
    """The plain text of a message's content, whatever shape it has."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") in ("text", "input_text", "output_text"))
    return ""


def _clean(text: str) -> str:
    text = re.sub(r"<(system-reminder|ADDITIONAL_METADATA|command-[a-z-]+|local-command-[a-z]+)>.*?</\1>", "", text, flags=re.S)
    text = re.sub(r"</?USER_REQUEST>", "", text)
    return text.strip()


def _lines(path: Path, limit: int | None = SCAN_LINES):
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if limit is not None and i >= limit:
                    return
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def _tail_lines(path: Path, nbytes: int = 2_000_000):
    """The last part of a (possibly huge) file, line by line."""
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - nbytes))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return
    lines = data.splitlines()
    if size > nbytes:
        lines = lines[1:]  # the first one is probably cut in half
    for line in lines:
        try:
            yield json.loads(line)
        except ValueError:
            continue


# -- each app's messages ---------------------------------------------------------------------------
def _claude_message(entry: dict) -> tuple[str, str] | None:
    if entry.get("type") not in ("user", "assistant") or entry.get("isSidechain") or entry.get("isMeta"):
        return None
    msg = entry.get("message") or {}
    text = _clean(_text(msg.get("content")))
    return (entry["type"], text) if text else None


def _codex_message(entry: dict) -> tuple[str, str] | None:
    p = entry.get("payload") or {}
    if entry.get("type") == "response_item" and p.get("type") == "message" and p.get("role") in ("user", "assistant"):
        text = _clean(_text(p.get("content")))
        if not text or re.match(r"<(environment_context|user_instructions|permissions|turn_aborted)", text):
            return None  # what Codex adds by itself, not what was said
        return p["role"], text
    return None


def _gemini_message(entry: dict) -> tuple[str, str] | None:
    kind = entry.get("type")
    if kind == "USER_INPUT" and entry.get("source") == "USER_EXPLICIT":
        text = _clean(str(entry.get("content") or ""))
        return ("user", text) if text else None
    if kind in ("PLANNER_RESPONSE", "AGENT_RESPONSE", "MODEL_RESPONSE", "NOTIFY_USER"):
        text = str(entry.get("content") or "").strip()
        return ("assistant", text) if text else None
    return None


READERS = {"claude": _claude_message, "codex": _codex_message, "gemini": _gemini_message}
LABELS = {"claude": "Claude Code", "codex": "Codex (ChatGPT)", "gemini": "Antigravity (Gemini)"}


def _found() -> list[dict]:
    found = []
    claude = home() / ".claude" / "projects"
    for path in claude.glob("*/*.jsonl") if claude.exists() else ():
        title, cwd = "", ""
        for entry in _lines(path):
            if entry.get("type") in ("summary", "custom-title") and (entry.get("summary") or entry.get("customTitle")):
                title = str(entry.get("customTitle") or entry.get("summary"))
            cwd = cwd or str(entry.get("cwd") or "")
            if not title and (m := _claude_message(entry)) and m[0] == "user":
                title = m[1]
            if title and cwd:
                break
        # What it's called now and where it works now are at the end: a name given in the app, or a conversation that
        # moved folders, would otherwise show its first message and a folder that may be gone.
        last = ""
        for entry in _tail_lines(path, 1_500_000):
            if entry.get("type") == "custom-title" and entry.get("customTitle"):
                title = str(entry["customTitle"])
            if entry.get("cwd"):
                cwd = str(entry["cwd"])
            if (m := _claude_message(entry)) and m[0] == "user":
                last = m[1]
        found.append({"source": "claude", "id": path.stem, "path": str(path), "cwd": cwd, "title": title, "last": last})
    codex = home() / ".codex" / "sessions"
    for path in codex.rglob("rollout-*.jsonl") if codex.exists() else ():
        title, cwd, sid = "", "", ""
        for entry in _lines(path):
            p = entry.get("payload") or {}
            if entry.get("type") == "session_meta":
                sid, cwd = str(p.get("id") or p.get("session_id") or ""), str(p.get("cwd") or "")
            if not title and (m := _codex_message(entry)) and m[0] == "user":
                title = m[1]
            if title and sid:
                break
        if sid:
            found.append({"source": "codex", "id": sid, "path": str(path), "cwd": cwd, "title": title})
    for brain in (home() / ".gemini" / "antigravity" / "brain", home() / ".gemini" / "antigravity-cli" / "brain"):
        for path in brain.glob("*/.system_generated/logs/transcript.jsonl") if brain.exists() else ():
            title = next((m[1] for e in _lines(path) if (m := _gemini_message(e)) and m[0] == "user"), "")
            found.append({"source": "gemini", "id": path.parents[2].name, "path": str(path), "cwd": "", "title": title})
    for item in found:
        try:
            st = Path(item["path"]).stat()
            item["updated"], item["size"] = st.st_mtime, st.st_size
        except OSError:
            item["updated"], item["size"] = 0, 0
        item["title"] = " ".join(item["title"].split())[:90] or "(no title)"
        item["last"] = " ".join(str(item.get("last") or "").split())[:140]  # what you said last, to know it by
        item["app"] = LABELS[item["source"]]
        item["can_link"] = item["source"] in ("claude", "codex") and bool(item["cwd"]) and Path(item["cwd"]).exists()
    return sorted(found, key=lambda i: -i["updated"])


def listing(limit: int = 60) -> list[dict]:
    """The newest conversations from every app, without their file paths (those stay on the server)."""
    global _cache
    if time.monotonic() - _cache[0] > LIST_CACHE:
        _cache = (time.monotonic(), _found())
    return [{k: v for k, v in i.items() if k != "path"} for i in _cache[1][:limit]]


def find(source: str, conv_id: str) -> dict | None:
    if time.monotonic() - _cache[0] > LIST_CACHE:
        listing()
    return next((i for i in _cache[1] if i["source"] == source and i["id"] == conv_id), None)


def messages(item: dict, last: int = 40) -> list[dict]:
    """Its last `last` messages, as chat history: [{"role", "content"}] (each cut at 6,000 characters)."""
    read = READERS[item["source"]]
    path = Path(item["path"])
    entries = _tail_lines(path) if item.get("size", 0) > 2_000_000 else _lines(path, None)
    out = [{"role": role, "content": text[:6000]} for e in entries if (m := read(e)) for role, text in [m]]
    return out[-last:]


def claude_title(path: str | Path) -> str:
    """The name a Claude Code conversation has now (given in the app), or ""."""
    title = ""
    for entry in _tail_lines(Path(path), 1_500_000):
        if entry.get("type") == "custom-title" and entry.get("customTitle"):
            title = str(entry["customTitle"])
    return title


def size(path: str | Path) -> int:
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def new_entries(path: str | Path, offset: int) -> tuple[list[dict], int]:
    """What was written to the file after `offset`: whole lines only (one still being written waits for next time)."""
    try:
        with Path(path).open("rb") as f:
            f.seek(offset)
            data = f.read(8_000_000)
    except OSError:
        return [], offset
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    out = []
    for line in data[:end].splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out, offset + end + 1


def claude_said(entry: dict) -> tuple[str, str, str] | None:
    """(role, text, how it ended) for a message in a Claude Code file worth showing; None for tool talk and notes."""
    found = _claude_message(entry)
    if not found:
        return None
    return found[0], found[1], str((entry.get("message") or {}).get("stop_reason") or "")


def busy(item: dict, quiet_seconds: int = 8) -> bool:
    """Written to in the last few seconds: its app is in the middle of a reply, so it isn't linked to yet (two writers
    at once would mix the file up). A conversation that's only open in its app, not replying, links straight away."""
    try:
        return time.time() - Path(item["path"]).stat().st_mtime < quiet_seconds
    except OSError:
        return True
