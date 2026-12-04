"""The Files screen: look through everything in your user folder and your other drives, preview it, and tidy it up.

Fast on purpose: folders are read with os.scandir (no extra lookups per file), long folders come a page at a time,
picture thumbnails are made once and kept on disk, and videos, music and PDFs stream straight from the file (the
browser asks for just the part it's showing). Nothing changes without you doing it; deleting goes to the Recycle Bin.
Only this laptop, signed in, can use it.
"""
from __future__ import annotations

import hashlib
import mimetypes
import os
import shutil
import string
import sys
import time
import zipfile
from pathlib import Path

PAGE = 400
TEXT_PREVIEW = 200_000
THUMB = 256
SEARCH_SECONDS = 8
SEARCH_LIMIT = 300
CONTENT_MAX = 2_000_000  # look inside text files up to 2 MB when searching for words in them
KINDS = {"image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svg", ".heic", ".avif"},
         "video": {".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v", ".wmv"},
         "audio": {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".opus", ".wma"},
         "pdf": {".pdf"},
         "document": {".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".odt", ".rtf", ".epub"},
         "code": {".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".css", ".json", ".gd", ".cs", ".cpp", ".c", ".h", ".java", ".rs", ".go", ".sh", ".ps1", ".bat", ".yml", ".yaml", ".toml", ".xml", ".sql"},
         "text": {".txt", ".md", ".csv", ".log", ".ini", ".cfg", ".srt", ".vtt"},
         "archive": {".zip", ".7z", ".rar", ".tar", ".gz"},
         "app": {".exe", ".msi", ".lnk", ".appx"},
         "3d": {".obj", ".glb", ".gltf", ".fbx", ".blend", ".stl", ".ply"}}
KIND_OF = {ext: kind for kind, exts in KINDS.items() for ext in exts}
PROTECTED = ("appdata", "windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information")


class FileManagerError(Exception):
    pass


def known_folder(csidl: int | None) -> Path | None:
    """Where Windows really keeps Desktop, Documents, Pictures… (often moved into OneDrive)."""
    if csidl is None or sys.platform != "win32":
        return None
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.WinDLL("shell32").SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
        return Path(buf.value).resolve()
    return None


def kind_of(path: Path, is_dir: bool = False) -> str:
    return "folder" if is_dir else KIND_OF.get(path.suffix.lower(), "file")


class FileManager:
    def __init__(self, home: Path, cache: Path) -> None:
        self.home = home.resolve()
        self.cache = cache

    # -- where you may look ---------------------------------------------------------------------
    def roots(self) -> list[Path]:
        """Your user folder, and every other drive except Windows' own."""
        roots = [self.home]
        if sys.platform == "win32":
            system = Path(os.environ.get("SystemDrive", "C:") + "\\").resolve()
            for letter in string.ascii_uppercase:
                drive = Path(f"{letter}:\\")
                if drive.exists() and drive.resolve() != system:
                    roots.append(drive)
        return roots

    def resolve(self, raw: str) -> Path:
        p = Path(os.path.expandvars(os.path.expanduser(str(raw or self.home)))).resolve()
        if not any(p == r or p.is_relative_to(r) for r in self.roots()):
            raise FileManagerError("That's outside your user folder and drives.")
        return p

    def _changeable(self, p: Path) -> Path:
        """Changing (rename, move, delete) is for your own things: not a root, and not app or Windows data."""
        if p in self.roots():
            raise FileManagerError("That's one of the main folders, so it can't be changed here.")
        rel = p.relative_to(next(r for r in self.roots() if p.is_relative_to(r)))
        if rel.parts and rel.parts[0].lower() in PROTECTED:
            raise FileManagerError("That's app or Windows data, so it's only for looking at here.")
        return p

    def places(self) -> list[dict]:
        """The left-hand list: your main folders, then drives with their free space."""
        out, seen = [], set()
        for name, icon, csidl in (("Desktop", "🖥", 0x10), ("Documents", "📄", 0x05), ("Downloads", "⬇", None), ("Pictures", "🖼", 0x27),
                                  ("Videos", "🎬", 0x0E), ("Music", "🎵", 0x0D), ("OneDrive", "☁", None)):
            p = known_folder(csidl) or self.home / name  # Windows may keep them somewhere else, like inside OneDrive
            if not p.is_dir() and (self.home / "OneDrive" / name).is_dir():
                p = self.home / "OneDrive" / name
            if p.is_dir() and p not in seen:
                seen.add(p)
                out.append({"name": name, "path": str(p), "icon": icon})
        try:
            usage = shutil.disk_usage(self.home)
            out.append({"name": self.home.name, "path": str(self.home), "icon": "🏠", "free": usage.free, "total": usage.total})
        except OSError:
            out.append({"name": self.home.name, "path": str(self.home), "icon": "🏠"})
        for root in self.roots()[1:]:
            try:
                usage = shutil.disk_usage(root)
                out.append({"name": f"Drive {str(root)[:2]}", "path": str(root), "icon": "💽", "free": usage.free, "total": usage.total})
            except OSError:
                continue
        return out

    # -- looking ----------------------------------------------------------------------------------
    def list(self, raw: str, sort: str = "name", page: int = 0, hidden: bool = False) -> dict:
        p = self.resolve(raw)
        if not p.is_dir():
            raise FileManagerError("That isn't a folder.")
        rows = []
        try:
            with os.scandir(p) as it:
                for e in it:
                    if not hidden and (e.name.startswith(".") or e.name.lower() in ("desktop.ini", "thumbs.db", "ntuser.dat")):
                        continue
                    try:
                        is_dir = e.is_dir(follow_symlinks=False)
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if sys.platform == "win32" and not hidden and getattr(st, "st_file_attributes", 0) & 0x2:  # hidden by Windows
                        continue
                    rows.append({"name": e.name, "path": e.path, "kind": kind_of(Path(e.name), is_dir), "size": None if is_dir else st.st_size,
                                 "modified": st.st_mtime})
        except PermissionError:
            raise FileManagerError("Windows won't let the app look in that folder.") from None
        key = {"name": lambda r: (r["kind"] != "folder", r["name"].lower()), "newest": lambda r: (r["kind"] != "folder", -r["modified"]),
               "biggest": lambda r: (r["kind"] != "folder", -(r["size"] or 0)), "kind": lambda r: (r["kind"], r["name"].lower())}.get(sort)
        rows.sort(key=key or (lambda r: r["name"].lower()))
        start = max(0, page) * PAGE
        crumbs, walk = [], p
        while True:
            crumbs.append({"name": walk.name or str(walk), "path": str(walk)})
            if walk in self.roots() or walk.parent == walk:
                break
            walk = walk.parent
        return {"path": str(p), "crumbs": crumbs[::-1], "entries": rows[start:start + PAGE], "total": len(rows), "page": page,
                "more": start + PAGE < len(rows), "parent": str(p.parent) if p not in self.roots() else None}

    def info(self, raw: str) -> dict:
        p = self.resolve(raw)
        st = p.stat()
        out = {"path": str(p), "name": p.name, "kind": kind_of(p, p.is_dir()), "size": st.st_size if p.is_file() else None,
               "modified": st.st_mtime, "created": st.st_ctime, "mime": mimetypes.guess_type(p.name)[0] or ""}
        if p.is_file() and out["kind"] in ("text", "code") and st.st_size:
            with p.open("rb") as f:
                raw_bytes = f.read(TEXT_PREVIEW)
            out["text"] = raw_bytes.decode("utf-8", "replace")
            out["cut_off"] = st.st_size > TEXT_PREVIEW
        return out

    def thumbnail(self, raw: str) -> Path:
        """A small picture of a picture, made once and kept (keyed by the file and when it last changed)."""
        p = self.resolve(raw)
        if kind_of(p) != "image" or p.suffix.lower() == ".svg":
            raise FileManagerError("No thumbnail for that.")
        st = p.stat()
        key = hashlib.sha1(f"{p}|{st.st_mtime_ns}|{st.st_size}".encode("utf-8", "replace")).hexdigest()
        out = self.cache / key[:2] / f"{key}.webp"
        if not out.exists():
            from PIL import Image, ImageOps
            out.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(p) as img:
                img.draft("RGB", (THUMB * 2, THUMB * 2))  # JPEGs decode at a smaller size: much faster for big photos
                small = ImageOps.exif_transpose(img)
                small.thumbnail((THUMB, THUMB))
                small.convert("RGB").save(out, "WEBP", quality=75, method=4)
        return out

    def folder_size(self, raw: str, seconds: float = 10) -> dict:
        """How big each thing in a folder is, biggest first. The folders inside are measured side by side (the disk can
        answer several at once), and it stops after a few seconds and says so."""
        from concurrent.futures import ThreadPoolExecutor
        p = self.resolve(raw)
        t0 = time.monotonic()
        with os.scandir(p) as it:
            items = list(it)
        state = {"partial": False}

        def measure(e) -> dict | None:
            total, files = 0, 0
            try:
                if not e.is_dir(follow_symlinks=False):
                    return {"name": e.name, "path": e.path, "size": e.stat(follow_symlinks=False).st_size, "files": 1}
                stack = [e.path]
                while stack:
                    if time.monotonic() - t0 > seconds:
                        state["partial"] = True
                        break
                    try:
                        with os.scandir(stack.pop()) as inner:
                            for f in inner:
                                if f.is_dir(follow_symlinks=False):
                                    stack.append(f.path)
                                else:
                                    total += f.stat(follow_symlinks=False).st_size
                                    files += 1
                    except OSError:
                        continue
            except OSError:
                return None
            return {"name": e.name, "path": e.path, "size": total, "files": files}
        with ThreadPoolExecutor(8) as pool:
            rows = [r for r in pool.map(measure, items) if r]
        partial = state["partial"]
        rows.sort(key=lambda r: -r["size"])
        return {"path": str(p), "rows": rows[:100], "total": sum(r["size"] for r in rows), "partial": partial,
                "seconds": round(time.monotonic() - t0, 2)}

    def search(self, raw: str, words: str, inside: bool = False) -> dict:
        """By name (fast), or also by the words inside text files. Stops at 300 hits or a few seconds."""
        base = self.resolve(raw)
        needle = str(words or "").strip().lower()
        if not needle:
            raise FileManagerError("Search for what?")
        t0, hits, looked = time.monotonic(), [], 0
        stack = [str(base)]
        while stack and len(hits) < SEARCH_LIMIT and time.monotonic() - t0 < SEARCH_SECONDS:
            try:
                with os.scandir(stack.pop()) as it:
                    for e in it:
                        looked += 1
                        name = e.name.lower()
                        if name.startswith(".") or name in ("node_modules", "__pycache__", "$recycle.bin", "appdata"):
                            continue
                        is_dir = e.is_dir(follow_symlinks=False)
                        if is_dir:
                            stack.append(e.path)
                        found = needle in name
                        if not found and inside and not is_dir and KIND_OF.get(Path(name).suffix) in ("text", "code"):
                            try:
                                if e.stat().st_size <= CONTENT_MAX:
                                    with open(e.path, "rb") as f:
                                        found = needle.encode() in f.read().lower()
                            except OSError:
                                pass
                        if found:
                            hits.append({"name": e.name, "path": e.path, "kind": kind_of(Path(e.name), is_dir), "folder": str(Path(e.path).parent)})
                            if len(hits) >= SEARCH_LIMIT:
                                break
            except OSError:
                continue
        return {"hits": hits, "looked_at": looked, "seconds": round(time.monotonic() - t0, 2),
                "stopped_early": bool(stack) and (len(hits) >= SEARCH_LIMIT or time.monotonic() - t0 >= SEARCH_SECONDS)}

    # -- changing (always your own action) ------------------------------------------------------------
    def rename(self, raw: str, new_name: str) -> str:
        p = self._changeable(self.resolve(raw))
        new_name = str(new_name or "").strip()
        if not new_name or any(c in new_name for c in '\\/:*?"<>|') or new_name in (".", ".."):
            raise FileManagerError("That name can't have \\ / : * ? \" < > | in it.")
        target = p.with_name(new_name)
        if target.exists():
            raise FileManagerError("Something with that name is already there.")
        p.rename(target)
        return str(target)

    def new_folder(self, raw: str, name: str) -> str:
        parent = self.resolve(raw)
        target = parent / str(name or "New folder").strip()
        self._changeable(target)
        n = 2
        while target.exists():
            target = parent / f"{name or 'New folder'} ({n})"
            n += 1
        target.mkdir()
        return str(target)

    def transfer(self, paths: list[str], to: str, copy: bool) -> list[str]:
        dest = self.resolve(to)
        if not dest.is_dir():
            raise FileManagerError("Pick a folder to put them in.")
        self._changeable(dest / "x")
        done = []
        for raw in paths[:500]:
            src = self.resolve(raw)
            if not copy:
                self._changeable(src)
            target = dest / src.name
            if target.exists():
                stem, n = target.stem, 2
                while target.exists():
                    target = dest / f"{stem} ({n}){src.suffix if src.is_file() else ''}"
                    n += 1
            if copy:
                (shutil.copytree if src.is_dir() else shutil.copy2)(src, target)
            else:
                shutil.move(str(src), str(target))
            done.append(str(target))
        return done

    def recycle(self, paths: list[str]) -> int:
        from send2trash import send2trash
        count = 0
        for raw in paths[:1000]:
            send2trash(str(self._changeable(self.resolve(raw))))
            count += 1
        return count

    def zip(self, paths: list[str], name: str) -> str:
        files = [self.resolve(r) for r in paths[:2000]]
        if not files:
            raise FileManagerError("Choose what to zip.")
        target = files[0].parent / (str(name or "Archive").removesuffix(".zip") + ".zip")
        self._changeable(target)
        n = 2
        while target.exists():
            target = target.with_name(f"{name or 'Archive'} ({n}).zip")
            n += 1
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                if f.is_dir():
                    for sub in f.rglob("*"):
                        if sub.is_file():
                            z.write(sub, str(sub.relative_to(f.parent)))
                else:
                    z.write(f, f.name)
        return str(target)

    def open(self, raw: str, reveal: bool = False) -> None:
        p = self.resolve(raw)
        if sys.platform == "win32":
            import subprocess
            if reveal:
                subprocess.Popen(["explorer.exe", "/select,", str(p)])
            else:
                os.startfile(str(p))  # noqa: S606 — the person pressed Open on their own file
