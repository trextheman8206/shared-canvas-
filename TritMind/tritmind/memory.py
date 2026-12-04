"""Long-term memory, built from scratch: a JSON file of memories plus a BM25 search index.

Kinds of memory:

* ``lesson``    - something learned from a bug: "next time, do X"        (learning.py)
* ``knowledge`` - facts and techniques from videos, the web or the user    (video.py)
* ``episode``   - a record of one task: what was asked and what happened  (coder.py)
* ``skill``     - working code worth reusing                              (coder.py)
* ``note``      - anything the AI or the user chose to remember           (tools)

Two numbers make memories behave a little like human ones:

* ``strength`` (0..1) - how much the AI trusts the memory. It grows when the memory
  proves useful and fades during ``sleep()``.
* ``salience`` (0..1) - how emotional the moment was when it was stored. Strong
  feelings (being *mad* at a repeated bug, being *proud* of a fix) make a memory
  easier to recall, as they do for people.

Search ranks by BM25 text relevance, weighted by strength, salience and tag overlap.
Tags describe the *kind of project* ("web-backend", "game", "data-science", ...), so
lessons learned on one Flask app come back when the next Flask app is being built.
"""
from __future__ import annotations

import ast
import json
import math
import os
import re
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Iterable

from .textutil import short_id, similarity

KINDS = ("lesson", "knowledge", "episode", "skill", "note")


@dataclass
class MemoryItem:
    id: str
    kind: str
    text: str
    data: dict = field(default_factory=dict)
    tags: list = field(default_factory=list)
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    strength: float = 0.5
    salience: float = 0.0
    uses: int = 0
    source: str = "self"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "MemoryItem":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


# --------------------------------------------------------------------------- tokenizing
STOPWORDS = set(
    """a an and are as at be been but by can could did do does for from had has have how i if in into is it its
    just me my no not of on or our so than that the their them then there these they this to too us was we were
    what when where which while who why will with would you your please make write create using use need want""".split()
)
_TOKEN = re.compile(r"[A-Za-z][a-z]+|[A-Z]+(?![a-z])|\d+|[a-z]+")


def tokenize(text: str) -> list[str]:
    """Code-aware tokens: splits camelCase and snake_case, lowercases, drops stopwords."""
    out = []
    for raw in re.split(r"[^A-Za-z0-9_]+", text or ""):
        raw = raw.strip("_")
        if not raw:
            continue
        parts: list[str] = []
        for chunk in raw.split("_"):
            if chunk:
                parts.extend(_TOKEN.findall(chunk) or [chunk])
        for p in parts:
            p = p.lower()
            if len(p) > 1 and p not in STOPWORDS:
                out.append(p)
        whole = raw.lower()
        if len(parts) > 1 and whole not in STOPWORDS:  # keep the whole identifier too
            out.append(whole)
    return out


class BM25Index:
    """Okapi BM25 ranking, implemented from scratch."""

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs: dict[str, Counter] = {}
        self.lengths: dict[str, int] = {}
        self.df: Counter = Counter()

    def __len__(self) -> int:
        return len(self.docs)

    def add(self, doc_id: str, text: str) -> None:
        if doc_id in self.docs:
            self.remove(doc_id)
        counts = Counter(tokenize(text))
        self.docs[doc_id] = counts
        self.lengths[doc_id] = sum(counts.values())
        self.df.update(counts.keys())

    def remove(self, doc_id: str) -> None:
        counts = self.docs.pop(doc_id, None)
        if counts is None:
            return
        self.lengths.pop(doc_id, None)
        for term in counts:
            self.df[term] -= 1
            if self.df[term] <= 0:
                del self.df[term]

    def search(self, query: str, k: int = 10, allowed: Iterable[str] | None = None) -> list[tuple[str, float]]:
        terms = set(tokenize(query))
        if not terms or not self.docs:
            return []
        n = len(self.docs)
        avgdl = (sum(self.lengths.values()) / n) or 1.0
        allowed_set = set(allowed) if allowed is not None else None
        scores: dict[str, float] = {}
        for term in terms:
            df = self.df.get(term, 0)
            if not df:
                continue
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            for doc_id, counts in self.docs.items():
                if allowed_set is not None and doc_id not in allowed_set:
                    continue
                tf = counts.get(term, 0)
                if not tf:
                    continue
                dl = self.lengths[doc_id]
                scores[doc_id] = scores.get(doc_id, 0.0) + idf * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * dl / avgdl))
        return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:k]


