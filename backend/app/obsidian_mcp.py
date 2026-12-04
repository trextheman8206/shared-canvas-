"""An MCP server for Obsidian vaults, so the AI can use your notes.

A vault is a folder of Markdown files, so this reads and writes them directly and Obsidian picks up the changes by
itself. Run on its own, it speaks MCP on stdin and stdout. It only ever touches notes inside your vaults.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

MAX_READ = 60_000
MAX_RESULTS = 40
PROTOCOL = "2024-11-05"
TOOLS = [
    {"name": "list_vaults", "description": "The Obsidian vaults on this computer.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_notes", "description": "The notes in a vault, or in one folder of it, newest first.", "inputSchema": {"type": "object", "properties": {
        "vault": {"type": "string", "description": "Vault name. Leave out for the one open in Obsidian."}, "folder": {"type": "string"}}}},
    {"name": "search_notes", "description": "Find notes by words in their name or text.", "inputSchema": {"type": "object", "properties": {
        "vault": {"type": "string"}, "words": {"type": "string"}}, "required": ["words"]}},
    {"name": "read_note", "description": "Read one note.", "inputSchema": {"type": "object", "properties": {
        "vault": {"type": "string"}, "note": {"type": "string", "description": "Its path in the vault, like Projects/Ideas.md"}}, "required": ["note"]}},
    {"name": "write_note", "description": "Create a note, or replace all of one. Use [[Note name]] to link notes.", "inputSchema": {"type": "object", "properties": {
        "vault": {"type": "string"}, "note": {"type": "string"}, "text": {"type": "string"}}, "required": ["note", "text"]}},
    {"name": "append_note", "description": "Add to the end of a note, creating it if it's new.", "inputSchema": {"type": "object", "properties": {
        "vault": {"type": "string"}, "note": {"type": "string"}, "text": {"type": "string"}}, "required": ["note", "text"]}},
]


def vaults() -> list[dict]:
    """From Obsidian's own list, the open one first. Someone's own copy only ever gets their own vault."""
    if own := os.environ.get("CW_VAULT"):
        return [{"name": Path(own).name, "path": own, "open": True}]
    try:
        saved = json.loads((Path(os.environ.get("APPDATA", "")) / "obsidian" / "obsidian.json").read_text("utf-8"))["vaults"]
    except (OSError, ValueError, KeyError):
        return []
    found = [{"name": Path(v["path"]).name, "path": v["path"], "open": bool(v.get("open"))} for v in saved.values() if Path(v.get("path", "")).is_dir()]
    return sorted(found, key=lambda v: not v["open"])


def vault_path(name: str | None) -> Path:
    known = vaults()
    if not known:
        raise ValueError("No Obsidian vaults found. Open Obsidian and make one first.")
    for vault in known:
        if not name or vault["name"].lower() == name.lower():
            return Path(vault["path"])
    raise ValueError(f"There's no vault called {name}. The vaults are: {', '.join(v['name'] for v in known)}")


def note_path(vault: Path, note: str) -> Path:
    clean = str(note).strip().replace("\\", "/")
    if not clean:
        raise ValueError("Say which note")
    if not clean.lower().endswith(".md"):
        clean += ".md"
    target = (vault / clean).resolve()
    if vault.resolve() not in target.parents or any(part.startswith(".") for part in target.relative_to(vault.resolve()).parts):
        raise ValueError("That isn't a note in this vault")
    return target


def all_notes(vault: Path, folder: str = "") -> list[Path]:
    root = (vault / folder).resolve() if folder else vault.resolve()
    if root != vault.resolve() and vault.resolve() not in root.parents:
        raise ValueError("That isn't a folder in this vault")
    found = [p for p in root.rglob("*.md") if not any(part.startswith(".") for part in p.relative_to(vault.resolve()).parts)]
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def call(name: str, args: dict) -> str:
    if name == "list_vaults":
        return json.dumps(vaults())
    vault = vault_path(args.get("vault"))
    root = vault.resolve()
    if name == "list_notes":
        notes = all_notes(vault, str(args.get("folder") or ""))
        lines = [str(p.relative_to(root)).replace("\\", "/") for p in notes[:200]]
        return "\n".join(lines) or "This vault has no notes yet."
    if name == "search_notes":
        words = [w for w in re.split(r"\s+", str(args.get("words", "")).lower()) if w]
        hits = []
        for path in all_notes(vault):
            text = path.read_text("utf-8", "replace")
            lowered = f"{path.stem}\n{text}".lower()
            if words and all(w in lowered for w in words):
                at = lowered.find(words[0])
                hits.append(f"{path.relative_to(root)}: …{text[max(0, at - 60):at + 100]}…".replace("\n", " ").replace("\\", "/"))
                if len(hits) >= MAX_RESULTS:
                    break
        return "\n".join(hits) or "Nothing found."
    target = note_path(vault, args.get("note", ""))
    if name == "read_note":
        if not target.exists():
            raise ValueError("There's no note with that name")
        return target.read_text("utf-8", "replace")[:MAX_READ]
    if name in ("write_note", "append_note"):
        text = str(args.get("text", ""))
        target.parent.mkdir(parents=True, exist_ok=True)
        if name == "append_note" and target.exists():
            old = target.read_text("utf-8", "replace")
            text = old + ("" if old.endswith("\n") else "\n") + text
        target.write_text(text, "utf-8")
        return f"Saved {target.relative_to(root)}".replace("\\", "/")
    raise ValueError(f"unknown tool {name}")


def main() -> None:
    for raw in sys.stdin.buffer:
        try:
            message = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        method, key = message.get("method"), message.get("id")
        if key is None:
            continue
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": {"name": "obsidian", "version": "1.0"}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = message.get("params") or {}
            try:
                result = {"content": [{"type": "text", "text": call(str(params.get("name")), params.get("arguments") or {})}]}
            except (ValueError, OSError) as e:
                result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
        else:
            sys.stdout.buffer.write((json.dumps({"jsonrpc": "2.0", "id": key, "error": {"code": -32601, "message": "unknown method"}}) + "\n").encode())
            sys.stdout.buffer.flush()
            continue
        sys.stdout.buffer.write((json.dumps({"jsonrpc": "2.0", "id": key, "result": result}) + "\n").encode())
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
