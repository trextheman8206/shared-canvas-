"""Kaggle GPU jobs: send a Python script to Kaggle as a private notebook, check on it, fetch what it made.

Kaggle runs notebooks as batch jobs (not a live chat server), so this suits training runs and long scripts.
Uses the Kaggle key saved in Training settings, or ~/.kaggle/kaggle.json. Every job is private.
Jobs are remembered in <big data>/kaggle/jobs.json; outputs land in <big data>/kaggle/<slug>/.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import httpx

API = "https://www.kaggle.com/api/v1"
MAX_SCRIPT_BYTES = 1_000_000
MAX_OUTPUT_FILE_BYTES = 2_000_000_000


class KaggleError(Exception):
    pass


def _root() -> Path:
    from .localai import big_data_root
    return big_data_root() / "kaggle"


def creds(saved: dict | None = None) -> tuple[str, str] | None:
    from .discovery import _load_kaggle_creds
    return _load_kaggle_creds(saved)


def _slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "job"
    return f"sc-{s}-{time.strftime('%Y%m%d-%H%M%S')}"


class Jobs:
    def __init__(self, saved_creds: dict | None = None, root: Path | None = None) -> None:
        self.saved = saved_creds
        self.root = root or _root()
        self.file = self.root / "jobs.json"

    # -- bookkeeping ---------------------------------------------------------------------------
    def list(self) -> list[dict]:
        try:
            return json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            return []

    def _save(self, jobs: list[dict]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(jobs, indent=1), "utf-8")

    def find(self, which: str | None) -> dict:
        jobs = self.list()
        if not jobs:
            raise KaggleError("No Kaggle jobs yet. Start one: /kaggle run <path to a .py file>")
        if not which:
            return jobs[-1]
        hits = [j for j in jobs if which in j["slug"]]
        if len(hits) != 1:
            raise KaggleError(f"{'No' if not hits else 'More than one'} job matches {which!r}. /kaggle jobs lists them.")
        return hits[0]

    def _client(self) -> httpx.AsyncClient:
        c = creds(self.saved)
        if not c:
            raise KaggleError("Add your Kaggle key first: kaggle.com → Settings → API → Create New Token, "
                              "then put kaggle.json in C:\\Users\\<you>\\.kaggle\\ (or enter it in Training settings).")
        return httpx.AsyncClient(auth=c, timeout=60, follow_redirects=True)

    # -- Kaggle API ----------------------------------------------------------------------------
    async def run(self, script: Path, *, gpu: bool = True, internet: bool = True) -> dict:
        script = Path(script).expanduser()
        if script.suffix.lower() != ".py" or not script.is_file():
            raise KaggleError(f"That isn't a .py file I can find: {script}")
        text = script.read_text("utf-8", errors="replace")
        if len(text.encode()) > MAX_SCRIPT_BYTES:
            raise KaggleError("That script is over 1 MB. Put big data in a Kaggle dataset instead.")
        client = self._client()  # says how to add a key if there isn't one
        user = creds(self.saved)[0]
        slug = _slug(script.stem)
        body = {"slug": f"{user}/{slug}", "newTitle": slug, "text": text, "language": "python", "kernelType": "script",
                "isPrivate": True, "enableGpu": gpu, "enableTpu": False, "enableInternet": internet,
                "datasetDataSources": [], "competitionDataSources": [], "kernelDataSources": [], "categoryIds": []}
        async with client:
            r = await client.post(f"{API}/kernels/push", json=body)
        data = _json(r)
        if data.get("error"):
            raise KaggleError(f"Kaggle refused the job: {data['error']}")
        job = {"slug": slug, "user": user, "script": str(script), "gpu": gpu, "started": time.time(),
               "url": data.get("url") or f"https://www.kaggle.com/code/{user}/{slug}", "status": "queued"}
        self._save(self.list() + [job])
        return job

    async def status(self, which: str | None = None) -> dict:
        job = self.find(which)
        async with self._client() as client:
            r = await client.get(f"{API}/kernels/status", params={"userName": job["user"], "kernelSlug": job["slug"]})
        data = _json(r)
        job["status"] = str(data.get("status") or "unknown").lower().removeprefix("kernelworkerstatus.")
        job["failure"] = data.get("failureMessage") or None
        self._save([job if j["slug"] == job["slug"] else j for j in self.list()])
        return job

    async def output(self, which: str | None = None) -> tuple[dict, list[Path]]:
        job = self.find(which)
        into = self.root / job["slug"]
        into.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        async with self._client() as client:
            r = await client.get(f"{API}/kernels/output", params={"userName": job["user"], "kernelSlug": job["slug"]})
            data = _json(r)
            if data.get("log"):
                (into / "log.txt").write_text(str(data["log"]), "utf-8")
                saved.append(into / "log.txt")
            for f in data.get("files") or []:
                name = Path(str(f.get("fileName") or "")).name  # never a path Kaggle chose: just the file name
                if not name or not f.get("url"):
                    continue
                async with client.stream("GET", f["url"]) as resp:
                    resp.raise_for_status()
                    size, target = 0, into / name
                    with open(target, "wb") as out:
                        async for chunk in resp.aiter_bytes():
                            size += len(chunk)
                            if size > MAX_OUTPUT_FILE_BYTES:
                                raise KaggleError(f"{name} is over 2 GB; download it from {job['url']}")
                            out.write(chunk)
                saved.append(target)
        return job, saved


def _json(r: httpx.Response) -> dict:
    if r.status_code in (401, 403):
        raise KaggleError("Kaggle didn't accept the key. Make a new token on kaggle.com → Settings → API.")
    if r.status_code >= 400:
        raise KaggleError(f"Kaggle answered {r.status_code}: {r.text[:200]}")
    try:
        data = r.json()
    except ValueError as e:
        raise KaggleError("Kaggle sent back something that isn't JSON") from e
    return data if isinstance(data, dict) else {}
