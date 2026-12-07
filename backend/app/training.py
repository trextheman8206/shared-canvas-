"""Finding datasets and retraining a model, all from inside the app.

Datasets come from Hugging Face's public listings, as plain rows of data. Nothing a dataset or model repository
ships as code is ever run. Training happens in its own Python, downloaded the first time, so these big libraries
never slow the app down. The finished model goes in with the others, ready to pick.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlparse

import httpx

HF = "https://huggingface.co"
ROWS = "https://datasets-server.huggingface.co"
REPO = re.compile(r"[A-Za-z0-9][\w.-]*(?:/[\w.-]+)?")
CONFIG = re.compile(r"[\w.\- ]{1,100}")
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
LLAMA_TAG = "b12081"
PACKAGES = ["transformers", "peft", "accelerate", "safetensors", "sentencepiece", "protobuf", "gguf", "numpy", "tiktoken", "pillow", "diffusers", "pyarrow"]
EXTRAS = {"PIL": "pillow", "diffusers": "diffusers", "pyarrow": "pyarrow"}  # added since the first version, for setups from before
MAX_MEDIA_ROWS = 2000
MEDIA_HOSTS = re.compile(r"(^|\.)(huggingface\.co|hf\.co)$")
MEDIA_SUFFIX = re.compile(r"\.(jpe?g|png|webp|gif|bmp|wav|mp3|flac|ogg|m4a|mp4|webm|mov|avi|mkv)$", re.I)
QUANTS = ("Q8_0", "Q6_K", "Q5_K_M", "Q5_K_S", "Q5_0", "Q4_K_M", "Q4_K_S", "Q4_0", "IQ4_NL", "IQ4_XS", "Q3_K_L", "Q3_K_M", "Q3_K_S", "IQ3_M", "IQ3_S", "Q2_K", "F16")  # each one tried with the app's own tool. The rest it refuses without extra files
SCRATCH_KINDS = ("text", "image", "voice", "video")
SCRATCH_SIZES = ("tiny", "small", "medium")
TORCH_INDEX = "https://download.pytorch.org/whl/cu126"
SETUP_GB = 6
MAX_ROWS = 5000
MAX_MADE_ROWS = 100_000
MADE_KINDS = {"text": "text", "image": "image", "voice": "audio", "video": "video"}
MADE_SUFFIXES = {"image": {".png", ".jpg", ".jpeg", ".webp", ".bmp"}, "voice": {".wav", ".mp3", ".flac", ".ogg", ".m4a"}, "video": {".mp4", ".webm", ".mov", ".mkv"}}
USABLE_PAIRS = (("instruction", "output"), ("instruction", "response"), ("question", "answer"), ("prompt", "response"), ("prompt", "completion"), ("input", "output"), ("question", "response"), ("query", "response"), ("context", "response"))
TRAINABLE_GB = 4
TRAINABLE_BILLIONS = 3
PAGE = 100
# Small enough to train on a 6 GB graphics card, with licences that allow it.
BASE_MODELS = [
    {"id": "HuggingFaceTB/SmolLM2-135M-instruct", "name": "SmolLM2 135M", "about": "Tiny and quick. Good for trying things out."},
    {"id": "HuggingFaceTB/SmolLM3-3B", "name": "SmolLM3 3B", "about": "Much smarter. Slower, and the most this card can hold."},
    {"id": "Qwen/Qwen2.5-1.5B-instruct", "name": "Qwen 2.5 1.5B", "about": "The best balance on this laptop."},
    {"id": "ibm-granite/granite-3.3-2b-instruct", "name": "Granite 3.3 2B", "about": "Clear, careful answers."},
]
BASE_IDS = {m["id"] for m in BASE_MODELS}
# Retraining needs a model's original files, which a .gguf can't be turned back into. These are the ones whose originals are known.
BASE_BY_NAME = [(re.compile(r"smollm2.*135", re.I), "HuggingFaceTB/SmolLM2-135M-instruct"), (re.compile(r"smollm3", re.I), "HuggingFaceTB/SmolLM3-3B"),
                (re.compile(r"qwen\W?2\.5\W?1\.5b", re.I), "Qwen/Qwen2.5-1.5B-instruct"), (re.compile(r"granite\W?3\.3\W?2b", re.I), "ibm-granite/granite-3.3-2b-instruct")]
INSTRUCTIONS = ".instructions.txt"
MAX_INSTRUCTIONS = 4000


class TrainingError(Exception):
    pass


def _clean_repo(value: str) -> str:
    value = str(value or "").strip()
    if not REPO.fullmatch(value) or ".." in value:
        raise TrainingError("That isn't a dataset name.")
    return value


def _flatten(row: dict) -> dict:
    return {k: v for k, v in row.items() if isinstance(v, (str, int, float, bool, list, dict))}


class Trainer:
    def __init__(self, root: Path, models_dir: Path, runtime_dir: Callable[[], Path | None], free_memory: Callable[[], Awaitable[None]],
                 notify: Callable[[dict], Awaitable[None]], models_changed: Callable[[], Awaitable[None]] | None = None) -> None:
        self.root = root
        self.models_dir = models_dir
        self.runtime_dir = runtime_dir
        self.free_memory = free_memory
        self.notify = notify
        self.models_changed = models_changed
        self.job: dict = {"state": "idle"}
        self.process: subprocess.Popen | None = None
        self.task: asyncio.Task | None = None
        self.dataset_task: asyncio.Task | None = None
        self.dataset_note = ""
        self._dataset_cache = {}
        self.media_root: Path | None = None
        self.ffmpeg = "ffmpeg"

    # -- datasets ------------------------------------------------------------------------------
    @staticmethod
    async def search(query: str, limit: int = 20) -> list[dict]:
        params = {"search": str(query)[:120], "limit": min(50, limit), "sort": "downloads", "direction": -1}
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            reply = await client.get(f"{HF}/api/datasets", params=params)
            reply.raise_for_status()
        return [{"id": d["id"], "downloads": d.get("downloads", 0), "likes": d.get("likes", 0),
                 "about": str(d.get("description") or "").strip()[:240],
                 "tags": [t.split(":", 1)[1] for t in d.get("tags", []) if t.startswith(("task_categories:", "language:", "size_categories:"))][:6]}
                for d in reply.json() if not d.get("private") and not d.get("gated")]

    @staticmethod
    async def preview(dataset: str, config: str = "", split: str = "") -> dict:
        """A few real rows (blank ones skipped, so a dataset that starts with an empty line still shows something),
        and every part of the dataset with how many rows it has, so the whole of one can be chosen."""
        dataset = _clean_repo(dataset)
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            splits = await client.get(f"{ROWS}/splits", params={"dataset": dataset})
            if splits.status_code != 200:
                raise TrainingError("Hugging Face can't show this dataset as rows, so it can't be used here. Try another.")
            found = splits.json().get("splits") or []
            if not found:
                raise TrainingError("This dataset has no rows to show.")
            pick = next((s for s in found if s["config"] == config and s["split"] == split), None) or next((s for s in found if s["split"] == "train"), found[0])
            first, sizes = await asyncio.gather(client.get(f"{ROWS}/first-rows", params={"dataset": dataset, "config": pick["config"], "split": pick["split"]}),
                                                client.get(f"{ROWS}/size", params={"dataset": dataset}))
            if first.status_code != 200:
                raise TrainingError("Hugging Face couldn't read this dataset's rows. Try another.")
        data = first.json()
        every = [_flatten(r["row"]) for r in data.get("rows", [])]
        rows = [r for r in every if _has_words(r)][:3] or every[:3]
        counts = {(s.get("config"), s.get("split")): s for s in ((sizes.json().get("size") or {}).get("splits") or [])} if sizes.status_code == 200 else {}
        parts = [{"config": s["config"], "split": s["split"], "rows": (counts.get((s["config"], s["split"])) or {}).get("num_rows"),
                  "bytes": (counts.get((s["config"], s["split"])) or {}).get("num_bytes_parquet_files")} for s in found]
        return {"dataset": dataset, "config": pick["config"], "split": pick["split"], "rows": rows, "parts": parts,
                "blank_first": bool(every) and not _has_words(every[0]),
                "columns": [f["name"] for f in data.get("features", [])], "usable": any(_usable(r) for r in rows)}

    def local_datasets(self) -> list[dict]:
        folder = self.root / "datasets"
        if not folder.exists():
            return []
        rows, updated = [], {}
        for path in sorted(folder.glob("*.jsonl")):
            try:
                extra = path.with_name(path.stem + "_files")
                about = path.with_suffix('.about.json')
                stat = path.stat()
                files = tuple((p.name,p.stat().st_size,p.stat().st_mtime_ns) for p in sorted(extra.iterdir()) if p.is_file()) if extra.exists() else ()
                signature = (stat.st_mtime_ns,stat.st_size,about.stat().st_mtime_ns if about.exists() else None,files)
                cached = getattr(self, '_dataset_cache', {}).get(str(path))
                info = cached[1] if cached and cached[0] == signature else self._describe_dataset(path)
                rows.append(dict(info))
                if len(updated) < 512:
                    updated[str(path)] = (signature, info)
            except FileNotFoundError:
                continue  # a dataset was removed while the list was being refreshed
        self._dataset_cache = updated
        return rows

    @staticmethod
    def _describe_dataset(path: Path) -> dict:
        """Its size with its pictures or sound, and what kind of thing is in it."""
        extra = path.with_name(path.stem + "_files")
        size = path.stat().st_size + (sum(f.stat().st_size for f in extra.iterdir() if f.is_file()) if extra.exists() else 0)
        kinds = {"text"}
        rows = 0
        with path.open("rb") as f:
            for line in f:
                rows += 1
                if rows == 1:
                    try:
                        kinds = _kinds_in(json.loads(line))
                    except ValueError:
                        pass
        about = Trainer._about(path)
        if about.get("mine") and not rows:
            kinds = {MADE_KINDS.get(about.get("kind"), "text")}
        return {"name": path.stem, "path": path.name, "mb": round(size / 1e6, 1), "rows": rows, "kinds": sorted(kinds), "mine": bool(about.get("mine")), "made_kind": about.get("kind", ""), "for": about.get("for", "")}

    @staticmethod
    def _about(path: Path) -> dict:
        try:
            return json.loads(path.with_suffix(".about.json").read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    # -- datasets you make yourself --------------------------------------------------------------
    def _mine(self, name: str) -> tuple[Path, dict]:
        path = self.root / "datasets" / Path(str(name)).name
        about = self._about(path) if path.suffix == ".jsonl" and path.exists() else {}
        if not about.get("mine"):
            raise TrainingError("You can only change datasets you made here.")
        return path, about

    def make_dataset(self, name: str, purpose: str = "", kind: str = "text") -> dict:
        if kind not in MADE_KINDS:
            raise TrainingError("Unknown kind of dataset.")
        clean = re.sub(r"[^\w.-]+", "-", str(name)).strip("-.")[:60]
        if not clean:
            raise TrainingError("Give it a name.")
        path = self.root / "datasets" / f"{clean}.jsonl"
        if path.exists():
            raise TrainingError("You already have a dataset with that name.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        path.with_suffix(".about.json").write_text(json.dumps({"mine": True, "kind": kind, "for": str(purpose).strip()[:120], "created": time.time()}), "utf-8")
        return self._describe_dataset(path)

    def _append(self, path: Path, rows: list[dict]) -> int:
        with path.open("r+", encoding="utf-8") as f:
            count = sum(1 for _ in f)
            if count + len(rows) > MAX_MADE_ROWS:
                raise TrainingError(f"A dataset can have up to {MAX_MADE_ROWS:,} rows.")
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return count + len(rows)

    def add_text_row(self, name: str, ask: str, answer: str) -> int:
        path, about = self._mine(name)
        if about["kind"] != "text":
            raise TrainingError("This dataset needs a file with each row.")
        ask, answer = str(ask).strip(), str(answer).strip()
        if not ask or not answer:
            raise TrainingError("Fill in both boxes.")
        return self._append(path, [{"instruction": ask[:20000], "output": answer[:20000]}])

    def add_chat_rows(self, name: str, rows: list[dict]) -> int:
        """Whole conversations, tool calls and all: {"messages": [...], "tools": [...]}, the shape tool-calling training reads."""
        path, about = self._mine(name)
        if about["kind"] != "text":
            raise TrainingError("Conversations go in a text dataset.")
        kept = []
        for row in rows:
            messages = row.get("messages") if isinstance(row, dict) else None
            if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) and m.get("role") in ("system", "user", "assistant", "tool") for m in messages):
                continue
            if messages[-1]["role"] != "assistant" or not any(m["role"] == "user" for m in messages):
                continue
            clean = {"messages": [{k: v for k, v in m.items() if k in ("role", "content", "tool_calls", "name", "tool_call_id")} for m in messages]}
            if isinstance(row.get("tools"), list):
                clean["tools"] = row["tools"]
            kept.append(clean)
        if not kept:
            raise TrainingError("None of those were whole conversations: each needs messages from a user, ending with the assistant.")
        return self._append(path, kept)

    def add_media_row(self, name: str, filename: str, data: bytes, words: str) -> int:
        path, about = self._mine(name)
        kind = about["kind"]
        if kind == "text":
            raise TrainingError("This dataset only holds text.")
        suffix = Path(str(filename)).suffix.lower()
        if suffix not in MADE_SUFFIXES[kind]:
            raise TrainingError(f"For this dataset, use one of: {', '.join(sorted(MADE_SUFFIXES[kind]))}")
        words = str(words).strip()
        if not words:
            raise TrainingError("Say what it is: the AI learns from the file and these words together.")
        folder = path.with_name(path.stem + "_files")
        folder.mkdir(exist_ok=True)
        target = folder / f"{uuid.uuid4().hex[:12]}{suffix}"
        target.write_bytes(data)
        return self._append(path, [{MADE_KINDS[kind]: {"path": str(target)}, "text": words[:4000]}])

    def import_rows(self, name: str, filename: str, data: bytes) -> int:
        """A .jsonl or .csv of your own added to a text dataset. Only the shapes training can read are kept."""
        path, about = self._mine(name)
        if about["kind"] != "text":
            raise TrainingError("Importing is for text datasets. Add pictures and sound one at a time.")
        text = data.decode("utf-8", errors="replace")
        if Path(str(filename)).suffix.lower() == ".csv":
            import csv
            import io
            rows = list(csv.DictReader(io.StringIO(text)))
        elif Path(str(filename)).suffix.lower() in (".jsonl", ".json"):
            rows = []
            for line in text.splitlines():
                try:
                    found = json.loads(line)
                except ValueError:
                    continue
                if isinstance(found, dict):
                    rows.append(found)
        else:
            raise TrainingError("Use a .jsonl or .csv file.")
        kept = [r for r in rows if any(r.get(a) and r.get(b) for a, b in USABLE_PAIRS) or isinstance(r.get("messages"), list) or isinstance(r.get("conversations"), list)]
        if not kept:
            raise TrainingError("No rows in that file look like a question and an answer. Use columns like instruction and output.")
        return self._append(path, kept)

    def dataset_rows(self, name: str, limit: int = 300) -> list[dict]:
        path, _ = self._mine(name)
        found = []
        with path.open(encoding="utf-8") as lines:
            for at, line in enumerate(lines):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                media = next((Path(v["path"]).name for v in row.values() if isinstance(v, dict) and v.get("path")), "")
                found.append({"index": at, "ask": str(row.get("instruction") or row.get("question") or row.get("prompt") or row.get("input") or "")[:300],
                              "answer": str(row.get("output") or row.get("answer") or row.get("response") or row.get("completion") or row.get("text") or "")[:300], "file": media})
        return found[-limit:]

    def remove_row(self, name: str, index: int) -> None:
        path, _ = self._mine(name)
        lines = path.read_text("utf-8").splitlines(keepends=True)
        if not 0 <= int(index) < len(lines):
            raise TrainingError("That row isn't there any more.")
        try:
            for value in json.loads(lines[int(index)]).values():
                if isinstance(value, dict) and value.get("path") and Path(value["path"]).parent == path.with_name(path.stem + "_files"):
                    Path(value["path"]).unlink(missing_ok=True)
        except ValueError:
            pass
        del lines[int(index)]
        part = path.with_suffix(".tmp")
        part.write_text("".join(lines), "utf-8")
        part.replace(path)

    def delete_dataset(self, name: str) -> None:
        path = self.root / "datasets" / Path(name).name
        if path.suffix == ".jsonl":
            path.unlink(missing_ok=True)
            path.with_suffix(".about.json").unlink(missing_ok=True)
            shutil.rmtree(path.with_name(path.stem + "_files"), ignore_errors=True)

    def start_dataset(self, dataset: str, config: str, split: str, limit: int) -> None:
        """limit 0 means the whole of that part of the dataset."""
        self.start_fetch(dataset, lambda: self.download(dataset, config, split, limit))

    def start_fetch(self, label: str, job: Callable[[], Awaitable[dict]]) -> None:
        """Any dataset download, from any site: one at a time, with its progress shown in Datasets."""
        if self.dataset_task and not self.dataset_task.done():
            raise TrainingError("A dataset is already downloading.")

        async def run() -> None:
            try:
                done = await job()
                self.dataset_note = f"Finished: {done.get('name', label)} has {int(done.get('rows') or 0):,} rows."
            except Exception as e:
                self.dataset_note = f"Couldn't get {label}: {str(e)[:300]}"
        self.dataset_note = f"Getting {label}…"
        self.dataset_task = asyncio.create_task(run())

    def cancel_fetch(self) -> bool:
        if self.dataset_task and not self.dataset_task.done():
            self.dataset_task.cancel()
            self.dataset_note = "Download stopped."
            return True
        return False

    async def _pyarrow(self) -> str | None:
        """The training Python, with pyarrow for reading Parquet; None if training hasn't been set up yet."""
        if not self.python.exists():
            return None
        if not (self.root / "env" / "Lib" / "site-packages" / "pyarrow").exists():
            self.dataset_note = "Getting the tool that reads whole datasets (pyarrow, about 30 MB)"
            done = await asyncio.to_thread(subprocess.run, [str(self.python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "pyarrow"],
                                           capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW, timeout=1800)
            if done.returncode:
                return None
        return str(self.python)

    async def convert_files(self, inputs: list[Path], target: Path, label: str, append: bool = False) -> int:
        """Downloaded files (Parquet, CSV, JSON, JSON lines, text or a zip of them) into one dataset file."""
        parquet = any(p.suffix.lower() == ".parquet" for p in inputs) or any(p.suffix.lower() == ".zip" and _zip_has_parquet(p) for p in inputs)
        python = await self._pyarrow() if parquet else sys.executable
        if not python:
            raise TrainingError("This dataset comes as Parquet files, which need the training tools. Set up training once (start any training run), then try again.")
        files = target.with_name(target.stem + "_files")
        command = [python, "-I", str(Path(__file__).with_name("dataset_worker.py")), "--out", str(target), "--files", str(files), *(["--append"] if append else []), *map(str, inputs)]
        env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSWORD", k, re.I)}
        process = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, creationflags=NO_WINDOW, env=env)
        count, errors = 0, b""
        try:
            async def read_errors() -> None:
                nonlocal errors
                errors = await process.stderr.read()
            reading = asyncio.create_task(read_errors())
            async for line in process.stdout:
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                count = int(m.get("done", m.get("rows", count)))
                self.dataset_note = f"Getting {label}: {count:,} rows so far"
            await process.wait()
            await reading
        except asyncio.CancelledError:
            process.kill()
            raise
        if process.returncode:
            raise TrainingError(errors.decode("utf-8", "replace").strip().splitlines()[-1][:300] if errors.strip() else "Couldn't read those files.")
        return count

    async def _stream_to(self, client: httpx.AsyncClient, url: str, target: Path, label: str, headers: dict | None = None, max_bytes: int = 60 * 1024 ** 3) -> int:
        got = 0
        async with client.stream("GET", url, headers=headers or {}) as reply:
            if reply.status_code != 200:
                raise TrainingError(f"The download was refused ({reply.status_code}).")
            total = int(reply.headers.get("content-length") or 0)
            with target.open("wb") as out:
                async for chunk in reply.aiter_bytes(1 << 20):
                    got += len(chunk)
                    if got > max_bytes:
                        raise TrainingError("That's too big to download here.")
                    out.write(chunk)
                    self.dataset_note = f"Getting {label}: {got / 1e6:,.0f} MB{f' of {total / 1e6:,.0f} MB' if total else ''}"
        return got

    async def _download_whole(self, dataset: str, config: str, split: str, target: Path) -> int:
        """All of one part of a Hugging Face dataset, from the Parquet copy Hugging Face keeps of every public dataset."""
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=600), follow_redirects=True) as client:
            listing = await client.get(f"{ROWS}/parquet", params={"dataset": dataset, "config": config, "split": split})
            files = [f for f in (listing.json().get("parquet_files") or []) if f.get("config") == config and f.get("split") == split] if listing.status_code == 200 else []
            if not files or not self.python.exists():
                return 0  # no Parquet copy, or no training tools yet: the caller goes row by row instead
            partial = bool(listing.json().get("partial"))
            temp = target.with_name(target.stem + ".parts")
            shutil.rmtree(temp, ignore_errors=True)
            temp.mkdir(parents=True)
            try:
                parts = []
                for n, f in enumerate(files, 1):
                    part = temp / f"{n:04d}.parquet"
                    await self._stream_to(client, f["url"], part, f"{dataset} (file {n} of {len(files)})")
                    parts.append(part)
                rows = await self.convert_files(parts, target, dataset)
            finally:
                shutil.rmtree(temp, ignore_errors=True)
        if partial:
            self.dataset_note = f"{dataset} is very big, so Hugging Face only keeps its first 5 GB as ready files: that's what you got."
        return rows

    @staticmethod
    async def _parts_count(dataset: str) -> int:
        """How many versions (configs) a dataset has, so each gets its own file instead of one replacing another."""
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                reply = await client.get(f"{ROWS}/splits", params={"dataset": dataset})
            return len({s["config"] for s in reply.json().get("splits") or []}) if reply.status_code == 200 else 1
        except (httpx.HTTPError, ValueError):
            return 1

    async def _keep_media(self, client: httpx.AsyncClient, row: dict, folder: Path, number: int) -> dict:
        """A dataset's rows give links to its pictures and sound, which don't last. This keeps the files."""
        async def fetch(key: str, source: dict) -> dict:
            url = str(source.get("src") or "")
            parts = urlparse(url)
            if parts.scheme != "https" or not MEDIA_HOSTS.search(parts.hostname or ""):
                return {}
            suffix = (MEDIA_SUFFIX.search(parts.path) or [".bin"])[0]
            reply = await client.get(url)
            if reply.status_code != 200:
                return {}
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{number:06d}_{re.sub(r'[^A-Za-z0-9]+', '_', key)[:30]}{suffix}"
            target.write_bytes(reply.content)
            return {"path": str(target)}

        kept = dict(row)
        for key, value in row.items():
            if isinstance(value, dict) and value.get("src"):
                kept[key] = await fetch(key, value)
            elif isinstance(value, list) and value and isinstance(value[0], dict) and value[0].get("src"):
                kept[key] = await fetch(key, value[0])
        return kept

    async def download(self, dataset: str, config: str, split: str, limit: int = 2000) -> dict:
        dataset = _clean_repo(dataset)
        if not CONFIG.fullmatch(str(config)) or not CONFIG.fullmatch(str(split)):
            raise TrainingError("Unknown part of that dataset.")
        whole = int(limit) <= 0
        limit = 10 ** 12 if whole else max(10, min(MAX_ROWS, int(limit)))
        folder = self.root / "datasets"
        folder.mkdir(parents=True, exist_ok=True)
        many = await self._parts_count(dataset)
        stem = re.sub(r"[^\w.-]+", "_", dataset) + (f"__{re.sub(r'[^\w.-]+', '_', config)}" if many > 1 and config not in ("default", "") else "")
        target = folder / (stem + ".jsonl")
        if whole:
            rows = await self._download_whole(dataset, config, split, target)
            if rows:
                return {"name": target.stem, "path": target.name, "rows": rows}
        saved = 0
        files = target.with_name(target.stem + "_files")
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
            with target.open("w", encoding="utf-8") as out:
                while saved < limit:
                    for wait in (0, 2, 5, 15, 30, 60):  # a long download gets asked to slow down now and then
                        await asyncio.sleep(wait)
                        reply = await client.get(f"{ROWS}/rows", params={"dataset": dataset, "config": config, "split": split, "offset": saved, "length": min(PAGE, limit - saved)})
                        if reply.status_code not in (429, 500, 502, 503, 504):
                            break
                    if reply.status_code != 200:
                        break
                    rows = reply.json().get("rows") or []
                    if not rows:
                        break
                    if saved >= MAX_MEDIA_ROWS and any(_has_media(r["row"]) for r in rows):
                        break
                    kept = await asyncio.gather(*(self._keep_media(client, _flatten(r["row"]), files, saved + i) for i, r in enumerate(rows)))
                    for row in kept:
                        out.write(json.dumps(row, ensure_ascii=False) + "\n")
                    saved += len(rows)
                    self.dataset_note = f"Getting {dataset}: {saved:,} rows so far"
        if not saved:
            target.unlink(missing_ok=True)
            raise TrainingError("That dataset wouldn't download.")
        return {"name": target.stem, "path": target.name, "rows": saved}

    def add_file(self, source: Path, name: str) -> dict:
        """A file of the person's own: JSON lines, or a CSV with a header row."""
        folder = self.root / "datasets"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (re.sub(r"[^\w.-]+", "_", Path(name).stem) + ".jsonl")
        if source.suffix.lower() == ".csv":
            import csv
            with source.open(encoding="utf-8", newline="") as f, target.open("w", encoding="utf-8") as out:
                for row in csv.DictReader(f):
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
        elif source.suffix.lower() in (".jsonl", ".json"):
            shutil.copyfile(source, target)
        else:
            raise TrainingError("Use a .jsonl or .csv file.")
        return {"name": target.stem, "path": target.name}

    # -- the training Python -------------------------------------------------------------------
    @property
    def python(self) -> Path:
        return self.root / "env" / "Scripts" / "python.exe"

    def ready(self) -> bool:
        return self.python.exists() and (self.root / "env" / "Lib" / "site-packages" / "peft").exists() and (self.root / "env" / "Lib" / "site-packages" / "torch").exists()

    def describe(self) -> dict:
        return {"ready": self.ready(), "setup_gb": SETUP_GB, "base_models": BASE_MODELS, "datasets": self.local_datasets(), "job": self.job}

    def base_folder(self, repo: str) -> Path:
        return self.root / "bases" / repo.replace("/", "__")

    def bases(self) -> list[dict]:
        """What can be retrained: the small ones this app knows, and any you've fetched with Train your own."""
        folder = self.root / "bases"
        fetched = [{"id": f"local:{p.name}", "name": p.name.removeprefix("own__") if p.name.startswith("own__") else p.name.replace("__", "/"),
                    "about": "you made this here" if p.name.startswith("own__") else "you fetched this"} for p in sorted(folder.iterdir())
                   if p.is_dir() and not p.name.endswith(".part")] if folder.exists() else []
        return [*fetched, *BASE_MODELS]

    async def _extras(self) -> None:
        missing = [package for module, package in EXTRAS.items() if not (self.root / "env" / "Lib" / "site-packages" / module).exists()]
        if missing:
            await self._run([str(self.python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *missing], "Getting a few more tools")

    async def ensure_ready(self) -> None:
        if not self.ready():
            await self.setup()
        await self._extras()

    async def _set(self, **changes) -> None:
        self.job = {**self.job, **changes}
        await self.notify({"type": "train_status", "job": self.job})

    async def _run(self, cmd: list[str], note: str, timeout: int = 3600) -> None:
        await self._set(note=note)

        def go() -> subprocess.CompletedProcess:
            return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        done = await asyncio.to_thread(go)
        if done.returncode:
            raise TrainingError((done.stderr or done.stdout).strip()[-400:] or f"{note} failed")

    @staticmethod
    def worker_python() -> list[str] | None:
        """The installed interpreter shared by optional, isolated model runtimes."""
        if not shutil.which("py"):
            return None
        return next((command for command in (["py", "-3.11"], ["py", "-3.12"], ["py", "-3.10"])
                     if subprocess.run([*command, "--version"], capture_output=True, creationflags=NO_WINDOW).returncode == 0), None)

    async def setup(self) -> None:
        if not self.python.exists():
            maker = await asyncio.to_thread(self.worker_python)
            if not maker:
                raise TrainingError("Training needs Python 3.10, 3.11 or 3.12 installed. Install one from python.org, then try again.")
            self.root.mkdir(parents=True, exist_ok=True)
            await self._run([*maker, "-m", "venv", str(self.root / "env")], "Making a place for the training tools")
        pip = [str(self.python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
        await self._run([*pip, "torch", "--index-url", TORCH_INDEX], "Getting PyTorch for your graphics card (about 3 GB)")
        await self._run([*pip, *PACKAGES], "Getting the training tools")

    async def _converter(self) -> Path:
        folder = self.root / "converter"
        script = folder / "convert_hf_to_gguf.py"
        if script.exists():
            return script
        await self._set(note="Getting the model converter")
        folder.mkdir(parents=True, exist_ok=True)
        archive = folder / "source.zip"
        async with httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(60, read=300)) as client:
            async with client.stream("GET", f"https://github.com/ggml-org/llama.cpp/archive/refs/tags/{LLAMA_TAG}.zip") as reply:
                reply.raise_for_status()
                with archive.open("wb") as out:
                    async for chunk in reply.aiter_bytes(1 << 20):
                        out.write(chunk)
        with zipfile.ZipFile(archive) as z:
            prefix = f"llama.cpp-{LLAMA_TAG}/"
            for item in z.namelist():
                inner = item[len(prefix):]
                if inner == "convert_hf_to_gguf.py" or inner.startswith(("conversion/", "gguf-py/")):
                    if not item.endswith("/"):
                        path = folder / inner
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(z.read(item))
        archive.unlink()
        return script

    # -- the models you have --------------------------------------------------------------------
    def your_models(self, scanned: list[dict]) -> list[dict]:
        """Each with whether it can be retrained on this computer, and why not."""
        rows = []
        for model in scanned:
            if model.get("mini"):
                continue
            base = next((repo for pattern, repo in BASE_BY_NAME if pattern.search(model["name"])), None)
            own = self.base_folder("own/" + re.sub(rf"[-_.]?(?:{'|'.join(QUANTS)}|f16)$", "", Path(str(model.get("path") or model["name"])).stem, flags=re.I)) if getattr(self, "root", None) else None
            if own is not None and (own / "config.json").exists():  # made or trimmed here: its original files were kept
                base = f"local:{own.name}"
            gb = model["size"] / 1073741824
            weights = re.search(r"(\d+(?:\.\d+)?)B\b", model["name"])  # its size before it was squeezed down, when the name says
            why = "" if base else ("Too big to retrain on this computer's graphics card. You can still make a copy with its own instructions." if gb > TRAINABLE_GB or (weights and float(weights.group(1)) > TRAINABLE_BILLIONS)
                                   else "Retraining needs its original files, and this app doesn't know where those are. You can still make a copy with its own instructions.")
            rows.append({"own": bool(model.get("path")) and Path(model["path"]).parent == self.models_dir, "id": model["id"], "name": model["name"], "quant": _quant_of(model["name"]), "gb": round(gb, 1), "source": model["source"], "retrain_from": base, "why_not": why, "copyable": bool(model.get("path")),
                         "instructions": self.instructions_of(Path(model["path"])) if model.get("path") else ""})
        return rows

    @staticmethod
    def instructions_of(path: Path) -> str:
        try:
            return path.with_name(path.stem + INSTRUCTIONS).read_text("utf-8")
        except OSError:
            return ""

    def copy_model(self, source: dict, name: str, instructions: str) -> dict:
        """A copy takes no extra room: it's the same file under a second name, with its own instructions."""
        name = re.sub(r"[^\w-]+", "-", str(name or "")).strip("-")[:40]
        if not name:
            raise TrainingError("Name your copy.")
        folder = self.models_dir / name
        if folder.exists():
            raise TrainingError("You already have a model with that name.")
        original = Path(source["path"])
        if not original.is_file():
            raise TrainingError("That model's file isn't there any more.")
        folder.mkdir(parents=True)
        try:
            for part in [original, *original.parent.glob(re.sub(r"-00001-of-(\d{5})$", r"-*-of-\1", original.stem) + ".gguf")]:
                target = folder / part.name.replace(original.stem, name, 1) if part == original else folder / part.name
                if target.exists():
                    continue
                try:
                    os.link(part, target)
                except OSError:
                    if shutil.disk_usage(folder).free < part.stat().st_size * 1.1:
                        raise TrainingError("There isn't room for a copy on this drive.")
                    shutil.copy2(part, target)
            if source.get("vision_file"):
                try:
                    os.link(source["vision_file"], folder / Path(source["vision_file"]).name)
                except OSError:
                    pass
            (folder / (name + INSTRUCTIONS)).write_text(str(instructions or "").strip()[:MAX_INSTRUCTIONS], "utf-8")
        except (OSError, TrainingError):
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return {"name": name}

    def set_instructions(self, source: dict, instructions: str) -> None:
        path = Path(source["path"])
        if self.models_dir.resolve() not in path.resolve().parents:
            raise TrainingError("Only copies you made here have their own instructions. Make a copy first.")
        path.with_name(path.stem + INSTRUCTIONS).write_text(str(instructions or "").strip()[:MAX_INSTRUCTIONS], "utf-8")

    def instructions_for(self, selected: str) -> str:
        """The instructions of the model in use, when it's a copy that has some."""
        if not selected:
            return ""
        for path in self.models_dir.glob(f"*/*{INSTRUCTIONS}"):
            if path.parent.name in selected:
                try:
                    return path.read_text("utf-8")
                except OSError:
                    pass
        return ""

    # -- a training run ------------------------------------------------------------------------
    async def _finished(self, name: str, data: Path, drop_dataset: bool) -> None:
        """Only after everything worked: a stopped or failed run keeps its dataset, to try again."""
        note = f"Finished. {name} is in your models list."
        if drop_dataset:
            self.delete_dataset(data.name)
            note += f" The dataset {data.stem} was deleted to save space."
        await self._set(state="done", note=note, finished=time.time())

    def start(self, base: str, dataset: str, name: str, steps: int, rate: float = 2e-4, quant: str = "Q4_K_M", drop_dataset: bool = False) -> dict:
        if self.task and not self.task.done():
            raise TrainingError("A training run is already going.")
        if base.startswith("local:"):
            local = self.root / "bases" / Path(base[6:]).name
            if not local.is_dir():
                raise TrainingError("That model hasn't finished downloading yet.")
            base = str(local)
        elif base not in BASE_IDS:
            raise TrainingError("Pick one of the listed models.")
        data = self.root / "datasets" / Path(str(dataset)).name
        if not data.exists():
            raise TrainingError("Pick a dataset first.")
        name = re.sub(r"[^\w-]+", "-", str(name or "my-model")).strip("-")[:40] or "my-model"
        steps = max(10, min(20000, int(steps)))
        self.job = {"state": "running", "name": name, "base": base, "dataset": data.stem, "step": 0, "total": steps, "losses": [], "note": "Starting", "started": time.time()}
        self.task = asyncio.create_task(self._train(base, data, name, steps, max(1e-6, min(1e-2, float(rate))), self._clean_quant(quant), drop_dataset))
        return self.job

    @staticmethod
    def _clean_quant(quant: str) -> str:
        if quant not in QUANTS:
            raise TrainingError("Unknown compression level.")
        return quant

    def _new_job(self, **fields) -> None:
        if self.task and not self.task.done():
            raise TrainingError("Something's already running here.")
        self.job = {"state": "running", "losses": [], "step": 0, "total": 0, "started": time.time(), **fields}

    def start_compress(self, source: dict, quant: str, current: str) -> dict:
        """A smaller copy. The original stays. Squeezing something already squeezed loses more than starting from the full model would."""
        self._clean_quant(quant)
        if quant == "F16":
            raise TrainingError("Pick a smaller size: a model can't be un-squeezed.")
        original = Path(source["path"])
        stem = re.sub(rf"[-_.]?{re.escape(current)}$", "", original.stem, flags=re.I) if current else original.stem
        name = f"{stem}-{quant}"
        self._new_job(name=name, note=f"Compressing to {quant}")
        self.task = asyncio.create_task(self._compress(original, name, quant, bool(current) and current not in ("F16", "F32", "BF16", "FP16")))
        return self.job

    async def _compress(self, original: Path, name: str, quant: str, again: bool) -> None:
        try:
            tool = (self.runtime_dir() or Path()) / "llama-quantize.exe"
            if not tool.exists():
                raise TrainingError("The compressor comes with the model runner: load any model once, then try again.")
            self.models_dir.mkdir(parents=True, exist_ok=True)
            target = self.models_dir / f"{name}.gguf"
            await self._run([str(tool), *(["--allow-requantize"] if again else []), str(original), str(target), quant], f"Compressing to {quant}. A big model takes a few minutes.")
            note = f"Finished: {name} is {target.stat().st_size / 1e9:.1f} GB, in your models list."
            if again:
                note += " This one was already compressed, so it's lost a little more quality than compressing the full model would."
            await self._set(state="done", note=note, finished=time.time())
            if self.models_changed:
                await self.models_changed()
        except Exception as e:
            await self._set(state="error", note=str(e)[-500:])

    def start_half(self, folder: Path) -> dict:
        if not (folder / "own.json").exists():
            raise TrainingError("Only models you made yourself can be halved here.")
        name = f"{folder.name}-half"
        self._new_job(name=name, note="Making a half-size copy")

        async def run() -> None:
            try:
                target = folder.with_name(name)
                await self._run([str(self.python), "-I", str(Path(__file__).with_name("scratch_worker.py")), "--half", "--model", str(folder), "--out", str(target)], "Making a half-size copy")
                await self._set(state="done", note=f"Finished: {name} is in Your models.", finished=time.time())
            except Exception as e:
                await self._set(state="error", note=str(e)[-500:])
        self.task = asyncio.create_task(run())
        return self.job

    def start_prune(self, base: str, method: str, amount: float, dataset: str, name: str, quant: str = "Q4_K_M") -> dict:
        """Trims a model you can retrain (its original files are here): its least useful weights, or whole layers.
        The result is a new model; the original stays. It's also kept as a base, so it can be trained a little to win back quality."""
        if self.task and not self.task.done():
            raise TrainingError("Something's already running here.")
        if method not in ("weights", "layers"):
            raise TrainingError("Unknown way of trimming.")
        if base.startswith("local:"):
            folder = self.root / "bases" / Path(base[6:]).name
            if not (folder / "config.json").exists():
                raise TrainingError("That model hasn't finished downloading yet.")
            source = str(folder)
        elif base in BASE_IDS:
            source = base
        else:
            raise TrainingError("Pick one of the listed models.")
        data = ""
        if dataset:
            path = self.root / "datasets" / Path(str(dataset)).name
            if not path.exists():
                raise TrainingError("That dataset isn't here any more.")
            data = str(path)
        amount = float(amount)
        if method == "weights" and not 1 <= amount <= 90:
            raise TrainingError("Trim between 1% and 90% of the weights.")
        if method == "layers" and not 1 <= amount <= 64:
            raise TrainingError("Take out between 1 and 64 layers.")
        name = re.sub(r"[^\w-]+", "-", str(name or "trimmed")).strip("-")[:40] or "trimmed"
        self._new_job(name=name, base=source.split("\\")[-1].replace("__", "/"), dataset=Path(data).stem if data else "", note="Starting", trim=True)
        self.task = asyncio.create_task(self._prune(source, method, amount, data, name, self._clean_quant(quant)))
        return self.job

    async def _prune(self, source: str, method: str, amount: float, data: str, name: str, quant: str) -> None:
        try:
            await self.ensure_ready()
            await self._set(note="Moving the model out of the graphics card")
            await self.free_memory()
            out = self.root / "runs" / name
            shutil.rmtree(out, ignore_errors=True)
            report: dict = {}
            await self._work([str(self.python), "-I", str(Path(__file__).with_name("prune_worker.py")), "--model", source, "--out", str(out),
                              "--method", method, "--amount", str(amount), *(["--data", data] if data else [])],
                             on_line=lambda m: report.update(m) if m.get("stage") == "checked" else None)
            await self._convert(out, name, quant)
            keep = self.base_folder(f"own/{name}")
            shutil.rmtree(keep, ignore_errors=True)
            keep.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(out), str(keep))
            b, f = report.get("before") or {}, report.get("after") or {}
            change = ""
            if b.get("perplexity") and f.get("perplexity"):
                worse = f["perplexity"] / b["perplexity"] - 1
                change = (f" Its score went from {b['perplexity']} to {f['perplexity']} (lower is better): "
                          + ("about the same." if abs(worse) < 0.03 else f"{worse:.0%} worse. Training it a little (Retrain, pick {name}) wins much of that back." if worse > 0 else f"{-worse:.0%} better."))
            await self._set(state="done", note=f"Finished: {name} is in your models list. {report.get('what', '')}.{change}", finished=time.time(), trim_report=report)
            if self.models_changed:
                await self.models_changed()
        except asyncio.CancelledError:
            if self.process and self.process.poll() is None:
                self.process.kill()
            await self._set(state="stopped", note="Stopped.")
        except Exception as e:
            await self._set(state="error", note=str(e)[-500:])

    def start_scratch(self, kind: str, dataset: str, name: str, steps: int, size: str = "small", quant: str = "Q4_K_M", drop_dataset: bool = False) -> dict:
        """A new AI from an empty transformer."""
        if self.task and not self.task.done():
            raise TrainingError("A training run is already going.")
        if kind not in SCRATCH_KINDS or size not in SCRATCH_SIZES:
            raise TrainingError("Unknown kind of AI.")
        data = self.root / "datasets" / Path(str(dataset)).name
        if not data.exists():
            raise TrainingError("Pick a dataset first.")
        name = re.sub(r"[^\w-]+", "-", str(name or "my-ai")).strip("-")[:40] or "my-ai"
        steps = max(10, min(200000, int(steps)))
        self.job = {"state": "running", "name": name, "base": f"from scratch ({kind})", "dataset": data.stem, "step": 0, "total": steps, "losses": [], "note": "Starting", "started": time.time()}
        self.task = asyncio.create_task(self._scratch(kind, data, name, steps, size, self._clean_quant(quant), drop_dataset))
        return self.job

    async def _scratch(self, kind: str, data: Path, name: str, steps: int, size: str, quant: str = "Q4_K_M", drop_dataset: bool = False) -> None:
        try:
            await self.ensure_ready()
            await self._set(note="Moving the model out of the graphics card")
            await self.free_memory()
            out = self.root / "runs" / name if kind == "text" else self.media_root / kind / f"own-{name}"
            if kind == "text":
                shutil.rmtree(out, ignore_errors=True)
            out.parent.mkdir(parents=True, exist_ok=True)
            worker = Path(__file__).with_name("scratch_worker.py")
            await self._work([str(self.python), "-I", str(worker), "--kind", kind, "--data", str(data), "--out", str(out), "--steps", str(steps), "--size", size, "--ffmpeg", self.ffmpeg])
            if kind == "text":
                await self._convert(out, name, quant)
                keep = self.base_folder(f"own/{name}")  # its original files, small, kept so it can be trained more or trimmed later
                shutil.rmtree(keep, ignore_errors=True)
                keep.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(out), str(keep))
            await self._finished(name, data, drop_dataset)
            if self.models_changed:
                await self.models_changed()
        except asyncio.CancelledError:
            if self.process and self.process.poll() is None:
                self.process.kill()
            await self._set(state="stopped", note="Stopped.")
        except Exception as e:
            await self._set(state="error", note=str(e)[-500:])

    async def _train(self, base: str, data: Path, name: str, steps: int, rate: float, quant: str = "Q4_K_M", drop_dataset: bool = False) -> None:
        try:
            await self.ensure_ready()
            await self._set(note="Moving the model out of the graphics card")
            await self.free_memory()
            merged = self.root / "runs" / name
            if merged.exists():
                shutil.rmtree(merged)
            await self._set(note="Getting the model, if it's new (can take a while)")
            worker = Path(__file__).with_name("train_worker.py")
            await self._work([str(self.python), "-I", str(worker), "--base", base, "--data", str(data), "--out", str(merged), "--steps", str(steps), "--rate", str(rate)])
            await self._convert(merged, name, quant)
            shutil.rmtree(merged, ignore_errors=True)
            await self._finished(name, data, drop_dataset)
            if self.models_changed:
                await self.models_changed()
        except asyncio.CancelledError:
            if self.process and self.process.poll() is None:
                self.process.kill()
            await self._set(state="stopped", note="Stopped.")
        except Exception as e:
            await self._set(state="error", note=str(e)[-500:])

    async def _work(self, command: list[str], on_line: Callable[[dict], None] | None = None) -> None:
        env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSWORD", k, re.I)}  # it doesn't need the app's secrets
        env.update(
            HF_HOME=str(self.root / "hf"),
            PYTHONIOENCODING="utf-8",
            HF_HUB_DISABLE_TELEMETRY="1",
            PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True",
        )
        self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW, env=env)
        errors: list[str] = []

        def read_errors() -> None:
            for line in self.process.stderr:
                errors.append(line.rstrip())
                del errors[:-20]

        asyncio.get_running_loop().run_in_executor(None, read_errors)
        while True:
            line = await asyncio.to_thread(self.process.stdout.readline)
            if not line:
                break
            try:
                m = json.loads(line)
            except json.JSONDecodeError:
                continue
            if on_line and isinstance(m, dict):
                on_line(m)
            changes = {}
            if m.get("text"):
                changes["note"] = m["text"]
            if m.get("step"):
                changes.update(step=m["step"], total=m["total"], loss=m["loss"], seconds=m["seconds"], note="Training",
                               losses=[*self.job.get("losses", [])[-199:], m["loss"]])
            if m.get("examples"):
                changes["examples"] = m["examples"]
            if changes:
                await self._set(**changes)
        code = await asyncio.to_thread(self.process.wait)
        if code:
            message = next((e for e in reversed(errors) if e.strip() and not e.startswith(" ")), "")
            if "out of memory" in " ".join(errors).lower():
                message = "The graphics card ran out of memory. Close other apps, or pick a smaller model."
            raise TrainingError(message or "Training stopped unexpectedly.")

    async def _convert(self, merged: Path, name: str, quant: str = "Q4_K_M") -> None:
        script = await self._converter()
        self.models_dir.mkdir(parents=True, exist_ok=True)
        full = self.root / "runs" / f"{name}-f16.gguf"
        await self._run([str(self.python), str(script), str(merged), "--outfile", str(full), "--outtype", "f16"], "Converting it so the app can run it")
        target = self.models_dir / f"{name}-{quant}.gguf"
        quantize = (self.runtime_dir() or Path()) / "llama-quantize.exe"
        if quantize.exists() and quant != "F16":
            await self._run([str(quantize), str(full), str(target), quant], f"Compressing it to {quant}")
            full.unlink(missing_ok=True)
        else:
            full.replace(self.models_dir / f"{name}-f16.gguf")

    # -- a queue of rounds -------------------------------------------------------------------------
    def _queue_file(self, name: str) -> Path:
        return self.root / "runs" / name / "queue.json"

    def start_queue(self, base: str, rounds: list[dict], name: str, quant: str = "Q6_K", rate: float = 1e-4, replay: float = 0.15) -> dict:
        """A queue of lessons, then final rounds:
        1. Each lesson (Python, HTML, CSS, three.js, Rust...) trains its own adapter from the original model, so no
           lesson can train over another.
        2. The lesson adapters are all added into the model together.
        3. Each final round ("use them all together", "tool calling") trains on top of that, with `replay` (15%) of
           every lesson's examples mixed in, so the lessons' skills are kept while it learns to combine them.
        4. A language check: every lesson's kept-back examples are scored on the original model, on that lesson's
           adapter alone, and on the finished model; any lesson that got worse is named.
        A round whose examples are still being written waits for them. Only the finished model is converted."""
        if self.task and not self.task.done():
            raise TrainingError("A training run is already going.")
        folder = self.root / "bases" / Path(base.removeprefix("local:")).name
        if not (folder / "config.json").exists():
            raise TrainingError("That model hasn't finished downloading yet.")
        clean = []
        for r in rounds[:20]:
            data = Path(str(r.get("dataset", ""))).name
            if not data.endswith(".jsonl"):
                raise TrainingError("Each round needs a dataset.")
            kind = "final" if r.get("kind") == "final" else "lesson"
            clean.append({"dataset": data, "want": max(0, min(MAX_MADE_ROWS, int(r.get("want") or 0))), "kind": kind, "done": False})
        if not clean:
            raise TrainingError("Add at least one round.")
        if any(r["kind"] == "lesson" for r in clean[next((i for i, r in enumerate(clean) if r["kind"] == "final"), len(clean)):]):
            raise TrainingError("Put the lessons first and the final rounds after them.")
        name = re.sub(r"[^\w-]+", "-", str(name or "my-coder")).strip("-")[:40] or "my-coder"
        plan = {"base": str(folder), "name": name, "quant": self._clean_quant(quant), "rate": max(1e-6, min(1e-3, float(rate))),
                "replay": max(0.0, min(0.5, float(replay))), "rounds": clean}
        self._queue_file(name).parent.mkdir(parents=True, exist_ok=True)
        self._queue_file(name).write_text(json.dumps(plan, indent=1), "utf-8")
        return self._begin_queue(plan)

    def resume_queue(self) -> dict | None:
        """After the app restarts, an unfinished queue carries on from its last finished round."""
        if self.task and not self.task.done():
            return None
        for path in sorted((self.root / "runs").glob("*/queue.json")) if (self.root / "runs").exists() else []:
            try:
                plan = json.loads(path.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            if not plan.get("finished") and not plan.get("stopped"):
                return self._begin_queue(plan)
        return None

    def _begin_queue(self, plan: dict) -> dict:
        left = sum(not r["done"] for r in plan["rounds"])
        self.job = {"state": "running", "name": plan["name"], "base": Path(plan["base"]).name.replace("__", "/"), "queue": True,
                    "round": len(plan["rounds"]) - left + 1, "rounds": len(plan["rounds"]), "dataset": "", "step": 0, "total": 0,
                    "losses": [], "note": "Starting", "started": time.time()}
        self.task = asyncio.create_task(self._queue(plan))
        return self.job

    async def _wait_for(self, data: Path, want: int, number: int) -> None:
        while True:
            about = self._about(data)
            rows = sum(1 for _ in data.open("rb")) if data.exists() else 0
            # ready once it's all there; a writer that stopped early (the plan's limit, say) is waited for, never trained
            # on half-written. "complete" alone isn't trusted: three.js once trained on a fraction of its 1,500 that way.
            if rows and (rows >= want or (about.get("complete") and rows >= want * 0.9) or (not want and not about.get("writing"))):
                return
            await self._set(note=f"Round {number}: waiting for {data.stem} to be written ({rows:,} of {want:,} so far)")
            await asyncio.sleep(60)

    @staticmethod
    def _replay_mix(target: Path, data: Path, want: int, lessons: list[Path], share: float, seed: int) -> int:
        """The final round's examples with `share` of every lesson's mixed in (never a lesson's kept-back ones, which
        the language check is scored on)."""
        rng = random.Random(seed)
        own = [line for line in data.read_text("utf-8").splitlines() if line.strip()]
        rows = own[:want] if want else own
        for lesson in lessons:
            pool = [line for n, line in enumerate(lesson.read_text("utf-8").splitlines()) if line.strip() and n % HOLD_OUT_EVERY]
            rows += rng.sample(pool, min(len(pool), round(len(pool) * share)))
        rng.shuffle(rows)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(rows) + "\n", "utf-8")
        return len(rows)

    async def _scores(self, worker: list[str], model: str, adapter: Path | None, datasets: list[Path], label: str) -> dict:
        """Each dataset's loss on its kept-back examples for one model (lower is better)."""
        await self._set(note=f"Language check: scoring {label}")
        found: dict[str, float] = {}
        command = [*worker[:3], "--base", model, "--evaluate", "--data", ",".join(map(str, datasets)),
                   *(["--adapter-in", str(adapter)] if adapter else [])]
        await self._work(command, on_line=lambda m: found.__setitem__(m["dataset"], m["loss"]) if m.get("stage") == "checked" else None)
        return found

    async def _queue(self, plan: dict) -> None:
        name, base = plan["name"], plan["base"]
        folder = self.root / "runs" / name
        save = lambda: self._queue_file(name).write_text(json.dumps(plan, indent=1), "utf-8")  # noqa: E731
        try:
            await self.ensure_ready()
            worker = [str(self.python), "-I", str(Path(__file__).with_name("coder_train_worker.py"))]
            lessons = [r for r in plan["rounds"] if r["kind"] == "lesson"]
            finals = [r for r in plan["rounds"] if r["kind"] == "final"]
            lesson_data = [self.root / "datasets" / r["dataset"] for r in lessons]
            adapter_of = lambda r: folder / f"lesson-{Path(r['dataset']).stem}"  # noqa: E731
            # 1. Each lesson its own adapter, from the original model.
            for number, r in enumerate(plan["rounds"], 1):
                if r["done"] or r["kind"] != "lesson":
                    continue
                data = self.root / "datasets" / r["dataset"]
                await self._set(round=number, dataset=data.stem, step=0, total=0, losses=[])
                await self._wait_for(data, r["want"], number)
                await self._set(note=f"Lesson {number}: moving the other models out of the graphics card")
                await self.free_memory()
                shutil.rmtree(adapter_of(r), ignore_errors=True)
                await self._work([*worker, "--base", base, "--data", str(data), "--adapter-out", str(adapter_of(r)),
                                  "--rate", str(plan["rate"]), *(["--limit", str(r["want"])] if r["want"] else [])])
                r["done"] = True
                save()
            # 2. All the lessons added into the model together.
            lessons_model = folder / "lessons-merged"
            if lessons and not plan.get("lessons_merged"):
                shutil.rmtree(lessons_model, ignore_errors=True)
                await self._set(note=f"Adding all {len(lessons)} lessons into the model")
                await self._work([*worker, "--base", base, "--merge", "--adapter-in", ",".join(str(adapter_of(r)) for r in lessons),
                                  "--out", str(lessons_model)])
                plan["lessons_merged"] = True
                save()
            start = str(lessons_model) if lessons else base
            # 3. The final rounds on top, each with some of every lesson mixed back in.
            previous = None
            for number, r in enumerate(plan["rounds"], 1):
                if r["kind"] != "final":
                    continue
                out = folder / f"final-{Path(r['dataset']).stem}"
                if r["done"]:
                    previous = out
                    continue
                data = self.root / "datasets" / r["dataset"]
                await self._set(round=number, dataset=data.stem, step=0, total=0, losses=[])
                await self._wait_for(data, r["want"], number)
                mixed = self._replay_mix(folder / f"mix-{data.stem}.jsonl", data, r["want"], lesson_data, plan["replay"], number)
                await self._set(note=f"Round {number}: {data.stem} with {plan['replay']:.0%} of every lesson mixed back in ({mixed:,} examples)")
                await self.free_memory()
                shutil.rmtree(out, ignore_errors=True)
                await self._work([*worker, "--base", start, "--data", str(folder / f"mix-{data.stem}.jsonl"), "--adapter-out", str(out),
                                  "--rate", str(plan["rate"]), *(["--adapter-in", str(previous)] if previous else [])])
                previous = out
                r["done"] = True
                save()
            merged = folder / "merged"
            if previous:
                shutil.rmtree(merged, ignore_errors=True)
                await self._set(note="Adding the final rounds into the model")
                await self._work([*worker, "--base", start, "--merge", "--adapter-in", str(previous), "--out", str(merged)])
            else:
                merged = lessons_model
            # 4. The language check: did any lesson get worse once everything was put together?
            if lessons and "report" not in plan:
                checked = lesson_data + [self.root / "datasets" / r["dataset"] for r in finals]
                await self.free_memory()
                before = await self._scores(worker, base, None, checked, "the original model")
                alone = {}
                for r in lessons:
                    alone.update({k: v for k, v in (await self._scores(worker, base, adapter_of(r), [self.root / "datasets" / r["dataset"]],
                                                                       f"the {Path(r['dataset']).stem} lesson on its own")).items()})
                after = await self._scores(worker, str(merged), None, checked, "the finished model")
                plan["report"] = report = language_report(before, alone, after)
                save()
            if merged != lessons_model:
                shutil.rmtree(lessons_model, ignore_errors=True)  # the finished model has it all; free the space
            await self._convert(merged, name, plan["quant"])
            shutil.rmtree(merged, ignore_errors=True)
            plan["finished"] = time.time()
            save()
            report = plan.get("report") or {}
            worse = [k for k, v in report.items() if v.get("worse")]
            note = (f"Finished all {len(plan['rounds'])} rounds. {name}-{plan['quant']} is in your models list. "
                    + (f"Got worse once everything was put together: {', '.join(worse)}." if worse else
                       "No lesson got worse once everything was put together." if report else ""))
            await self._set(state="done", note=note, report=report, finished=time.time())
            if self.models_changed:
                await self.models_changed()
        except asyncio.CancelledError:
            if self.process and self.process.poll() is None:
                self.process.kill()
            plan["stopped"] = time.time()
            self._queue_file(name).write_text(json.dumps(plan, indent=1), "utf-8")
            await self._set(state="stopped", note="Stopped. Finished rounds are kept.")
        except Exception as e:
            plan["last_error"] = {"at": time.time(), "round": self.job.get("round"), "error": str(e)[-1500:]}
            save()
            await self._set(state="error", note=str(e)[-500:])

    def stop(self) -> bool:
        if self.task and not self.task.done():
            self.task.cancel()
            if self.process and self.process.poll() is None:
                self.process.kill()
            return True
        return False


