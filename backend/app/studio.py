"""The shop and workbench behind the Models and Retrain screens, on the laptop and the host's phone.

Browse Hugging Face as you type, see sizes before downloading, and keep picture, video and voice models alongside the
text ones. Host only: this server only listens on this computer, and the control server only lets the host's phone through.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
import uuid
from pathlib import Path

import httpx
from fastapi import Request
from .localai import fetch_file, _sha256, repo_tree

HF = "https://huggingface.co"
REPO = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+")
KINDS = {"text": {"filter": "gguf"},
         "image": {"pipeline_tag": "text-to-image", "filter": "diffusers"},  # the formats this app can load by itself
         "video": {"pipeline_tag": "text-to-video", "filter": "diffusers"},
         "voice": {"pipeline_tag": "text-to-speech", "filter": "transformers"},
         "3d": {"pipeline_tag": "image-to-3d"},
         "embedding": {"filter": "gguf", "pipeline_tag": "feature-extraction"}}
# Some kinds are found under more than one Hugging Face label.
ALSO = {"3d": [{"pipeline_tag": "text-to-3d"}], "embedding": [{"filter": "gguf", "pipeline_tag": "sentence-similarity"}]}
MEDIA_KINDS = ("image", "video", "voice", "3d")
# 3D models this app can run itself (diffusers' own pipelines, safe weights). Others need a program of their own.
RUNNABLE_3D = re.compile(r"^openai/shap-e(-img2img)?$", re.I)
RUNNABLE_3D_REPOS = [{"id": "openai/shap-e-img2img", "note_run": "picture → 3D"}, {"id": "openai/shap-e", "note_run": "words → 3D"}]
MAC_ONLY_AUTHORS = {"mlx-community", "lmstudio-community"}
# Shortcuts for kinds of model people ask for by name. Each is extra search words and/or a Hugging Face label, then a check.
FAMILIES = {
    "slm": {"kind": "text", "about": "Small language models: up to about 4B, quick on any laptop or phone",
            "searches": ["SmolLM", "Qwen3-0.6B", "Qwen3-1.7B", "Qwen3-4B", "Llama-3.2-1B", "Llama-3.2-3B", "gemma-3-1b", "gemma-3-4b", "Phi-4-mini", "LFM2"],
            # a size of 4B or less, but not the "A3B" of a big mixture of experts, nor "4bit"
            "keep": r"(?<![a-z\d.])(0\.\d+|1|1\.\d|2|3|3\.\d|4)b(?![a-z])|smollm|phi-4-mini|tiny|nano|270m|135m|360m|lfm2",
            "drop": r"(?<![a-z\d.])([5-9]|\d{2,})(\.\d+)?b(?![a-z])"},
    "vlm": {"kind": "text", "about": "Vision language models: they see pictures (they come with an mmproj file)",
            "params": {"pipeline_tag": "image-text-to-text"}, "searches": [""]},
    "lam": {"kind": "text", "about": "Large action models: built to click, type and call tools (computer use, function calling)",
            "searches": ["UI-TARS", "xLAM", "ShowUI", "OS-Atlas", "Hammer", "function calling", "GUI-Actor", "OpenCUA"]},
    "moe": {"kind": "text", "about": "Mixture of experts: big models where only a few experts run per word, so they're quicker than their size",
            "searches": ["A3B", "MoE", "Mixtral", "gpt-oss", "OLMoE", "Granite MoE", "A2B"], "keep": r"moe|a\d+(\.\d+)?b|mixtral|gpt-oss|x\d+b"},
    "llama": {"kind": "text", "about": "Meta's Llama models (Llama license: free to use, with a \"Built with Llama\" credit if you sell an app)",
              "searches": ["Llama-3.2", "Llama-3.1", "Llama-3.3", "Llama-4", "llama"], "keep": r"llama"},
    "mac": {"kind": "text", "about": "Models made for Macs (MLX). They don't run on Windows as they are: each has a “Windows version” button that finds the same model as a GGUF",
            "params": {"filter": "mlx"}, "searches": [""]},
    "lcm": {"kind": "image", "about": "Latent consistency models: pictures in 2 to 8 steps instead of 25 or more",
            "searches": ["lcm", "latent-consistency", "turbo", "lightning"]},
}
RUNS_ON = {"gguf": ["Windows", "Mac", "Linux", "Android"], "diffusers": ["Windows", "Mac", "Linux"], "transformers": ["Windows", "Mac", "Linux"],
           "mlx": ["Mac"]}
DATA_KINDS = {"all": None, "text": "modality:text", "image": "modality:image", "audio": "modality:audio", "video": "modality:video"}
RESULTS = 24
TRAINABLE_BILLIONS = 4.0  # more than this won't fit in a 6 GB card, even with only a thin layer being trained
SIZE_CACHE = 400
TIMEOUT = httpx.Timeout(20, read=120)
FETCH_TRIES = 8


def wanted_files(tree: list[dict], allow_bin: bool = False) -> list[dict]:
    """The files a model needs, skipping the same weights in other formats. Only safe weight files, and never its own code.
    allow_bin: for a part that only comes as a PyTorch .bin (Shap-E's renderer), take that too. It's turned into
    .safetensors the first time it runs, read in PyTorch's weights-only mode, which can't run code."""
    files = [f for f in tree if f.get("type") == "file"]
    names = {f["path"] for f in files}
    piped = "model_index.json" in names
    plain = re.compile(r"\.(json|txt|model|spm|vocab|merges)$", re.I)
    keep = []
    for f in files:
        path = f["path"]
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        if allow_bin and folder and path.lower().endswith(".bin") and not any(n.startswith(folder + "/") and n.endswith(".safetensors") for n in names):
            keep.append(f)
        elif path.lower().endswith(".safetensors"):
            if piped and "/" not in path:
                continue  # a one-file copy of what's in its folders
            if ".fp16." not in path and path.replace(".safetensors", ".fp16.safetensors") in names:
                continue  # the smaller copy will do
            if re.search(r"non_ema|ema_only", path):
                continue
            keep.append(f)
        elif plain.search(path) and not path.lower().startswith(("readme", "license")):
            keep.append(f)
    return keep


QUANT = re.compile(r"(?:^|[-_.])((?:IQ|Q)\d+(?:_[A-Z0-9]+)*|BF16|F16|F32|FP16)(?=[-_.]|$)", re.I)


def quant_of(name: str) -> str:
    """How squeezed a model file is, going by its name: Q4_K_M, Q8_0, F16 and so on."""
    found = QUANT.findall(Path(name).stem)
    return found[-1].upper() if found else ""


def size_of(f: dict) -> int:
    return int((f.get("lfs") or {}).get("size") or f.get("size") or 0)


def _quant_order(name: str) -> tuple:
    digits = re.search(r"\d+", name)
    return (int(digits.group()) if digits else 99, name)


MAX_ROW_FILE = 500 * 1024 * 1024


class ModelShop:
    def __init__(self, root: Path, trainer, downloads, on_change=None) -> None:
        self.root = root
        self.trainer = trainer
        self.downloads = downloads
        self.on_change = on_change
        self.jobs: dict[str, dict] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.sizes: dict[str, dict] = {}

    # -- looking -------------------------------------------------------------------------------
    def _headers(self) -> dict:
        return self.downloads._headers() if hasattr(self.downloads, "_headers") else {}

    async def search(self, query: str, kind: str, family: str = "") -> list[dict]:
        """Models of one kind, most downloaded first. family: one of FAMILIES, a shortcut like small or action models."""
        fam = FAMILIES.get(family)
        if fam:
            kind = fam["kind"]
        sets = [KINDS.get(kind) or KINDS["text"], *ALSO.get(kind, [])]
        if fam:
            sets = [{**sets[0], **fam.get("params", {})}]
        words = [s for s in (fam["searches"] if fam else [""])]
        asks = [(f, " ".join(x for x in (query.strip(), w) if x)) for f in sets for w in words]
        expand = [("expand[]", e) for e in ("author", "downloads", "likes", "gated", "pipeline_tag", "library_name", "safetensors", "lastModified", "tags")]
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            async def one(filters, text):
                params = [*filters.items(), ("sort", "downloads"), ("direction", "-1"), ("limit", str(RESULTS)), *expand]
                if text:
                    params.append(("search", text[:100]))
                r = await client.get(f"{HF}/api/models", params=params, headers=self._headers())
                r.raise_for_status()
                return r.json()
            found = await asyncio.gather(*(one(f, t) for f, t in asks), return_exceptions=True)
        if all(isinstance(f, Exception) for f in found):
            raise next(f for f in found if isinstance(f, Exception))
        seen, rows = set(), []
        for m in (m for batch in found if not isinstance(batch, Exception) for m in batch):
            if m["id"] in seen or m.get("private"):
                continue
            seen.add(m["id"])
            if kind == "text" and m.get("pipeline_tag") not in (None, "text-generation", "image-text-to-text", "any-to-any"):
                continue
            if fam and fam.get("keep") and not re.search(fam["keep"], m["id"], re.I):
                continue
            if fam and fam.get("drop") and re.search(fam["drop"], m["id"], re.I):
                continue
            rows.append(self._row(m, kind))
        rows.sort(key=lambda r: -r["downloads"])
        if kind == "3d":  # the ones that run here first, even when Hugging Face files them under another label
            wanted = [r for r in RUNNABLE_3D_REPOS if not query.strip() or query.strip().lower() in r["id"].lower() or "shap" in query.lower()]
            rows = [*({**r, "runnable": True, "format": "diffusers", "runs_on": RUNS_ON["diffusers"], "note": "", "author": "openai",
                       "name": r["id"].split("/")[1], "likes": 0, "gated": False, "billions": 0, "kind": "3d", "license": "mit", "downloads": 0}
                      for r in wanted), *(r for r in rows if r["id"] not in {w["id"] for w in wanted})]
        return rows[:RESULTS * (2 if fam else 1)]

    @staticmethod
    def _row(m: dict, kind: str) -> dict:
        tags = m.get("tags") or []
        if m.get("library_name") == "mlx" or "mlx" in tags:
            library = "mlx"
        elif "gguf" in tags or (kind in ("text", "embedding") and m.get("library_name") != "mlx"):
            library = "gguf"
        else:
            library = m.get("library_name") or ""
        runnable = True
        note = ""
        if kind == "3d":
            runnable = bool(RUNNABLE_3D.match(m["id"]))
            note = "" if runnable else "Needs a program of its own, so this app can't run it yet."
        if library == "mlx":
            runnable, note = False, "Made for Macs (MLX). Use “Windows version” to find the same model as a GGUF that runs here."
        return {"id": m["id"], "author": m.get("author") or m["id"].split("/")[0], "name": m["id"].split("/")[-1], "downloads": m.get("downloads", 0),
                "likes": m.get("likes", 0), "gated": bool(m.get("gated")), "billions": round(((m.get("safetensors") or {}).get("total") or 0) / 1e9, 2),
                "kind": kind, "format": library, "runs_on": RUNS_ON.get(library, []), "runnable": runnable, "note": note,
                "license": next((t.split(":", 1)[1] for t in tags if t.startswith("license:")), "")}

    async def windows_version(self, repo: str) -> list[dict]:
        """A model made for Macs (MLX) as a GGUF, which runs on Windows, Linux, Android and Macs too: the same base model,
        quantized by someone for llama.cpp. Found from the model it says it came from."""
        if not REPO.fullmatch(repo):
            raise ValueError("That doesn't look like a Hugging Face model name")
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            r = await client.get(f"{HF}/api/models/{repo}", params=[("expand[]", "baseModels"), ("expand[]", "cardData")], headers=self._headers())
            r.raise_for_status()
            info = r.json()
            bases = [b["id"] for b in ((info.get("baseModels") or {}).get("models") or [])]
            card = (info.get("cardData") or {}).get("base_model")
            bases += [card] if isinstance(card, str) else list(card or [])
            bases = [b for b in dict.fromkeys(bases) if b.split("/")[0] not in MAC_ONLY_AUTHORS]  # another Mac copy isn't the original
            # mlx-community/Qwen3-4B-4bit → Qwen3-4B, when it doesn't say
            guess = re.sub(r"([-_](\d+bit|[0-9.]+bpw|mlx|bf16|fp16|q\d\w*|dwq\w*|mxfp\d\w*|optimized))+$", "", repo.split("/")[-1], flags=re.I)
            key = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731
            rows, seen = [], set()
            for base in [*bases, None]:
                params = [("filter", "gguf"), ("sort", "downloads"), ("direction", "-1"), ("limit", "8"), ("expand[]", "downloads"), ("expand[]", "author")]
                params.append(("filter", f"base_model:quantized:{base}") if base else ("search", guess))
                found = await client.get(f"{HF}/api/models", params=params, headers=self._headers())
                if found.status_code != 200:
                    continue
                name = key((base or guess).split("/")[-1])
                for m in found.json():
                    if m["id"] not in seen and name in key(m["id"]):  # the same model, not something trained from it
                        seen.add(m["id"])
                        rows.append({"id": m["id"], "author": m.get("author") or m["id"].split("/")[0], "name": m["id"].split("/")[-1],
                                     "downloads": m.get("downloads", 0), "kind": "text", "format": "gguf", "runs_on": RUNS_ON["gguf"], "runnable": True,
                                     "from": base or f"search: {guess}"})
                if rows:
                    break
        return rows[:10]

    async def size(self, repo: str, kind: str) -> dict:
        """How much a download would be. A text model comes in several sizes, so it's a range."""
        if not REPO.fullmatch(repo):
            raise ValueError("That doesn't look like a Hugging Face model name")
        key = f"{kind}:{repo}"
        if key in self.sizes:
            return self.sizes[key]
        if kind in ("text", "embedding"):
            files = [f for f in await self.downloads.files(repo) if not f.get("vision")]
            sizes = sorted(f["size"] for f in files)
            quants = sorted({quant_of(f["file"]) for f in files} - {""}, key=_quant_order)
            found = {"smallest": sizes[0] if sizes else 0, "largest": sizes[-1] if sizes else 0, "files": len(sizes), "quants": quants}
        else:
            found = {"smallest": 0, "largest": 0, "files": 0}
            files = wanted_files(await self._tree(repo), allow_bin=kind == "3d")
            if any(f["path"].lower().endswith(".safetensors") for f in files):  # without weights it's only settings, and it can't run
                total = sum(size_of(f) for f in files)
                found.update(smallest=total, largest=total, files=1)
        if len(self.sizes) >= SIZE_CACHE:
            self.sizes.clear()
        self.sizes[key] = found
        return found

    async def _tree(self, repo: str) -> list[dict]:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            return await repo_tree(client, repo, self._headers())

    async def datasets(self, query: str, kind: str) -> list[dict]:
        params = [("sort", "downloads"), ("direction", "-1"), ("limit", str(RESULTS)), *[("expand[]", e) for e in ("author", "downloads", "likes", "gated", "mainSize", "tags")]]
        if DATA_KINDS.get(kind):
            params.append(("filter", DATA_KINDS[kind]))
        if query.strip():
            params.append(("search", query.strip()[:100]))
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            r = await client.get(f"{HF}/api/datasets", params=params, headers=self._headers())
            r.raise_for_status()
        rows = []
        for d in r.json():
            if d.get("private") or d.get("gated"):
                continue
            tags = d.get("tags") or []
            rows.append({"id": d["id"], "author": d.get("author") or d["id"].split("/")[0], "name": d["id"].split("/")[-1], "downloads": d.get("downloads", 0), "likes": d.get("likes", 0),
                         "size": d.get("mainSize") or 0, "kinds": [t.split(":", 1)[1] for t in tags if t.startswith("modality:")][:4],
                         "rows": next((t.split(":", 1)[1] for t in tags if t.startswith("size_categories:")), "")})
        return rows

    # -- picture, video and voice models --------------------------------------------------------
    def folder(self, kind: str, model_id: str) -> Path:
        if kind not in MEDIA_KINDS or model_id in (".", "..") or not re.fullmatch(r"[\w.-]+", model_id):
            raise ValueError("Unknown model")
        category = (self.root / kind).resolve()
        target = (category / model_id).resolve()
        if category.parent != self.root.resolve() or target.parent != category:
            raise ValueError("That model isn't inside its model folder")
        return target

    @property
    def _choices_path(self) -> Path:
        return self.root / "choices.json"

    def choices(self) -> dict:
        try:
            return json.loads(self._choices_path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def choose(self, kind: str, model_id: str) -> None:
        found = self.choices()
        if model_id and (model_id.endswith(".part") or not self.folder(kind, model_id).is_dir()):
            raise ValueError("That model isn't downloaded")
        found[kind] = model_id
        self.root.mkdir(parents=True, exist_ok=True)
        self._choices_path.write_text(json.dumps(found), "utf-8")

    @staticmethod
    def runnable(kind: str, folder: Path) -> bool:
        """Can the media worker load it? Pictures, video and 3D need the Diffusers layout (model_index.json); some
        repositories ship only their own original format (Wan2.1's, for one), which it can't load. Voice needs a config."""
        if (folder / "own.json").exists():
            return True
        if kind == "voice":
            return (folder / "config.json").exists()
        return (folder / "model_index.json").exists()

    def active(self, kind: str) -> Path | None:
        """The one in use for this kind of job, or the only one there is. One the worker can't load is passed over."""
        chosen = self.choices().get(kind)
        if chosen and not chosen.endswith(".part"):
            try:
                target = self.folder(kind, chosen)
                if target.is_dir() and self.runnable(kind, target):
                    return target
            except ValueError:
                pass
        if chosen == "":
            return None
        folder = self.root / kind
        found = [p for p in folder.iterdir() if p.is_dir() and not p.name.endswith(".part") and self.runnable(kind, p)] if folder.exists() else []
        return sorted(found)[0] if found else None

    def installed(self) -> list[dict]:
        rows, chosen = [], self.choices()
        for kind in MEDIA_KINDS:
            active = self.active(kind)
            folder = self.root / kind
            if not folder.exists():
                continue
            for p in sorted(folder.iterdir()):
                if p.is_dir() and not p.name.endswith(".part"):
                    rows.append({"id": p.name, "kind": kind, "name": p.name.replace("__", "/"), "own": (p / "own.json").exists(), "size": sum(f.stat().st_size for f in p.rglob("*") if f.is_file()),
                                 "runnable": self.runnable(kind, p),
                                 "active": bool(active and active.name == p.name) and chosen.get(kind) != ""})
        return rows

    def delete(self, kind: str, model_id: str) -> None:
        target = self.folder(kind, model_id)
        if not target.is_dir():
            raise ValueError("That model isn't installed")
        shutil.rmtree(target)
        if self.choices().get(kind) == model_id:
            found = self.choices()
            found.pop(kind)
            self._choices_path.write_text(json.dumps(found), "utf-8")

    # -- fetching a model that isn't a single file ----------------------------------------------
    def start(self, repo: str, target: Path, label: str, after=None, allow_bin: bool = False) -> dict:
        if not REPO.fullmatch(repo):
            raise ValueError("That doesn't look like a Hugging Face model name")
        if any(j["repo"] == repo and j["state"] == "downloading" for j in self.jobs.values()):
            raise ValueError("That's already downloading.")
        job = {"id": uuid.uuid4().hex[:10], "repo": repo, "label": label, "state": "downloading", "done": 0, "total": 0, "error": "", "note": "", "allow_bin": allow_bin}
        self.jobs[job["id"]] = job
        self.tasks[job["id"]] = asyncio.create_task(self._fetch(job, target, after))
        return job

    async def diffusers_version(self, repo: str) -> str | None:
        """The Diffusers-layout copy of a picture or video model published in its makers' own format (Wan-AI/Wan2.1-T2V-1.3B
        → Wan-AI/Wan2.1-T2V-1.3B-Diffusers), which the media worker can load. Metadata only."""
        name = repo.split("/")[-1]
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            async def full_pipeline(candidate: str) -> bool:
                r = await client.get(f"{HF}/api/models/{candidate}", headers=self._headers())
                return r.status_code == 200 and any(s.get("rfilename") == "model_index.json" for s in r.json().get("siblings") or [])
            for candidate in (f"{repo}-Diffusers", f"{repo}-diffusers", f"{repo}-hf"):
                if await full_pipeline(candidate):
                    return candidate
            r = await client.get(f"{HF}/api/models", headers=self._headers(), params=[
                ("search", name), ("filter", "diffusers"), ("sort", "downloads"), ("direction", "-1"), ("limit", "10")])
            if r.status_code == 200:
                key = re.sub(r"[^a-z0-9]", "", name.lower())
                for m in r.json():
                    if m["id"] != repo and key in re.sub(r"[^a-z0-9]", "", m["id"].lower()) and await full_pipeline(m["id"]):
                        return m["id"]
        return None

    async def _fetch(self, job: dict, target: Path, after) -> None:
        part = target.with_name(target.name + ".part")
        try:
            tree = await self._tree(job["repo"])
            if target.parent.name in ("image", "video") and not any(f.get("path") == "model_index.json" for f in tree):
                # Its makers' own format: the worker can't load it. Get the Diffusers copy instead of gigabytes of
                # files that would only show up as "can't load" afterwards.
                alternative = await self.diffusers_version(job["repo"])
                if not alternative:
                    raise ValueError(f"{job['repo']} comes in its makers' own format (or is only an add-on), which this app can't "
                                     "load as a picture or video model, and there's no Diffusers version of it. Pick one that "
                                     "lists 'diffusers' as its format.")
                job["note"] = f"Getting {alternative}: the same model in the Diffusers layout this app loads"
                job["requested"], job["repo"] = job["repo"], alternative
                if self.on_change:
                    await self.on_change()
                tree = await self._tree(alternative)
            files = wanted_files(tree, allow_bin=job.get("allow_bin", False))
            if not any(f["path"].lower().endswith(".safetensors") for f in files):
                raise ValueError("This one has no safe weight files, so the app won't load it. Pick another.")
            job["total"] = sum(size_of(f) for f in files)
            room = shutil.disk_usage(self.root.parent if self.root.parent.exists() else Path.home()).free
            if job["total"] * 1.05 > room:
                raise ValueError(f"That needs {job['total'] / 1e9:.1f} GB, and there's only {room / 1e9:.1f} GB free.")
            part.mkdir(parents=True, exist_ok=True)
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=180), follow_redirects=True) as client:
                for f in files:
                    await self._fetch_with_tries(client, job, f, part)
            shutil.rmtree(target, ignore_errors=True)
            part.replace(target)
            (target / "from.json").write_text(json.dumps({"repo": job["repo"], "at": time.time()}), "utf-8")
            job["state"] = "done"
            if after:
                await after(target)
        except asyncio.CancelledError:
            job["state"] = "cancelled"
            raise
        except (ValueError, OSError, httpx.HTTPError) as e:
            job.update(state="error", error=str(e)[:300] or type(e).__name__)
        finally:
            job["ended"] = time.time()
            if self.on_change:
                await self.on_change()

    async def _fetch_with_tries(self, client: httpx.AsyncClient, job: dict, f: dict, part: Path) -> None:
        """Big downloads drop. Each try carries on from what's already here."""
        before = job["done"]
        for attempt in range(FETCH_TRIES):
            job["done"] = before
            try:
                return await self._fetch_file(client, job, f, part)
            except httpx.TransportError:
                if attempt == FETCH_TRIES - 1:
                    raise
                job["note"] = "The connection dropped, trying again"
                await asyncio.sleep(2 * (attempt + 1))

    async def _fetch_file(self, client: httpx.AsyncClient, job: dict, f: dict, part: Path) -> None:
        out = (part / f["path"]).resolve()
        if out == part.resolve() or not out.is_relative_to(part.resolve()):
            raise ValueError("That model contains an unsafe file path")
        out.parent.mkdir(parents=True, exist_ok=True)
        want = size_of(f)
        digest = (f.get("lfs") or {}).get("oid")
        if out.exists() and want and out.stat().st_size == want:
            if not digest or await asyncio.to_thread(_sha256, out) == digest:
                job["done"] += want
                return
            out.unlink()  # corrupt temporary download, never an installed model
        partial = out.with_name(out.name + ".part")
        if out.exists() and not partial.exists():
            out.replace(partial)  # resume temporary files written by earlier app versions
        before = job["done"]
        async def progress(done, total):
            job["done"] = before + done
        await fetch_file(f"{HF}/{job['repo']}/resolve/{job.get('revision', 'main')}/{f['path']}", out, digest, want or None,
                         progress, self._headers(), client=client)
        job["done"] = before + out.stat().st_size

    def cancel(self, job_id: str) -> None:
        task = self.tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        self.jobs.pop(job_id, None)

    def describe_jobs(self) -> list[dict]:
        return [dict(j) for j in self.jobs.values() if j["state"] != "done" or time.time() - j.get("ended", time.time()) < 60]

    # -- training a model you found --------------------------------------------------------------
    async def base_of(self, repo: str) -> dict:
        """A .gguf can't be trained. Its original can, if it's small enough. Finds that, or says why not."""
        if not REPO.fullmatch(repo):
            raise ValueError("That doesn't look like a Hugging Face model name")
        fields = [("expand[]", e) for e in ("safetensors", "baseModels", "cardData", "gated")]
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            async def info(name: str) -> dict:
                r = await client.get(f"{HF}/api/models/{name}", params=fields, headers=self._headers())
                r.raise_for_status()
                return r.json()
            found = await info(repo)
            original = repo
            if not (found.get("safetensors") or {}).get("total"):
                bases = [m["id"] for m in ((found.get("baseModels") or {}).get("models") or [])]
                card = (found.get("cardData") or {}).get("base_model")
                bases += [card] if isinstance(card, str) else list(card or [])
                if not bases:
                    raise ValueError("This one doesn't say which model it came from, and retraining needs the original. You can still make a copy with its own instructions, or make your own from scratch.")
                original = bases[0]
                found = await info(original)
        billions = ((found.get("safetensors") or {}).get("total") or 0) / 1e9
        if not billions:
            raise ValueError(f"{original}, the model this came from, has no safe weight files to train from.")
        if found.get("gated"):
            raise ValueError(f"{original}, the model this came from, needs a Hugging Face account and permission from its maker.")
        if billions > TRAINABLE_BILLIONS:
            raise ValueError(f"{original}, the model this came from, is {billions:.1f} billion numbers. Training it needs far more graphics memory than this laptop has (up to about {TRAINABLE_BILLIONS:.0f} billion fits). You can make a copy with its own instructions, pick a smaller model, or make your own from scratch.")
        return {"repo": original, "billions": round(billions, 2)}


