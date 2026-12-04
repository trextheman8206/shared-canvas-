"""Embedding models: small neural nets that turn text into a list of numbers (a vector), so things that mean the same
come out close together even with different words. That's what search by meaning, memory and RAG (retrieval-augmented
generation: finding the right passages and handing them to the AI) are built on.

They're GGUF files like the chat models, kept in their own folder so they're never offered for chatting. The chosen one
runs in its own llama-server on the processor (the graphics card stays with the chat model), starts when something
first needs it, and stops after a few idle minutes to give the memory back.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import subprocess
import sys
import time
from collections import OrderedDict
from pathlib import Path

import httpx

PORT = 8091
IDLE_SECONDS = 300
BATCH = 32
CACHE = 50_000
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
# Each model wants its own small prefix to say which side of a search a text is on.
PREFIXES = [(re.compile(r"nomic-embed", re.I), "search_query: ", "search_document: "),
            (re.compile(r"\be5\b|multilingual-e5|e5-", re.I), "query: ", "passage: "),
            (re.compile(r"qwen3-embedding", re.I), "Instruct: Given a search query, find passages that answer it\nQuery: ", ""),
            (re.compile(r"embeddinggemma", re.I), "task: search result | query: ", "title: none | text: "),
            (re.compile(r"bge-.*-en|bge-small|bge-base|bge-large", re.I), "Represent this sentence for searching relevant passages: ", "")]
SUGGESTED = [  # small, good, and free to use in an app you sell
    {"repo": "Qwen/Qwen3-Embedding-0.6B-GGUF", "about": "Qwen3 Embedding 0.6B: strong, many languages (Apache 2.0)"},
    {"repo": "nomic-ai/nomic-embed-text-v1.5-GGUF", "about": "Nomic Embed v1.5: quick and light (Apache 2.0)"},
    {"repo": "CompendiumLabs/bge-small-en-v1.5-gguf", "about": "BGE small: tiny and fast, English (MIT)"},
]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))  # vectors are stored normalized, so this is the cosine


def _norm(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def chunks(text: str, size: int = 900, overlap: int = 150) -> list[tuple[int, str]]:
    text = str(text or "")
    step = max(1, size - overlap)
    return [(i, text[i:i + size]) for i in range(0, max(1, len(text)), step) if text[i:i + size].strip()]


class Embeddings:
    """exe: a function giving the llama-server program, or None."""

    def __init__(self, root: Path, exe) -> None:
        self.root = root
        self.exe = exe
        self.proc: subprocess.Popen | None = None
        self.loaded: Path | None = None
        self.used = 0.0
        self.cache: OrderedDict[str, list[float]] = OrderedDict()
        self._lock = asyncio.Lock()
        self._watch: asyncio.Task | None = None

    # -- which models are here --------------------------------------------------------------------
    def installed(self) -> list[dict]:
        if not self.root.exists():
            return []
        chosen = self.active()
        rows = []
        for path in sorted(self.root.rglob("*.gguf")):
            if path.name.endswith(".part"):
                continue
            rows.append({"id": path.relative_to(self.root).as_posix(), "name": path.stem, "size": path.stat().st_size,
                         "active": bool(chosen and chosen == path)})
        return rows

    def _choice_file(self) -> Path:
        return self.root / "choice.json"

    def choose(self, model_id: str) -> None:
        path = self._path(model_id)
        self.root.mkdir(parents=True, exist_ok=True)
        self._choice_file().write_text(json.dumps({"model": path.relative_to(self.root).as_posix()}), "utf-8")
        self.cache.clear()

    def _path(self, model_id: str) -> Path:
        path = (self.root / str(model_id)).resolve()
        if not path.is_relative_to(self.root.resolve()) or path.suffix.lower() != ".gguf" or not path.is_file():
            raise ValueError("That embedding model isn't downloaded.")
        return path

    def active(self) -> Path | None:
        try:
            return self._path(json.loads(self._choice_file().read_text("utf-8"))["model"])
        except (OSError, ValueError, KeyError):
            found = [p for p in sorted(self.root.rglob("*.gguf")) if not p.name.endswith(".part")] if self.root.exists() else []
            return found[0] if found else None

    def delete(self, model_id: str) -> None:
        path = self._path(model_id)
        if self.loaded == path:
            self.stop()
        path.unlink()
        if path.parent != self.root and not any(path.parent.iterdir()):
            path.parent.rmdir()
        self.cache.clear()

    def available(self) -> bool:
        return bool(self.active() and self.exe())

    # -- running it ---------------------------------------------------------------------------------
    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc, self.loaded = None, None

    async def _ensure(self) -> Path:
        model, exe = self.active(), self.exe()
        if not model or not exe:
            raise ValueError("No embedding model yet: get one under Models → Embeddings.")
        if self.proc and self.proc.poll() is None and self.loaded == model:
            return model
        self.stop()
        # On the processor: the chat model keeps the graphics card. --embeddings turns on the /v1/embeddings endpoint.
        # The graphics card is hidden from it, so even a CUDA build takes none of the chat model's (or training's) memory.
        import os
        env = {**os.environ, "CUDA_VISIBLE_DEVICES": "", "GGML_VK_VISIBLE_DEVICES": ""}
        self.proc = subprocess.Popen([str(exe), "-m", str(model), "--embeddings", "--host", "127.0.0.1", "--port", str(PORT), "-ngl", "0",
                                      "-c", "8192", "-b", "8192", "-ub", "8192", "--no-webui"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, env=env)
        self.loaded = model
        async with httpx.AsyncClient(timeout=2) as client:
            for _ in range(120):
                if self.proc.poll() is not None:
                    self.loaded = None
                    raise ValueError("The embedding model wouldn't start. Try another one under Models → Embeddings.")
                try:
                    if (await client.get(f"http://127.0.0.1:{PORT}/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
        if not self._watch or self._watch.done():
            self._watch = asyncio.create_task(self._idle())
        return model

    async def _idle(self) -> None:
        while self.proc and self.proc.poll() is None:
            await asyncio.sleep(30)
            if time.monotonic() - self.used > IDLE_SECONDS and not self._lock.locked():
                self.stop()

    def _prefix(self, model: Path, query: bool) -> str:
        for pattern, q, d in PREFIXES:
            if pattern.search(str(model)):
                return q if query else d
        return ""

    async def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        """Each text as a normalized vector. Already-seen texts come from the cache."""
        async with self._lock:
            model = await self._ensure()
            self.used = time.monotonic()
            prefix = self._prefix(model, query)
            keys = [hashlib.sha1(f"{model.name}|{prefix}|{t}".encode("utf-8", "replace")).hexdigest() for t in texts]
            todo = [(k, prefix + t[:6000]) for k, t in zip(keys, texts) if k not in self.cache]
            async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300)) as client:
                for i in range(0, len(todo), BATCH):
                    part = todo[i:i + BATCH]
                    r = await client.post(f"http://127.0.0.1:{PORT}/v1/embeddings", json={"input": [t for _, t in part], "model": "embed"})
                    r.raise_for_status()
                    for (key, _), row in zip(part, sorted(r.json()["data"], key=lambda d: d["index"])):
                        self.cache[key] = _norm(row["embedding"])
            self.used = time.monotonic()
            while len(self.cache) > CACHE:
                self.cache.popitem(last=False)
            out = []
            for k in keys:
                self.cache.move_to_end(k)
                out.append(self.cache[k])
            return out

    async def rank(self, query: str, passages: list[str], top: int = 10) -> list[tuple[float, int]]:
        """The passages closest in meaning to the query: (score, index), best first."""
        if not passages:
            return []
        q = (await self.embed([query], query=True))[0]
        vectors = await self.embed(passages)
        scored = sorted(((cosine(q, v), i) for i, v in enumerate(vectors)), reverse=True)
        return scored[:top]


async def hybrid(embeddings: Embeddings | None, query: str, rows: list[dict], text_of, keyword_score, top: int = 10, limit: int = 600) -> list[dict]:
    """Words and meaning together: a row scores for sharing words with the question and for meaning the same thing.
    Without an embedding model it's words only, as before. rows: anything; text_of(row) -> its text; keyword_score(row) -> number."""
    scored = [(keyword_score(r), i) for i, r in enumerate(rows)]
    if not embeddings or not embeddings.available() or not rows:
        return [rows[i] for s, i in sorted(scored, reverse=True) if s > 0][:top]
    # Meaning for every passage while there aren't too many (they're cached after the first time), else for the best by words.
    pool = list(range(len(rows))) if len(rows) <= limit else [i for _, i in sorted(scored, reverse=True)[:limit]]
    try:
        ranked = await embeddings.rank(query, [text_of(rows[i]) for i in pool], top=len(pool))
    except (ValueError, httpx.HTTPError):
        return [rows[i] for s, i in sorted(scored, reverse=True) if s > 0][:top]
    best_words = max((s for s, _ in scored), default=0) or 1
    words = dict((i, s) for s, i in scored)
    mixed = sorted(((sim + 0.35 * words.get(pool[j], 0) / best_words, pool[j]) for sim, j in ranked), reverse=True)
    return [{**rows[i], "match": round(s, 3)} for s, i in mixed[:top]]