# --------------------------------------------------------------------------- project tags
PROJECT_TAGS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # tag: (imports that imply it, words/phrases that imply it)
    "web-backend": (("flask", "fastapi", "django", "starlette", "aiohttp", "uvicorn", "bottle", "tornado"), ("rest api", "api endpoint", "web server", "backend", "route", "endpoint")),
    "web-frontend": (("streamlit", "gradio", "dash"), ("html", "css", "javascript", "web page", "website", "frontend", "react")),
    "game": (("pygame", "arcade", "pyglet", "ursina", "panda3d"), ("game", "sprite", "player", "level", "score", "snake game", "tic tac toe")),
    "data-science": (("pandas", "numpy", "matplotlib", "seaborn", "scipy", "plotly", "polars"), ("dataframe", "csv", "plot", "chart", "statistics", "data analysis", "dataset")),
    "machine-learning": (("torch", "tensorflow", "keras", "sklearn", "transformers", "jax", "xgboost"), ("neural network", "train a model", "machine learning", "deep learning", "classifier", "regression model")),
    "web-scraping": (("bs4", "scrapy", "selenium", "playwright", "lxml"), ("scrape", "scraper", "crawl", "crawler", "parse html")),
    "gui": (("tkinter", "pyqt5", "pyqt6", "pyside6", "kivy", "wx", "customtkinter"), ("gui", "window", "button", "desktop app")),
    "cli": (("argparse", "click", "typer", "fire"), ("command line", "command-line", "cli", "terminal tool")),
    "database": (("sqlite3", "sqlalchemy", "psycopg2", "psycopg", "pymongo", "redis", "peewee"), ("database", "sql", "query", "table schema")),
    "async": (("asyncio", "trio", "anyio"), ("async", "await", "concurrent", "coroutine")),
    "bot": (("discord", "telegram", "slack_sdk", "tweepy"), ("bot", "chatbot")),
    "networking": (("socket", "http.server", "socketserver", "websockets", "paramiko"), ("socket", "tcp", "udp", "network", "websocket")),
    "web-requests": (("requests", "httpx", "urllib", "aiohttp"), ("http request", "download", "api call", "fetch url")),
    "algorithms": ((), ("sort", "binary search", "graph", "dynamic programming", "recursion", "recursive", "algorithm", "leetcode", "linked list", "tree", "stack", "queue", "fibonacci", "prime")),
    "file-io": (("pathlib", "shutil", "glob", "csv", "json"), ("file", "folder", "directory", "read", "write", "save", "load")),
    "text-processing": (("re", "string", "difflib", "nltk", "spacy"), ("regex", "parse", "text", "string", "word count", "palindrome")),
    "math": (("math", "fractions", "decimal", "sympy", "statistics"), ("math", "equation", "factorial", "calculate", "calculator")),
    "testing": (("pytest", "unittest", "hypothesis"), ("unit test", "test case", "pytest")),
    "automation": (("pyautogui", "schedule", "keyboard", "mouse"), ("automate", "automation", "schedule")),
    "image": (("PIL", "cv2", "imageio", "skimage"), ("image", "photo", "picture", "pixel")),
    "audio": (("pydub", "librosa", "soundfile", "pyaudio", "wave"), ("audio", "sound", "music", "wav", "mp3")),
    "security": (("hashlib", "secrets", "cryptography", "jwt", "bcrypt"), ("password", "encrypt", "hash", "token", "auth")),
}


def _imports(code: str) -> set[str]:
    mods: set[str] = set()
    try:
        tree = ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                mods.add(node.module)
    except SyntaxError:
        mods.update(re.findall(r"^\s*(?:from|import)\s+([A-Za-z_][\w.]*)", code or "", re.M))
    tops = {m.split(".")[0] for m in mods}
    return mods | tops