def build_router(ctx) -> "APIRouter":
    """ctx: shop, trainer, downloads, library, media."""
    from fastapi import APIRouter, HTTPException

    router = APIRouter(prefix="/api/studio")
    shop: ModelShop = ctx.shop
    trainer = ctx.trainer
    from .dataset_sources import Sources
    sources = Sources(trainer, getattr(ctx, "creds", None) or (lambda: {}))

    async def guarded(work):
        try:
            return await work
        except (ValueError, ctx.TrainingError) as e:
            raise HTTPException(400, str(e))
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Couldn't reach the site: {type(e).__name__}")

    @router.get("/models")
    async def models(kind: str = "text", q: str = "", family: str = ""):
        return await guarded(shop.search(q, kind, family))

    @router.get("/families")
    def families():
        return {k: {"kind": v["kind"], "about": v["about"]} for k, v in FAMILIES.items()}

    @router.get("/windows_version")
    async def windows_version(repo: str):
        return await guarded(shop.windows_version(repo))

    @router.post("/embedding/choose")
    def embedding_choose(body: dict):
        try:
            ctx.embeddings.choose(str(body.get("id", "")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @router.delete("/embedding")
    def embedding_delete(id: str):
        try:
            ctx.embeddings.delete(id)
        except (ValueError, OSError) as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @router.get("/size")
    async def size(repo: str, kind: str = "text"):
        return await guarded(shop.size(repo, kind))

    @router.get("/files")
    async def files(repo: str):
        found = await guarded(ctx.downloads.files(repo))
        return [{**f, "quant": quant_of(f["file"])} for f in found]

    @router.post("/compress")
    async def compress(body: dict):
        """A smaller copy of a text model, or half the size for one of your own picture, voice or video AIs."""
        async def start():
            if body.get("kind"):
                return trainer.start_half(shop.folder(str(body["kind"]), str(body.get("model"))))
            source = ctx.library.find(str(body.get("model")))
            if not source or not source.get("path"):
                raise ValueError("No such model.")
            return trainer.start_compress(source, str(body.get("quant")), quant_of(source["path"]))
        return await guarded(start())

    @router.get("/datasets")
    async def datasets(kind: str = "all", q: str = ""):
        return await guarded(shop.datasets(q, kind))

    @router.get("/dataset_preview")
    async def dataset_preview(dataset: str, config: str = "", split: str = ""):
        return await guarded(trainer.preview(dataset, config, split))

    @router.post("/dataset_get")
    async def dataset_get(body: dict):
        """rows: how many from the start, or 0 for the whole of that part."""
        async def fetch():
            rows = body.get("rows", 1000)
            trainer.start_dataset(str(body.get("dataset")), str(body.get("config")), str(body.get("split")), int(1000 if rows is None else rows))
            return {"ok": True}
        return await guarded(fetch())

    @router.delete("/dataset_get")
    def dataset_get_stop():
        return {"stopped": trainer.cancel_fetch()}

    # -- datasets from other places: Kaggle, GitHub, or any link ---------------------------------
    @router.get("/datasets_from")
    async def datasets_from(source: str, q: str = ""):
        return await guarded(sources.search(source, q))

    @router.get("/dataset_files")
    async def dataset_files(source: str, id: str):
        return await guarded(sources.files(source, id))

    @router.post("/dataset_from")
    async def dataset_from(body: dict):
        async def start():
            sources.start(str(body.get("source", "")), str(body.get("id", "")), str(body.get("file", "")), str(body.get("name", "")))
            return {"ok": True}
        return await guarded(start())

    @router.delete("/dataset")
    def dataset_delete(name: str):
        trainer.delete_dataset(name)
        return {"ok": True}

    @router.get("/state")
    async def state():
        scanned, media, datasets, bases = await asyncio.gather(asyncio.to_thread(ctx.library.scan), asyncio.to_thread(shop.installed),
                                                               asyncio.to_thread(trainer.local_datasets), asyncio.to_thread(trainer.bases))
        text_jobs = [{**d, "source": "text", "repo": d.get("repo") or ""} for d in ctx.downloads.describe() if d["state"] != "done"]
        media_jobs = [{**j, "source": "shop", "file": j["label"]} for j in shop.describe_jobs() if j["state"] != "done"]
        from .embeddings import SUGGESTED
        embeds = await asyncio.to_thread(ctx.embeddings.installed) if getattr(ctx, "embeddings", None) else []
        return {"text": trainer.your_models(scanned), "media": media, "downloads": [*text_jobs, *media_jobs], "job": trainer.job, "datasets": datasets,
                "embeddings": embeds, "embedding_suggestions": SUGGESTED,
                "tools": ctx.tool_names() if hasattr(ctx, "tool_names") else [], "publish": ctx.publisher.job, "hf_key": bool(ctx.publisher.token()), "bases": bases, "ready": trainer.ready(), "setup_gb": ctx.setup_gb, "dataset_note": trainer.dataset_note,
                "dataset_busy": bool(trainer.dataset_task and not trainer.dataset_task.done())}

    @router.delete("/dataset_note")
    def dataset_note_clear():
        if not (trainer.dataset_task and not trainer.dataset_task.done()):
            trainer.dataset_note = ""
        return {"ok": True}

    @router.post("/download")
    async def download(body: dict):
        repo, kind = str(body.get("repo", "")), str(body.get("kind", "text"))

        async def start():
            if kind == "text":
                return await ctx.downloads.start(repo, str(body.get("file", "")))
            if kind == "embedding":  # their own folder: never offered for chatting
                return await ctx.downloads.start(repo, str(body.get("file", "")), into=ctx.embeddings.root)
            if kind not in MEDIA_KINDS:
                raise ValueError("Unknown kind of model")
            if kind == "3d" and not RUNNABLE_3D.match(repo):
                raise ValueError("This 3D model needs a program of its own, so the app can't run it yet. openai/shap-e-img2img (picture to 3D) "
                                 "and openai/shap-e (words to 3D) run here.")

            async def finished(target: Path) -> None:
                if shop.choices().get(kind) in (None, ""):
                    shop.choose(kind, target.name)  # the first of a kind is the one to use
            return shop.start(repo, shop.folder(kind, repo.replace("/", "__")), repo, finished, allow_bin=kind == "3d")
        return await guarded(start())

    @router.delete("/download/{job_id}")
    async def cancel(job_id: str, source: str = "shop"):
        if source == "text":
            ctx.downloads.cancel(job_id)
            ctx.downloads.items.pop(job_id, None) if hasattr(ctx.downloads, "items") else None
        else:
            shop.cancel(job_id)
        return {"ok": True}

    @router.post("/dataset_make")
    async def dataset_make(body: dict):
        async def start():
            return trainer.make_dataset(str(body.get("name", "")), str(body.get("for", "")), str(body.get("kind", "text")))
        return await guarded(start())

    @router.get("/dataset_rows")
    async def dataset_rows(name: str):
        async def start():
            return trainer.dataset_rows(name)
        return await guarded(start())

    @router.post("/dataset_row")
    async def dataset_row(request: Request):
        """Words alone, or a file with words about it. Sent as a form, since a file can be big."""
        async def start():
            form = await request.form()
            name, sent = str(form.get("name", "")), form.get("file")
            if sent is not None and hasattr(sent, "read"):
                data = await sent.read(MAX_ROW_FILE + 1)
                if len(data) > MAX_ROW_FILE:
                    raise ValueError("That file is too big: 500 MB at most.")
                if form.get("import"):
                    return {"rows": await asyncio.to_thread(trainer.import_rows, name, sent.filename, data)}
                return {"rows": await asyncio.to_thread(trainer.add_media_row, name, sent.filename, data, str(form.get("words", "")))}
            return {"rows": trainer.add_text_row(name, str(form.get("ask", "")), str(form.get("answer", "")))}
        return await guarded(start())

    @router.delete("/dataset_row")
    async def dataset_row_remove(name: str, index: int):
        async def start():
            trainer.remove_row(name, index)
            return {"ok": True}
        return await guarded(start())

    @router.post("/dataset_ai")
    async def dataset_ai(body: dict):
        """The AI drafts rows into the dataset, where you can read them and take out any you don't want."""
        async def start():
            name, about = str(body.get("name", "")), str(body.get("about", "")).strip()[:2000]
            if not about:
                raise ValueError("Say what the examples should be about.")
            count = max(1, min(20, int(body.get("count") or 10)))
            reply = await ctx.write_text([{"role": "system", "content": "You write training examples for a small AI. Reply with only JSON lines, one object on each line, each with the keys \"ask\" and \"answer\". No other words and no numbering."},
                                          {"role": "user", "content": f"Write {count} varied examples about: {about}"}])
            added = 0
            for line in str(reply).splitlines():
                try:
                    row = json.loads(line.strip().strip(","))
                    if isinstance(row, dict) and str(row.get("ask", "")).strip() and str(row.get("answer", "")).strip():
                        trainer.add_text_row(name, row["ask"], row["answer"])
                        added += 1
                except ValueError:
                    continue
            if not added:
                raise ValueError("The AI didn't write anything usable. Try again, or try another model.")
            return {"added": added}
        return await guarded(start())

    @router.post("/publish")
    async def publish(body: dict):
        """Datasets and AIs you made here, to your own Hugging Face account. Private unless you say otherwise."""
        async def start():
            kind, ident = str(body.get("kind", "")), str(body.get("id", ""))
            if kind == "dataset":
                source, name = trainer._mine(ident)[0], Path(ident).stem
            elif kind == "text":
                found = ctx.library.find(ident)
                if not found or not found.get("path") or Path(found["path"]).parent != trainer.models_dir:
                    raise ValueError("You can only upload AIs you made here.")
                source, name = Path(found["path"]), found["name"]
            else:
                if not ident.startswith("own-"):
                    raise ValueError("You can only upload AIs you made here.")
                source, name = shop.folder(kind, ident), ident.removeprefix("own-")
            return ctx.publisher.start(kind, name, str(body.get("repo", "")).strip(), body.get("public") is not True, source, body.get("checked") is True)
        return await guarded(start())

    @router.post("/train_your_own")
    async def train_your_own(body: dict):
        """Gets the original of a model, small enough to train, and leaves it ready in the Train tab."""
        async def start():
            found = await shop.base_of(str(body.get("repo", "")))
            base = found["repo"]
            local = trainer.base_folder(base)
            if not local.exists():
                shop.start(base, local, f"{base}, to train")
            return {"base": f"local:{local.name}", "repo": base}
        return await guarded(start())

    @router.post("/train")
    async def train(body: dict):
        async def start():
            return trainer.start(str(body.get("base")), str(body.get("dataset")), str(body.get("name")), int(body.get("steps") or 200), quant=str(body.get("quant") or "Q4_K_M"), drop_dataset=body.get("delete_dataset") is True)
        return await guarded(start())

    @router.post("/scratch")
    async def scratch(body: dict):
        async def start():
            return trainer.start_scratch(str(body.get("kind")), str(body.get("dataset")), str(body.get("name")), int(body.get("steps") or 500), str(body.get("size") or "small"), str(body.get("quant") or "Q4_K_M"), drop_dataset=body.get("delete_dataset") is True)
        return await guarded(start())

    @router.post("/prune")
    async def prune(body: dict):
        """Trim a model: its least useful weights, or whole layers. The result is a new model; the original stays."""
        async def start():
            return trainer.start_prune(str(body.get("base", "")), str(body.get("method", "weights")), float(body.get("amount") or 20),
                                       str(body.get("dataset") or ""), str(body.get("name", "")), str(body.get("quant") or "Q4_K_M"))
        return await guarded(start())

    @router.get("/bigger")
    async def bigger_state():
        found = await ctx.lending()
        return {"on": bool(ctx.runner.settings.get("bigger")), "lending": found.get("names", []), "devices": found.get("devices", 0), "spread_over": ctx.runner.spread_over}

    @router.post("/bigger")
    async def bigger_set(body: dict):
        on = bool(body.get("on"))
        ctx.runner.save_settings(bigger=on)
        await ctx.runner.stop()
        await ctx.lend(on)
        return await bigger_state()

    @router.post("/stop")
    def stop():
        return {"stopped": trainer.stop()}

    @router.get("/media")
    def media_models():
        """The downloaded picture, video, voice and 3D models, and which one each kind uses (Models, and each agent)."""
        return shop.installed()

    @router.post("/choose")
    def choose(body: dict):
        try:
            shop.choose(str(body.get("kind")), str(body.get("id")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @router.delete("/media")
    def delete_media(kind: str, id: str):
        try:
            shop.delete(kind, id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @router.post("/copy")
    def copy(body: dict):
        source = ctx.library.find(str(body.get("model")))
        if not source or not source.get("path"):
            raise HTTPException(404, "No such model.")
        try:
            made = trainer.copy_model(source, str(body.get("name")), str(body.get("instructions") or ""))
        except (ctx.TrainingError, OSError) as e:
            raise HTTPException(400, str(e))
        ctx.library.forget()
        return made

    return router
