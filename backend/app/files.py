"""File operations for the agent, confined to the user's own folders.

Paths must resolve inside an allowed root (Desktop, Documents, Downloads, Pictures, Videos, Music
by default; `file_roots` in config.json overrides). Deletes go to the Recycle Bin, never permanent.
Which actions need the human's approval is decided by the agent, not here.
Security additions (guard.py): secrets, the app's private data, its own code and run-at-startup places are off limits
to the AI even inside an allowed root, and text read from files is labelled as outside content and scanned for hidden
instructions, so a planted file can't give the AI orders.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from . import guard

ACTIONS = ["list", "search", "read_text", "write_text", "make_dir", "copy", "move", "delete", "open", "json_read", "json_write"]
READ_ONLY = {"list", "search"}         # never need approval
ALWAYS_ASK = {"delete"}                # need approval at every level, Full access included
MAX_READ = 100_000
MAX_LIST = 200


class FileError(Exception):
    pass


def default_roots() -> list[Path]:
    home = Path.home()
    names = ["Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music"]
    candidates = [home / n for n in names] + [home / "OneDrive" / n for n in names]
    if sys.platform == "win32":  # the real Desktop/Documents may be redirected (e.g. to OneDrive)
        import ctypes
        for csidl in (0x10, 0x05, 0x27, 0x0E, 0x0D):  # desktop, documents, pictures, videos, music
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0:
                candidates.append(Path(buf.value))
    seen, roots = set(), []
    for p in candidates:
        if p.is_dir() and (r := p.resolve()) not in seen:
            seen.add(r)
            roots.append(r)
    return roots


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


class Files:
    def __init__(self, roots: list[str] | None = None) -> None:
        self.roots = [Path(os.path.expandvars(os.path.expanduser(r))).resolve() for r in roots] if roots \
            else default_roots()

    def describe_roots(self) -> str:
        return ", ".join(str(r) for r in self.roots)

    def resolve(self, raw: str, must_exist: bool = False) -> Path:
        if not raw or not str(raw).strip():
            raise FileError("a path is required")
        p = Path(os.path.expandvars(os.path.expanduser(str(raw).strip().strip('"'))))
        if not p.is_absolute():
            p = self.roots[0] / p  # relative paths start at the first root (the Desktop)
        p = p.resolve()
        if not any(p == r or p.is_relative_to(r) for r in self.roots):
            raise FileError(f"{p} is outside the folders the agent may use ({self.describe_roots()})")
        if must_exist and not p.exists():
            raise FileError(f"{p} does not exist")
        return p

    @staticmethod
    def _guard(p: Path, write: bool, action: str) -> None:
        why = guard.blocked(p, write)
        if why:
            guard.log("file_blocked", action=action, path=str(p), why=why)
            raise FileError(f"refusing to {action.replace('_', ' ')} {p}: {why}. Ask the person to do this themselves.")

    def _not_root(self, p: Path) -> None:
        if p in self.roots:
            raise FileError(f"refusing to change {p} itself — it is one of the allowed root folders")

    # ------------------------------------------------------------------------------------------
    def makes_folder(self, action: str, args: dict) -> bool:
        """Would this create a folder? Making one, writing a file into one that isn't there yet, or copying a folder.
        Those ask first, like a delete does, on every level below Full access."""
        try:
            if action == "make_dir":
                return not self.resolve(args.get("path")).exists()
            if action == "write_text":
                return not self.resolve(args.get("path")).parent.exists()
            if action == "copy":
                return self.resolve(args.get("path"), must_exist=True).is_dir()
        except FileError:
            return False  # the action itself reports the problem
        return False

    def run(self, action: str, args: dict) -> dict:
        if action not in ACTIONS:
            raise FileError(f"unknown action {action!r}; use one of {', '.join(ACTIONS)}")
        return getattr(self, f"_{action}")(args)

    def _list(self, a):
        p = self.resolve(a.get("path") or str(self.roots[0]), must_exist=True)
        if not p.is_dir():
            raise FileError(f"{p} is not a folder")
        entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        out = []
        for e in entries[:MAX_LIST]:
            try:
                st = e.stat()
                out.append({"name": e.name, "type": "folder" if e.is_dir() else "file",
                            "size": None if e.is_dir() else _size(st.st_size),
                            "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")})
            except OSError:
                continue
        return {"path": str(p), "entries": out, "truncated": len(entries) > MAX_LIST}

    def _search(self, a):
        base = self.resolve(a.get("path") or str(self.roots[0]), must_exist=True)
        pattern = str(a.get("pattern") or "*")
        if not any(ch in pattern for ch in "*?["):
            pattern = f"*{pattern}*"
        hits, t0 = [], time.monotonic()
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for name in dirnames + filenames:
                if fnmatch.fnmatch(name.lower(), pattern.lower()):
                    hits.append(str(Path(dirpath) / name))
            if len(hits) >= MAX_LIST or time.monotonic() - t0 > 5:
                break
        return {"base": str(base), "pattern": pattern, "matches": hits[:MAX_LIST]}

    def _read_text(self, a):
        p = self.resolve(a.get("path"), must_exist=True)
        self._guard(p, False, "read_text")
        from .doc_text import DOCS, PICTURES, DocError, text_of
        if p.suffix.lower() in (DOCS | PICTURES) - {".csv", ".json", ".xml", ".html", ".htm"}:  # PDFs, Word, slides, sheets, pictures of text
            try:
                found = text_of(p)
            except DocError as e:
                raise FileError(str(e))
            text = found["text"][:MAX_READ]
            result = {"path": str(p), "read_with": found["how"], "content": text, "cut_off": len(found["text"]) > MAX_READ}
            return guard.label(result, text, f"file {p}")
        if p.stat().st_size > MAX_READ:
            raise FileError(f"{p.name} is {_size(p.stat().st_size)}; only files up to {_size(MAX_READ)} can be read")
        try:
            text = p.read_text("utf-8")
        except UnicodeDecodeError:
            raise FileError(f"{p.name} is not a text file")
        return guard.label({"path": str(p), "content": text}, text, f"file {p}")

    def _write_text(self, a):
        p = self.resolve(a.get("path"))
        self._guard(p, True, "write_text")
        if p.exists() and not a.get("overwrite"):
            raise FileError(f"{p} already exists; set overwrite to true to replace it")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(a.get("content", "")), "utf-8")
        return {"path": str(p), "written": _size(p.stat().st_size)}

    def _json_read(self, a):
        """A .json file's value at a path (`at`), or its shape (`summary`), without reading it all into the chat."""
        from . import jsontools
        p = self.resolve(a.get("path"), must_exist=True)
        self._guard(p, False, "json_read")
        if p.stat().st_size > jsontools.MAX_TEXT:
            raise FileError(f"{p.name} is {_size(p.stat().st_size)}; JSON files up to {_size(jsontools.MAX_TEXT)} can be read")
        try:
            data = jsontools.parse(p.read_text("utf-8-sig"))
            if a.get("summary"):
                return {"path": str(p), "summary": jsontools.summary(jsontools.get(data, str(a.get("at") or "")))}
            value = jsontools.get(data, str(a.get("at") or ""))
        except (jsontools.JsonError, UnicodeDecodeError) as e:
            raise FileError(f"{p.name}: {e}")
        text = json.dumps(value, ensure_ascii=False)
        if len(text) > MAX_READ:
            raise FileError(f"That part is {_size(len(text))}; ask for a smaller part with `at`, or for its summary")
        return guard.label({"path": str(p), "at": a.get("at") or "", "value": value}, text, f"file {p}")

    def _json_write(self, a):
        """Change a .json file at a path: `op` set (value), delete, or merge (value). Kept in the file's own indent."""
        from . import jsontools
        p = self.resolve(a.get("path"), must_exist=True)
        self._guard(p, True, "json_write")
        raw = p.read_text("utf-8-sig")
        op, at = str(a.get("op") or "set"), str(a.get("at") or "")
        try:
            data = jsontools.parse(raw)
            if op == "delete":
                data = jsontools.delete(data, at)
            elif op == "merge":
                data = jsontools.set_value(data, at, jsontools.merge(jsontools.get(data, at) if at else data, jsontools.value_of(a.get("value"))))
            elif op == "set":
                data = jsontools.set_value(data, at, jsontools.value_of(a.get("value")))
            else:
                raise FileError("op must be set, delete or merge")
        except jsontools.JsonError as e:
            raise FileError(f"{p.name}: {e}")
        found = re.search(r"\n([ \t]+)\S", raw)
        indent = None if "\n" not in raw.strip() else (len(found.group(1).expandtabs(4)) if found else 2)
        p.write_text(jsontools.dumps(data, indent) + ("\n" if raw.endswith("\n") else ""), "utf-8")
        return {"path": str(p), "changed": f"{op} {at or 'the whole file'}"}

    def _make_dir(self, a):
        p = self.resolve(a.get("path"))
        self._guard(p, True, "make_dir")
        p.mkdir(parents=True, exist_ok=True)
        return {"path": str(p), "created": True}

    def _copy(self, a):
        src, dst = self.resolve(a.get("path"), must_exist=True), self.resolve(a.get("to"))
        self._guard(src, False, "copy")
        if dst.is_dir():
            dst = dst / src.name
        self._guard(dst, True, "copy")
        if dst.exists():
            raise FileError(f"{dst} already exists")
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, dst)
        return {"from": str(src), "to": str(dst)}

    def _move(self, a):
        src, dst = self.resolve(a.get("path"), must_exist=True), self.resolve(a.get("to"))
        self._not_root(src)
        self._guard(src, True, "move")
        if dst.is_dir():
            dst = dst / src.name
        self._guard(dst, True, "move")
        if dst.exists():
            raise FileError(f"{dst} already exists")
        shutil.move(str(src), str(dst))
        return {"from": str(src), "to": str(dst)}

    def _delete(self, a):
        from send2trash import send2trash
        p = self.resolve(a.get("path"), must_exist=True)
        self._not_root(p)
        self._guard(p, True, "delete")
        send2trash(str(p))
        return {"path": str(p), "deleted": "moved to the Recycle Bin (restorable)"}

    def _open(self, a):
        p = self.resolve(a.get("path"), must_exist=True)
        self._guard(p, True, "open")
        os.startfile(str(p)) if sys.platform == "win32" else None
        return {"path": str(p), "opened": True}