def detect_tags(text: str = "", code: str = "") -> list[str]:
    """Guess the kind of project from a task description and/or code.

    Returns project tags (e.g. ``"web-backend"``, ``"game"``) plus ``"lib:<name>"``
    for every top-level module the code imports, and ``"python"`` when code is given.
    """
    low = f" {(text or '').lower()} "
    imports = _imports(code) if code else set()
    tags: set[str] = set()
    for tag, (mods, words) in PROJECT_TAGS.items():
        if imports & set(mods):
            tags.add(tag)
            continue
        if any(re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", low) for w in words):
            tags.add(tag)
    for word in re.findall(r"\b(flask|fastapi|django|pygame|pandas|numpy|torch|tkinter|discord|selenium|requests|sqlite3?|matplotlib)\b", low):
        tags.add("lib:" + ("sqlite3" if word.startswith("sqlite") else word))
    for mod in imports:
        if "." not in mod:
            tags.add("lib:" + mod)
    if code:
        tags.add("python")
    return sorted(tags)


# --------------------------------------------------------------------------- the store
class MemoryStore:
    """Persistent memories with ranked search. ``data_dir=None`` keeps everything in RAM."""

    def __init__(self, data_dir: str | None = None, filename: str = "memory.json", autosave: bool = True):
        self.data_dir = data_dir
        self.file = os.path.join(data_dir, filename) if data_dir else None
        self.autosave = autosave and self.file is not None
        self.items: dict[str, MemoryItem] = {}
        self.index = BM25Index()
        self._lock = threading.RLock()
        if self.file and os.path.exists(self.file):
            self.load()

    # ---------------------------------------------------------------- basics
    def __len__(self) -> int:
        return len(self.items)

    def __contains__(self, item_id: object) -> bool:
        return item_id in self.items

    def _index_text(self, item: MemoryItem) -> str:
        return " ".join([item.text, " ".join(item.tags), json.dumps(item.data, ensure_ascii=False)[:2000]])

    def add(
        self,
        kind: str,
        text: str,
        data: dict | None = None,
        tags: list[str] | None = None,
        strength: float = 0.5,
        salience: float = 0.0,
        source: str = "self",
        dedupe: bool = True,
    ) -> MemoryItem:
        """Store a memory. A near-duplicate of the same kind is reinforced instead of copied."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        text = (text or "").strip()
        if not text:
            raise ValueError("memory text is empty")
        tags = sorted({t for t in (tags or []) if t})
        with self._lock:
            if dedupe:
                for existing in self.items.values():
                    if existing.kind == kind and similarity(existing.text, text) >= 0.9:
                        existing.uses += 1
                        existing.strength = min(1.0, existing.strength + 0.1 * (1 - existing.strength))
                        existing.salience = max(existing.salience, salience)
                        existing.tags = sorted(set(existing.tags) | set(tags))
                        if data:
                            existing.data.update(data)
                        existing.updated = time.time()
                        self.index.add(existing.id, self._index_text(existing))
                        self._maybe_save()
                        return existing
            item = MemoryItem(
                id=short_id(kind[:3] + "_"),
                kind=kind,
                text=text,
                data=dict(data or {}),
                tags=tags,
                strength=max(0.0, min(1.0, strength)),
                salience=max(0.0, min(1.0, salience)),
                source=source,
            )
            self.items[item.id] = item
            self.index.add(item.id, self._index_text(item))
            self._maybe_save()
            return item

    def get(self, item_id: str) -> MemoryItem | None:
        return self.items.get(item_id)

    def update(self, item_id: str, **changes: Any) -> MemoryItem:
        with self._lock:
            item = self.items[item_id]
            for key, value in changes.items():
                if key == "data" and isinstance(value, dict):
                    item.data.update(value)
                elif key == "tags":
                    item.tags = sorted(set(value))
                elif hasattr(item, key) and key not in ("id", "created"):
                    setattr(item, key, value)
            item.strength = max(0.0, min(1.0, item.strength))
            item.salience = max(0.0, min(1.0, item.salience))
            item.updated = time.time()
            self.index.add(item.id, self._index_text(item))
            self._maybe_save()
            return item

    def delete(self, item_id: str) -> bool:
        with self._lock:
            if self.items.pop(item_id, None) is None:
                return False
            self.index.remove(item_id)
            self._maybe_save()
            return True

    def all(self, kind: str | None = None) -> list[MemoryItem]:
        return sorted((i for i in self.items.values() if kind is None or i.kind == kind), key=lambda i: i.created)

    # ---------------------------------------------------------------- strength
    def touch(self, item_id: str) -> None:
        with self._lock:
            item = self.items.get(item_id)
            if item:
                item.uses += 1
                item.updated = time.time()
                self._maybe_save()

    def reinforce(self, item_id: str, amount: float = 0.15) -> float:
        """Move strength toward 1 by ``amount`` of the remaining gap; returns the new strength."""
        with self._lock:
            item = self.items[item_id]
            item.strength = min(1.0, item.strength + amount * (1 - item.strength))
            item.updated = time.time()
            self._maybe_save()
            return item.strength

    def weaken(self, item_id: str, amount: float = 0.15) -> float:
        with self._lock:
            item = self.items[item_id]
            item.strength = max(0.0, item.strength - amount * item.strength)
            item.updated = time.time()
            self._maybe_save()
            return item.strength

    def decay(self, factor: float = 0.98, kinds: Iterable[str] | None = None, floor: float = 0.05) -> int:
        """Fade unused memories a little (what ``sleep()`` does). Returns how many changed."""
        kinds = set(kinds) if kinds else None
        changed = 0
        with self._lock:
            for item in self.items.values():
                if kinds and item.kind not in kinds:
                    continue
                new = max(floor, item.strength * factor)
                if new != item.strength:
                    item.strength = new
                    changed += 1
            self._maybe_save()
        return changed

    # ---------------------------------------------------------------- search
    def search(
        self,
        query: str,
        kind: str | list[str] | None = None,
        tags: list[str] | None = None,
        k: int = 5,
        min_score: float = 0.0,
    ) -> list[tuple[MemoryItem, float]]:
        """Best memories for ``query`` as ``(item, score)``, highest first."""
        kinds = {kind} if isinstance(kind, str) else set(kind) if kind else None
        allowed = [i for i, it in self.items.items() if kinds is None or it.kind in kinds]
        if not allowed:
            return []
        want = set(tags or [])
        project_want = {t for t in want if not t.startswith("lib:") and t != "python"}
        hits = self.index.search(query, k=max(k * 4, 20), allowed=allowed)
        results = []
        for item_id, bm25 in hits:
            item = self.items[item_id]
            overlap = len(want & set(item.tags))
            project_overlap = len(project_want & set(item.tags))
            score = bm25 * (0.6 + 0.4 * item.strength) * (1 + 0.5 * item.salience) * (1 + 0.25 * min(overlap, 4) + 0.25 * min(project_overlap, 2))
            if score >= min_score:
                results.append((item, score))
        results.sort(key=lambda r: r[1], reverse=True)
        return results[:k]

    # ---------------------------------------------------------------- persistence
    def _maybe_save(self) -> None:
        if self.autosave:
            self.save()

    def save(self, path: str | None = None) -> str | None:
        path = path or self.file
        if not path:
            return None
        with self._lock:
            payload = {"version": 1, "saved": time.time(), "items": [i.to_dict() for i in self.items.values()]}
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        return path

    def load(self, path: str | None = None) -> int:
        path = path or self.file
        if not path or not os.path.exists(path):
            return 0
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
        with self._lock:
            self.items.clear()
            self.index = BM25Index()
            for d in payload.get("items", []):
                item = MemoryItem.from_dict(d)
                self.items[item.id] = item
                self.index.add(item.id, self._index_text(item))
        return len(self.items)

    def stats(self) -> dict:
        by_kind = Counter(i.kind for i in self.items.values())
        return {"total": len(self.items), "by_kind": dict(by_kind), "file": self.file}

    def export_json(self) -> str:
        return json.dumps([i.to_dict() for i in self.all()], ensure_ascii=False, indent=1)