HOLD_OUT_EVERY = 50  # as in coder_train_worker: every 50th example of a lesson is kept back for the language check
WORSE_BY = 0.05  # a lesson counts as worse when the finished model's loss is 5% above its lesson-alone loss


def language_report(before: dict, alone: dict, after: dict) -> dict:
    """Per lesson: its score on the original model, with only its own lesson, and on the finished model (lower is
    better), and whether putting everything together made it worse than its lesson alone."""
    report = {}
    for name in after:
        row = {"original": before.get(name), "lesson_alone": alone.get(name), "finished": after[name]}
        reference = alone.get(name)
        row["worse"] = bool(reference is not None and after[name] > reference * (1 + WORSE_BY))
        report[name] = row
    return report


def _quant_of(name: str) -> str:
    found = re.findall(r"(?:^|[-_.])((?:IQ|Q)\d+(?:_[A-Z0-9]+)*|BF16|F16|F32|FP16)(?=[-_.]|$)", name, re.I)
    return found[-1].upper() if found else ""


def _has_media(row: dict) -> bool:
    return any((isinstance(v, dict) and v.get("src")) or (isinstance(v, list) and v and isinstance(v[0], dict) and v[0].get("src")) for v in row.values())


def _kinds_in(row: dict) -> set[str]:
    """What's in a dataset, going by the files of its first row."""
    kinds = set()
    for value in row.values():
        path = (value.get("path") if isinstance(value, dict) else None) or ""
        suffix = Path(str(path)).suffix.lower()
        if suffix in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"):
            kinds.add("image")
        elif suffix in (".wav", ".mp3", ".flac", ".ogg", ".m4a"):
            kinds.add("audio")
        elif suffix in (".mp4", ".webm", ".mov", ".avi", ".mkv"):
            kinds.add("video")
        elif isinstance(value, str) and value.strip():
            kinds.add("text")
    return kinds or {"text"}


def _has_words(row: dict) -> bool:
    """A row with something in it to read (wikitext, for one, is full of blank lines)."""
    return any((isinstance(v, str) and v.strip()) or (isinstance(v, (list, dict)) and v) or isinstance(v, (int, float)) for v in row.values())


def _zip_has_parquet(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as z:
            return any(n.lower().endswith(".parquet") for n in z.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def _usable(row: dict) -> bool:
    keys = set(row)
    pairs = (("instruction", "output"), ("instruction", "response"), ("question", "answer"), ("prompt", "response"), ("prompt", "completion"),
             ("input", "output"), ("question", "response"), ("query", "response"), ("context", "response"))
    return "messages" in keys or "conversations" in keys or any(a in keys and b in keys for a, b in pairs)
