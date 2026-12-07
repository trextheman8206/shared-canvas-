"""Datasets from places other than Hugging Face: Kaggle, GitHub, and any direct link to a data file.

Each is only searched and downloaded as data (CSV, JSON, JSON lines, Parquet, text, or a zip of those), then turned into
the app's own dataset format by dataset_worker.py. Nothing downloaded is ever run.

Kaggle needs your Kaggle key (Improve → keys, or C:\\Users\\<you>\\.kaggle\\kaggle.json). GitHub works without one, with a
low limit on searches; a GitHub token saved in the same place raises it.
"""
from __future__ import annotations

import base64
import re
import shutil
import time
from pathlib import Path, PurePosixPath
from typing import Callable
from urllib.parse import quote, unquote, urlparse

import httpx

from .discovery import _load_kaggle_creds
from .training import TrainingError

KAGGLE = "https://www.kaggle.com/api/v1"
GITHUB = "https://api.github.com"
READABLE = (".parquet", ".csv", ".tsv", ".jsonl", ".json", ".txt", ".zip")
REF = re.compile(r"[\w.-]{1,100}/[\w.-]{1,120}")
MAX_DOWNLOAD = 20 * 1024 ** 3
TIMEOUT = httpx.Timeout(30, read=600)
SOURCES = ("kaggle", "github", "link")


class Sources:
    def __init__(self, trainer, creds: Callable[[], dict]) -> None:
        self.trainer = trainer
        self.creds = creds

    # -- keys ------------------------------------------------------------------------------------
    def _kaggle(self) -> dict:
        found = _load_kaggle_creds(self._saved())
        if not found:
            raise TrainingError("Kaggle needs your Kaggle key: on kaggle.com go to Settings → API → Create New Token, then put the "
                                "kaggle.json it gives you in C:\\Users\\<you>\\.kaggle\\ (or add it on the Improve page's keys).")
        return {"Authorization": "Basic " + base64.b64encode(f"{found[0]}:{found[1]}".encode()).decode()}

    def _github(self) -> dict:
        token = self._saved().get("github_token")
        return {"Accept": "application/vnd.github+json", "User-Agent": "SharedCanvas-Datasets", **({"Authorization": f"Bearer {token}"} if token else {})}

    def _saved(self) -> dict:
        try:
            return self.creds() or {}
        except Exception:
            return {}

    # -- searching ---------------------------------------------------------------------------------
    async def search(self, source: str, query: str) -> list[dict]:
        query = str(query or "").strip()[:100]
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            if source == "kaggle":
                reply = await client.get(f"{KAGGLE}/datasets/list", params={"search": query, "sortBy": "hottest" if not query else "relevance"}, headers=self._kaggle())
                if reply.status_code in (401, 403):
                    raise TrainingError("Kaggle didn't accept your key. Make a new token on kaggle.com and save it again.")
                reply.raise_for_status()
                return [{"id": d["ref"], "name": d.get("title") or d["ref"], "author": d["ref"].split("/")[0], "about": str(d.get("subtitle") or "")[:200],
                         "size": int(d.get("totalBytes") or 0), "downloads": int(d.get("downloadCount") or 0), "license": d.get("licenseName") or "",
                         "url": f"https://www.kaggle.com/datasets/{d['ref']}"} for d in reply.json() if d.get("ref")]
            if source == "github":
                rows = []
                for q in ([f"{query} topic:dataset", f"{query} dataset in:name,description"] if query else ["topic:dataset"]):
                    reply = await client.get(f"{GITHUB}/search/repositories", params={"q": q.strip(), "sort": "stars", "per_page": 24}, headers=self._github())
                    if reply.status_code in (403, 429):
                        raise TrainingError("GitHub says to slow down: wait a minute and search again.")
                    reply.raise_for_status()
                    for d in reply.json().get("items") or []:
                        if d["full_name"] not in {r["id"] for r in rows}:
                            rows.append({"id": d["full_name"], "name": d["name"], "author": d["owner"]["login"], "about": str(d.get("description") or "")[:200],
                                         "size": int(d.get("size") or 0) * 1024, "downloads": int(d.get("stargazers_count") or 0),
                                         "license": (d.get("license") or {}).get("spdx_id") or "", "url": d["html_url"]})
                    if len(rows) >= 12:
                        break
                return rows
        raise TrainingError("Unknown place to search.")

    async def files(self, source: str, ident: str) -> list[dict]:
        """The data files inside a Kaggle dataset or GitHub repository, biggest first."""
        if not REF.fullmatch(ident):
            raise TrainingError("That isn't a dataset name.")
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            if source == "kaggle":
                reply = await client.get(f"{KAGGLE}/datasets/list/{ident}", headers=self._kaggle())
                reply.raise_for_status()
                listing = reply.json()
                found = listing.get("datasetFiles") if isinstance(listing, dict) else listing
                return sorted(({"file": f.get("name") or f.get("nameNullable") or "", "size": int(f.get("totalBytes") or f.get("totalBytesNullable") or 0)} for f in found or []),
                              key=lambda f: -f["size"])
            if source == "github":
                repo = await client.get(f"{GITHUB}/repos/{ident}", headers=self._github())
                repo.raise_for_status()
                branch = repo.json().get("default_branch") or "main"
                tree = await client.get(f"{GITHUB}/repos/{ident}/git/trees/{quote(branch)}", params={"recursive": "1"}, headers=self._github())
                tree.raise_for_status()
                found = [{"file": n["path"], "size": int(n.get("size") or 0)} for n in tree.json().get("tree") or []
                         if n.get("type") == "blob" and PurePosixPath(n["path"]).suffix.lower() in READABLE and not n["path"].lower().endswith(("package.json", "tsconfig.json", "package-lock.json"))]
                return sorted(found, key=lambda f: -f["size"])[:300]
        raise TrainingError("Unknown place.")

    # -- downloading --------------------------------------------------------------------------------
    def start(self, source: str, ident: str, file: str, name: str) -> None:
        if source not in SOURCES:
            raise TrainingError("Unknown place.")
        if source == "link":
            url = ident.strip()
            parts = urlparse(url)
            if parts.scheme != "https" or not parts.hostname:
                raise TrainingError("Use a full https:// link to a data file.")
            if re.search(r"(^|\.)huggingface\.co$", parts.hostname) and "/datasets/" in parts.path and "/resolve/" not in parts.path:
                raise TrainingError("That's a Hugging Face dataset page: find it under Hugging Face instead, which can get all of it.")
            label = unquote(PurePosixPath(parts.path).name) or parts.hostname
        else:
            if not REF.fullmatch(ident):
                raise TrainingError("That isn't a dataset name.")
            if file and (file.startswith(("/", "\\")) or ".." in PurePosixPath(file).parts):
                raise TrainingError("That isn't a file in it.")
            label = f"{ident}{f' ({file})' if file else ''}"
        clean = re.sub(r"[^\w.-]+", "_", name or (PurePosixPath(file).stem if file else ident.split("/")[-1] if source != "link" else Path(label).stem)).strip("._")[:60] or "dataset"
        self.trainer.start_fetch(label, lambda: self._fetch(source, ident, file, clean, label))

    async def _fetch(self, source: str, ident: str, file: str, name: str, label: str) -> dict:
        folder = self.trainer.root / "datasets"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{name}.jsonl"
        n = 2
        while target.exists():
            target, n = folder / f"{name}-{n}.jsonl", n + 1
        temp = folder / f".{target.stem}.download"
        shutil.rmtree(temp, ignore_errors=True)
        temp.mkdir()
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
                if source == "kaggle":
                    url = f"{KAGGLE}/datasets/download/{ident}" + (f"/{quote(file)}" if file else "")
                    got = temp / ("all.zip" if not file else f"1{PurePosixPath(file).suffix.lower() or '.bin'}")
                    await self.trainer._stream_to(client, url, got, label, self._kaggle(), MAX_DOWNLOAD)
                    if got.suffix != ".zip" and _is_zip(got):  # Kaggle zips big single files
                        got = got.rename(got.with_suffix(".zip"))
                elif source == "github":
                    path = quote(file)
                    got = temp / f"1{PurePosixPath(file).suffix.lower()}"
                    await self.trainer._stream_to(client, f"https://raw.githubusercontent.com/{ident}/HEAD/{path}", got, label, {"User-Agent": "SharedCanvas-Datasets"}, MAX_DOWNLOAD)
                    if got.stat().st_size < 400 and got.read_bytes().startswith(b"version https://git-lfs"):  # a big file kept with Git LFS
                        await self.trainer._stream_to(client, f"https://media.githubusercontent.com/media/{ident}/HEAD/{path}", got, label, {"User-Agent": "SharedCanvas-Datasets"}, MAX_DOWNLOAD)
                else:
                    suffix = PurePosixPath(urlparse(ident).path).suffix.lower()
                    got = temp / f"1{suffix if suffix in READABLE else '.bin'}"
                    await self.trainer._stream_to(client, ident, got, label, {"User-Agent": "SharedCanvas-Datasets"}, MAX_DOWNLOAD)
                    if got.suffix == ".bin":
                        got = got.rename(got.with_suffix(_guess(got)))
            if got.suffix.lower() not in READABLE:
                raise TrainingError("That isn't a kind of file a dataset can be made from. Use CSV, JSON, JSON lines, Parquet, text, or a zip of them.")
            rows = await self.trainer.convert_files([got], target, label)
            if not rows:
                target.unlink(missing_ok=True)
                raise TrainingError("There were no rows in that download that could be read.")
            target.with_suffix(".about.json").write_text(__import__("json").dumps({"from": source, "source": ident, "file": file, "got": time.time()}), "utf-8")
            return {"name": target.stem, "rows": rows}
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(temp, ignore_errors=True)


def _is_zip(path: Path) -> bool:
    with path.open("rb") as f:
        return f.read(4) == b"PK\x03\x04"


def _guess(path: Path) -> str:
    """A link with no file ending: what it is, from its first bytes."""
    with path.open("rb") as f:
        head = f.read(2048)
    if head.startswith(b"PK\x03\x04"):
        return ".zip"
    if head.startswith(b"PAR1"):
        return ".parquet"
    text = head.decode("utf-8", "replace").lstrip()
    if text.startswith("{"):
        return ".jsonl" if "\n{" in text else ".json"
    if text.startswith("["):
        return ".json"
    if "," in text.split("\n", 1)[0]:
        return ".csv"
    return ".txt"
