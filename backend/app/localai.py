"""Run local models with no other app installed: the llama.cpp server, plus models from Hugging Face.

Everything lives in %LOCALAPPDATA%\\SharedCanvas rather than in the app folder, because the app folder
can be inside OneDrive and multi-gigabyte models must not be synced. Models that LM Studio, Ollama or the
Hugging Face cache already downloaded are found and used in place, so nothing is downloaded twice.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import quote, urljoin, urlsplit

import httpx
import psutil

# A fixed build: nightly llama.cpp releases change flags from day to day, and these hashes are what's checked.
RUNTIME_TAG = "b12081"
RUNTIME_BASE = f"https://github.com/ggml-org/llama.cpp/releases/download/{RUNTIME_TAG}"
BUILDS = {
    "cuda": [(f"llama-{RUNTIME_TAG}-bin-win-cuda-13.4-x64.zip", "ceaa587bfb07febbcd5e8e447bd8348b63e90a9d9e26455cd1d08f1c78f67f60"),
             ("cudart-llama-bin-win-cuda-13.4-x64.zip", "738f8c251ac22b70c3ae6f83a10cf222725df0395246a2cf58f32bdb85fbe668")],
    "vulkan": [(f"llama-{RUNTIME_TAG}-bin-win-vulkan-x64.zip", "3acd5ef61102e61cb46a01a7ef29b15bbabac916e9af38f52a57fdeb322801f0")],
    "cpu": [(f"llama-{RUNTIME_TAG}-bin-win-cpu-x64.zip", "563d4800833c364be0a0ffc99bb90597c57c9c1b67a85fee593538ea0be8b347")],
}
PRISM_TAG = "prism-b12128-d7b2896"
PRISM_BASE = f"https://github.com/PrismML-Eng/llama.cpp/releases/download/{PRISM_TAG}"
PRISM_BUILDS = {
    "cuda": [(f"llama-{PRISM_TAG}-bin-win-cuda-13.3-x64.zip", "86c6546685ffe2f0954bac062d0bdb347694a2b5eee6f5ddeb1bbfe82d2be1b6"),
             ("cudart-llama-bin-win-cuda-13.3-x64.zip", "1462a050eb4c684921ba51dcc4cc488a036674c3e73e9945ee705b854808d03e")],
    "vulkan": [(f"llama-{PRISM_TAG}-bin-win-vulkan-x64.zip", "ec1479514a34272c815b3d194046d27003867aa9c95069d9cd3031b5c31e01ff")],
}
PRISM_FILE_TYPES = {141, 142, 143}  # PQ2_0, the older PQ2_0 file-type ID, and PTQ1_0
CUDA_13_MIN_DRIVER = 580
HF = "https://huggingface.co"
REPO = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+")
FILE = re.compile(r"[\w.\-/ ]+\.gguf", re.I)

CONTEXT_TOKENS = 32768
PARALLEL_SLOTS = 2  # answers at the same time, while someone else is using the AI. Alone it's 1, measured about 7% faster.
TOKEN_HISTORY_BYTES, TOKEN_HISTORY_KEEP = 1_000_000, 3000
ALONE_AFTER_SECONDS = 900  # how long after anyone else's last message this counts as just you again
CACHE_RAM_MB = 256  # cap remembered prompts separately from the model's live context
LOW_MEMORY_CONTEXT = 8192  # /ram low
LOW_MEMORY_CACHE_MB = 64
LOW_MEMORY_IDLE_MINUTES = 3
GPU_SPARE_MB = 700  # Windows and the mini model need some graphics memory too
MOE_FIT_BUFFER_MB = 1024
LOAD_TIMEOUT = 600  # seconds
IDLE_UNLOAD_MINUTES = 10
OLD_IDLE_DEFAULT = 20  # what used to be saved for everyone: moved to the new default, but a choice of anything else stays
SCAN_SECONDS = 15

Progress = Callable[[dict], Awaitable[None]]


def big_data_root() -> Path:
    """Training tools and picture models: several GB. Kept in the home folder, where every copy of the app sees the same files."""
    return Path(os.environ.get("CW_BIG_DATA") or Path.home() / "SharedCanvasData")


def drive_shelf() -> Path:
    """Models kept on Google Drive. They're listed with the rest; picking one copies it to this laptop first,
    because running a model straight from G: would stream gigabytes over the internet for every load."""
    return Path(os.environ.get("CW_DRIVE_MODELS") or r"G:\My Drive\Shared Canvas Models")


DRIVE_SPARE_BYTES = 10 * 1024**3  # leave this much free on C: after copying a model down


def data_root() -> Path:
    base = os.environ.get("CW_LOCALAI_DIR") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SharedCanvas"
    return Path(base)


def nvidia_info() -> dict | None:
    """{driver, total_mb, free_mb} of the NVIDIA card, or None without one."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=driver_version,memory.total,memory.free", "--format=csv,noheader,nounits"],
                             executable=exe, capture_output=True, text=True, timeout=8, creationflags=_NO_WINDOW).stdout
        driver, total, free = [part.strip() for part in out.splitlines()[0].split(",")]
        return {"driver": int(driver.split(".")[0]), "total_mb": int(total), "free_mb": int(free)}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def gpu_room() -> int:
    """Bytes of model that fit in graphics memory. Without an NVIDIA card this is a cautious guess."""
    gpu = nvidia_info()
    return (gpu["total_mb"] - GPU_SPARE_MB) * 1_048_576 if gpu else 4 * 1_073_741_824


def best_build() -> str:
    gpu = nvidia_info()
    if gpu and gpu["driver"] >= CUDA_13_MIN_DRIVER:
        return "cuda"
    return "vulkan"  # older NVIDIA drivers, AMD and Intel: slightly slower than CUDA, far faster than CPU


async def fetch_file(url: str, dest: Path, sha256: str | None, size: int | None, report: Callable[[int, int], Awaitable[None]],
                     headers: dict | None = None, client: httpx.AsyncClient | None = None) -> None:
    """Download with resume, then check the hash. The file only gets its real name once it's verified."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    wanted = {**(headers or {}), **({"Range": f"bytes={have}-"} if have else {})}
    async with contextlib.AsyncExitStack() as resources:
        if client is None:
            client = await resources.enter_async_context(httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(60, connect=15)))
        async with client.stream("GET", url, headers=wanted) as r:
            if r.status_code == 416:  # the partial file is already complete
                if not part.exists() or not (sha256 or size) or (size and have != size):
                    raise RuntimeError("The partial download is incomplete; restart this download")
                remote = re.fullmatch(r"bytes \*/(\d+)", r.headers.get("content-range", ""))
                if remote and have != int(remote.group(1)):
                    raise RuntimeError("The download changed; restart this download")
            elif r.status_code in (401, 403):
                raise PermissionError("Hugging Face refused this download. The model may need you to accept its licence "
                                      "on its page, and an HF_TOKEN key.")
            elif r.status_code >= 400:
                raise RuntimeError(f"download failed: HTTP {r.status_code}")
            else:
                resumed = r.status_code == 206
                if resumed:
                    region = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", r.headers.get("content-range", ""))
                    if (region and int(region.group(1)) != have) or (not region and not sha256):
                        raise RuntimeError("The server didn't confirm the requested download range")
                total = size or (int(r.headers.get("content-length", 0)) + (have if resumed else 0))
                done, last = (have if resumed else 0), 0.0
                with part.open("ab" if resumed else "wb") as out:
                    async for chunk in r.aiter_bytes(1024 * 1024):
                        await asyncio.to_thread(out.write, chunk)
                        done += len(chunk)
                        if time.monotonic() - last > 0.5:
                            last = time.monotonic()
                            await report(done, total)
    if size and part.stat().st_size != size:
        raise RuntimeError("The download is incomplete (its size doesn't match). Try again to resume it.")
    if sha256:
        digest = await asyncio.to_thread(_sha256, part)
        if digest != sha256:
            part.unlink(missing_ok=True)
            raise RuntimeError("the downloaded file is damaged (its checksum doesn't match). Try again.")
    part.replace(dest)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def safe_extract(archive: Path, target: Path) -> None:
    root = target.resolve()
    with zipfile.ZipFile(archive) as z:
        for member in z.infolist():
            path = (root / member.filename).resolve()
            if not path.is_relative_to(root):
                raise RuntimeError(f"unsafe path in the download: {member.filename}")
        z.extractall(root)


class Runtime:
    """The llama.cpp server program itself."""

    def __init__(self, root: Path, *, prism: bool = False) -> None:
        self.dir = root / "runtime" / (PRISM_TAG if prism else RUNTIME_TAG)
        self.release_base = PRISM_BASE if prism else RUNTIME_BASE
        self.builds = PRISM_BUILDS if prism else BUILDS
        self.state: dict = {"installing": False, "done": 0, "total": 0, "error": None}

    @property
    def exe(self) -> Path | None:
        found = next(iter(sorted(self.dir.glob("*/llama-server.exe"))), None)
        return found

    def build(self) -> str | None:
        return self.exe.parent.name if self.exe else None

    async def install(self, report: Progress, build: str | None = None) -> Path:
        build = build or best_build()
        files = self.builds[build]
        self.state = {"installing": True, "done": 0, "total": 0, "error": None}
        target = self.dir / build
        cache = self.dir / "downloads"
        try:
            finished = 0
            for name, digest in files:
                archive = cache / name

                async def progress(done: int, total: int, base: int = finished) -> None:
                    self.state.update(done=base + done, total=base + total)
                    await report({"stage": "runtime", **self.state})
                await fetch_file(f"{self.release_base}/{name}", archive, digest, None, progress)
                finished += archive.stat().st_size
            for name, _ in files:
                await asyncio.to_thread(safe_extract, cache / name, target)
            shutil.rmtree(cache, ignore_errors=True)
            if not (target / "llama-server.exe").exists():
                raise RuntimeError("the download didn't contain llama-server.exe")
            self.state.update(installing=False)
            await report({"stage": "runtime", **self.state})
            return target / "llama-server.exe"
        except BaseException as e:
            self.state.update(installing=False, error=str(e))
            await report({"stage": "runtime", **self.state})
            raise

    async def add_second_gpu(self) -> bool:
        """The NVIDIA build can't see a Radeon by itself. One small file from the Vulkan build lets it."""
        exe = self.exe
        if not exe or exe.parent.name != "cuda":
            return False
        dll = exe.parent / "ggml-vulkan.dll"
        if not dll.exists():
            name, digest = self.builds["vulkan"][0]
            archive = self.dir / "vulkan-download" / name

            async def quiet(done: int, total: int) -> None:
                pass
            await fetch_file(f"{self.release_base}/{name}", archive, digest, None, quiet)
            with zipfile.ZipFile(archive) as z:
                dll.write_bytes(z.read("ggml-vulkan.dll"))
            shutil.rmtree(archive.parent, ignore_errors=True)
        return True

def list_gpu_devices(exe: Path) -> dict[str, str]:
    """What this runner can use, like {'CUDA0': 'NVIDIA ...', 'Vulkan1': 'AMD Radeon 740M Graphics'}."""
    try:
        out = subprocess.run([str(exe), "--list-devices"], executable=str(exe), capture_output=True, text=True,
                             errors="replace", timeout=30, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return {}
    return dict(re.findall(r"^\s*(\w+\d+): ([^(\n]+?) \(", out.stdout + out.stderr, re.M))


class Library:
    """Every GGUF model on this PC: our own downloads, plus what other apps have already downloaded."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "models"
        self._scanned: tuple[float, list[dict]] | None = None

    def _roots(self) -> list[tuple[str, Path]]:
        home = Path.home()
        if os.environ.get("CW_ONLY_APP_MODELS"):
            return [("app", self.dir)]
        return [("app", self.dir), ("trained", big_data_root() / "models"), ("downloaded", big_data_root() / "downloads"),
                ("LM Studio", home / ".lmstudio" / "models"), ("LM Studio", home / ".cache" / "lm-studio" / "models"),
                ("Hugging Face", Path(os.environ.get("HF_HOME") or home / ".cache" / "huggingface") / "hub"),
                ("Google Drive", drive_shelf())]  # last, so a copy already on the laptop wins

    @staticmethod
    def _model_id(source: str, root: Path, path: Path) -> str:
        parts = path.relative_to(root).parts
        if source == "Hugging Face" and parts[0].startswith("models--"):
            return "/".join(parts[0].split("--")[1:]) + "/" + path.name
        return "/".join(parts)

    def scan(self, *, refresh: bool = False) -> list[dict]:
        """Walking these folders takes a moment and routing asks often, so the answer is kept briefly."""
        if not refresh and self._scanned and time.monotonic() - self._scanned[0] < SCAN_SECONDS:
            return self._scanned[1]
        models = self._scan()
        self._scanned = (time.monotonic(), models)
        return models

    def forget(self) -> None:
        self._scanned = None

    def drafters(self) -> list[dict]:
        """Speed-up drafter files found by the last scan (they aren't models, so scan() leaves them out)."""
        self.scan()
        return list(getattr(self, "_drafters", []))

    def drafter_for(self, model: dict) -> dict | None:
        """The drafter published for this model: in the same model folder (one repository), else named after it."""
        here = Path(model["path"]).parent.name.lower()
        stem = re.sub(r"[-_.](?:uncensored|instruct|it|chat|gguf)\b|[-_.](?:ad-)?(?:ud-)?(?:iq|q|bf|f)\d\w*$", "", model["name"].lower())
        mine = [d for d in self.drafters() if d["kind"] != "draft-mtp" or not self._has_own_guesser(model)]
        return (next((d for d in mine if Path(d["path"]).parent.name.lower() == here), None)
                or next((d for d in mine if stem and stem in d["name"].lower()), None))

    @staticmethod
    def _has_own_guesser(model: dict) -> bool:
        return gguf_uint(model["path"], ".nextn_predict_layers") > 0

    def _scan(self) -> list[dict]:
        found: dict[str, dict] = {}
        drafters: list[dict] = []
        for source, root in self._roots():
            if not root.exists():
                continue
            for path in root.rglob("*.gguf"):
                lower = path.name.lower()
                if is_projector(lower) or path.name.endswith(".part"):
                    continue
                try:
                    kind = drafter_kind(path)
                except OSError:
                    continue
                if kind:
                    drafters.append({"id": self._model_id(source, root, path), "path": str(path), "name": path.stem,
                                     "kind": kind, "size": path.stat().st_size, "source": source})
                    continue
                split = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", lower)
                if split and split.group(1) != "00001":
                    continue
                try:
                    if split:
                        stem = path.name[:split.start()]
                        shards = [path.with_name(f"{stem}-{i:05}-of-{int(split.group(2)):05}.gguf") for i in range(1, int(split.group(2)) + 1)]
                        if not all(p.is_file() for p in shards):
                            continue
                        size = sum(p.stat().st_size for p in shards)
                    else:
                        size = path.stat().st_size
                except OSError:
                    continue
                vision = projector_for(path)
                found.setdefault(self._model_id(source, root, path), {
                    "id": self._model_id(source, root, path), "path": str(path), "size": size, "source": source,
                    "name": path.stem, "vision_file": str(vision) if vision else None,
                    "mini": is_mini(size) and source not in ("trained", "Google Drive"),  # one you made is yours to chat with, however small
                    **({"on_drive": True, "tier": self.drive_tier(size)} if source == "Google Drive" else {})})
        if not os.environ.get("CW_ONLY_APP_MODELS"):
            found.update({m["id"]: m for m in self._ollama() if m["id"] not in found})
        self._drafters = drafters
        return sorted(found.values(), key=lambda m: m["id"].lower())

    @staticmethod
    def _ollama() -> list[dict]:
        """Ollama keeps a model as a hash-named GGUF blob, listed by a small manifest file."""
        root = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
        out = []
        for manifest in (root / "manifests").rglob("*") if (root / "manifests").exists() else ():
            if not manifest.is_file():
                continue
            try:
                layers = json.loads(manifest.read_text("utf-8")).get("layers", [])
                digest = next(l["digest"] for l in layers if l.get("mediaType") == "application/vnd.ollama.image.model")
                blob = root / "blobs" / digest.replace(":", "-")
                size = blob.stat().st_size
            except (OSError, ValueError, StopIteration, AttributeError):
                continue
            name = f"{manifest.parent.name}:{manifest.name}"
            out.append({"id": f"ollama/{name}", "path": str(blob), "size": size, "source": "Ollama", "name": name,
                        "vision_file": None, "mini": is_mini(size)})
        return out

    def find(self, model_id: str) -> dict | None:
        return next((m for m in self.scan() if m["id"] == model_id), None)

    # -- Google Drive shelf ----------------------------------------------------------------------
    _memory_bytes: int | None = None

    @classmethod
    def drive_tier(cls, size: int) -> str:
        """laptop: fits in memory + graphics memory, copied down when picked. storage: kept on Drive only."""
        if cls._memory_bytes is None:
            gpu = nvidia_info()
            cls._memory_bytes = psutil.virtual_memory().total + (gpu["total_mb"] * 1_048_576 if gpu else 0)
        return "laptop" if size < cls._memory_bytes - 2 * 1024**3 else "storage"

    @staticmethod
    def _drive_files(model: dict) -> list[Path]:
        path = Path(model["path"])
        split = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", path.name, re.I)
        files = ([path.with_name(f"{path.name[:split.start()]}-{i:05}-of-{int(split.group(2)):05}.gguf") for i in range(1, int(split.group(2)) + 1)]
                 if split else [path])
        return files + ([Path(model["vision_file"])] if model.get("vision_file") else [])

    def fetch_from_drive(self, model: dict, say: Callable[[str], None] | None = None) -> dict:
        """Copy a Drive model (with its shards and picture reader) into our own models folder under the same id,
        so from then on it's an ordinary laptop model. Delete it in Models to give the space back: Drive keeps it."""
        if model.get("tier") == "storage":
            raise RuntimeError(f"{model['name']} ({model['size'] / 1024**3:.0f} GB) is too big to run on this laptop. "
                               "It stays on Google Drive as storage.")
        files = self._drive_files(model)
        total = sum(p.stat().st_size for p in files)
        free = shutil.disk_usage(self.dir.anchor if self.dir.exists() else Path.home().anchor).free
        if total + DRIVE_SPARE_BYTES > free:
            raise RuntimeError(f"{model['name']} needs {total / 1024**3:.1f} GB, and only {free / 1024**3:.1f} GB is free on this laptop "
                               f"(keeping {DRIVE_SPARE_BYTES // 1024**3} GB spare). Delete a model in Models, then try again.")
        root = drive_shelf()
        done = 0
        for src in files:
            dest = self.dir / src.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_file() and dest.stat().st_size == src.stat().st_size:
                done += dest.stat().st_size
                continue
            part = dest.with_name(dest.name + ".part")  # the scan skips .part files, so a half copy is never offered
            with open(src, "rb") as fin, open(part, "wb") as fout:
                while chunk := fin.read(16 * 1024 * 1024):
                    fout.write(chunk)
                    done += len(chunk)
                    if say:
                        say(f"Copying {model['name']} from Google Drive… {done * 100 // max(total, 1)}% of {total / 1024**3:.1f} GB")
            os.replace(part, dest)
        self.forget()
        local = self.find(model["id"])
        if not local or local.get("on_drive"):
            raise RuntimeError("The copy from Google Drive didn't show up in the models folder")
        return local

    DELETABLE = {"app", "trained", "LM Studio", "Hugging Face"}  # Ollama's blobs are shared between its models: not here

    def delete(self, model_id: str) -> None:
        """A model file, from the folder it was found in, and nowhere else. The person confirms first, in Models."""
        model = self.find(model_id)
        if not model or model["source"] not in self.DELETABLE:
            raise PermissionError("That model can't be deleted from here")
        path = Path(model["path"])
        roots = [root for source, root in self._roots() if source == model["source"]]
        if not any(root.exists() and path.resolve().is_relative_to(root.resolve()) for root in roots):
            raise PermissionError("That file isn't in its model folder")
        stem = re.sub(r"-\d{5}-of-\d{5}$", "", path.stem)
        for part in [path, *path.parent.glob(f"{stem}-*-of-*.gguf")]:
            part.unlink(missing_ok=True)
        self.forget()
        # Its leftover folder goes only in our own folders, and never the folder all the models sit in.
        own = model["source"] in ("app", "trained") and any(path.parent.resolve() != r.resolve() for r in roots)
        if own and (not any(path.parent.glob("*.gguf")) or not any(p for p in path.parent.glob("*.gguf") if not is_projector(p.name))):
            shutil.rmtree(path.parent, ignore_errors=True)


MINI_MAX_BYTES = 1_100_000_000
PROJECTOR = re.compile(r"mmproj|(?:^|[-_.])projector(?:[-_.]|$)", re.I)


def is_mini(size: int) -> bool:
    return size <= MINI_MAX_BYTES


def is_projector(name: str) -> bool:
    """A vision add-on (llama.cpp "mmproj") rather than a model, however the publisher names it: mmproj-F16.gguf,
    Ternary-Bonsai-2.5-27B-mmproj-BF16.gguf, model.mmproj-q8_0.gguf ... Only checking the start of the name made the
    download list offer a projector as the smallest "model" and the library list it as one that can't load."""
    return bool(PROJECTOR.search(os.path.basename(name)))


def projector_for(model: Path) -> Path | None:
    """The vision add-on beside a model, preferring the one whose name shares the most with the model's."""
    found = sorted(p for p in model.parent.glob("*.gguf") if is_projector(p.name))
    if not found:
        return None
    name = model.name.lower()
    return max(found, key=lambda p: len(os.path.commonprefix([p.name.lower(), name])))


QUANT_IN_NAME = re.compile(r"[-_. ]((?:I?Q\d+(?:_[A-Z0-9]+)*)|BF16|F16|F32|FP16)(?=$|[-_. ])", re.I)


def split_version(name: str) -> tuple[str, str]:
    """'Bonsai-27B-Q8_0' -> ('Bonsai-27B', 'Q8_0'): the same model at different sizes go together."""
    found = list(QUANT_IN_NAME.finditer(name))
    if not found:
        return name, ""
    last = found[-1]
    return (name[:last.start()] + name[last.end():]).strip("-_. ") or name, last.group(1).upper()


def gguf_layer_count(path: str) -> int:
    """How many layers a model has, from the start of its file, without loading it."""
    return gguf_uint(path, ".block_count")


def gguf_uint(path: str, field: str) -> int:
    """Find an integer in the GGUF metadata, without reading the tensors."""
    return gguf_numbers(path, field).get(field, 0)


def gguf_numbers(path: str, *fields: str) -> dict[str, int]:
    try:
        stamp = Path(path).stat()
    except OSError:
        return {}
    return dict(_gguf_numbers(path, stamp.st_size, stamp.st_mtime_ns, fields))


@lru_cache(maxsize=256)
def _gguf_numbers(path: str, size: int, mtime: int, fields: tuple[str, ...]) -> tuple[tuple[str, int], ...]:
    """Read metadata once for a particular version of a model file."""
    import struct
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    found: dict[str, int] = {}
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"GGUF":
                return ()
            f.read(12)
            count = struct.unpack("<Q", f.read(8))[0]

            def text() -> str:
                length = struct.unpack("<Q", f.read(8))[0]
                if length > 65536:
                    raise ValueError("GGUF metadata key is too long")
                return f.read(length).decode("utf-8", "replace")

            def skip(kind: int) -> None:
                if kind == 8:
                    f.seek(struct.unpack("<Q", f.read(8))[0], 1)
                elif kind == 9:
                    inner, n = struct.unpack("<I", f.read(4))[0], struct.unpack("<Q", f.read(8))[0]
                    if inner == 8:
                        if n > 2_000_000:
                            raise ValueError("GGUF string array is too long")
                        for _ in range(n):
                            f.seek(struct.unpack("<Q", f.read(8))[0], 1)
                    else:
                        f.seek(sizes[inner] * n, 1)
                else:
                    f.seek(sizes[kind], 1)
            for _ in range(min(count, 5000)):
                if f.tell() >= size:
                    break
                key, kind = text(), struct.unpack("<I", f.read(4))[0]
                field = next((name for name in fields if key == name or (name.startswith(".") and key.endswith(name))), None)
                if field and kind in (4, 5):
                    found[field] = struct.unpack("<I", f.read(4))[0]
                    if len(found) == len(fields):
                        break
                else:
                    skip(kind)
    except (OSError, struct.error, KeyError, ValueError, OverflowError):
        pass
    return tuple(found.items())


def gguf_text(path: str, field: str) -> str:
    """A text value from the GGUF metadata (e.g. general.architecture), without reading the tensors."""
    try:
        stamp = Path(path).stat()
    except OSError:
        return ""
    return _gguf_text(path, stamp.st_size, stamp.st_mtime_ns, field)


@lru_cache(maxsize=512)
def _gguf_text(path: str, size: int, mtime: int, field: str) -> str:
    import struct
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"GGUF":
                return ""
            f.read(12)
            count = struct.unpack("<Q", f.read(8))[0]

            def text(limit: int = 65536) -> str:
                length = struct.unpack("<Q", f.read(8))[0]
                if length > limit:
                    raise ValueError("GGUF text is too long")
                return f.read(length).decode("utf-8", "replace")
            for _ in range(min(count, 5000)):
                key, kind = text(), struct.unpack("<I", f.read(4))[0]
                if kind == 8:
                    if key == field:
                        return text(1 << 20)
                    f.seek(struct.unpack("<Q", f.read(8))[0], 1)
                elif kind == 9:
                    inner, n = struct.unpack("<I", f.read(4))[0], struct.unpack("<Q", f.read(8))[0]
                    if inner == 8:
                        if n > 2_000_000:
                            raise ValueError("GGUF string array is too long")
                        for _ in range(n):
                            f.seek(struct.unpack("<Q", f.read(8))[0], 1)
                    else:
                        f.seek(sizes[inner] * n, 1)
                else:
                    f.seek(sizes[kind], 1)
    except (OSError, struct.error, KeyError, ValueError, OverflowError):
        pass
    return ""


# Files that only draft for a bigger model (llama.cpp speculative decoding): they can't be chatted with on their own,
# so they're kept out of the model list and used automatically next to the model they belong to.
DRAFTER_ARCHS = {"dflash": "draft-dflash", "dspark": "draft-dspark", "eagle3": "draft-eagle3"}


DRAFTER_NAME = re.compile(r"(?:^|/)(?:mtp|dspark|dflash|eagle3?|draft(?:er)?)(?:/|[-_])", re.I)


def is_drafter_file(name: str) -> bool:
    """A drafter by its name in a repository listing: MTP/mtp-Qwen4-35B-A3B-Q4_K.gguf, dspark-Inkling-2-Mini-Q8_0.gguf.
    Listed as models, they looked like tiny 'best quality' versions that fit any graphics card."""
    return bool(DRAFTER_NAME.search(name))


def drafter_kind(path: Path) -> str | None:
    """The --spec-type a drafter file needs, or None for a normal model."""
    name = path.name.lower()
    if name.startswith("mtp-") or path.parent.name.lower() == "mtp":
        return "draft-mtp"  # an MTP head exported on its own (convert_hf_to_gguf --mtp)
    if path.stat().st_size > 3 * MINI_MAX_BYTES:
        return None  # drafters are small: never read the metadata of a big model just to check
    return DRAFTER_ARCHS.get(gguf_text(str(path), "general.architecture"))


def model_attention(path: str) -> dict:
    keys = (".block_count", ".attention.sliding_window", ".attention.indexer.top_k", ".full_attention_interval")
    values = gguf_numbers(path, *keys)
    return dict(zip(("layers", "window", "indexed_tokens", "full_attention_interval"),
                    (values.get(key, 0) for key in keys)))


def load_flags(options: dict, default_context: int) -> list[str]:
    """Your choices for a model, as what the model server understands. With nothing chosen it fills the graphics card by
    itself, and uses memory-mapping, which reads what doesn't fit straight from the SSD."""
    flags = ["-c", str(options.get("context") or default_context)]
    layers = options.get("gpu_layers")
    flags += ["--fit", "on"] if layers is None else ["--fit", "off", "-ngl", str(int(layers))]
    # The bundled Windows runner's DIO loader uses buffered ReadFile and disables mmap. On a system
    # short on RAM that forces more weights into private memory instead of letting Windows reclaim pages.
    mode = {"ssd": "mmap", "ram": "none", "locked": "mlock", "fast_ssd": "mmap" if os.name == "nt" else "dio"}.get(options.get("memory"))
    if mode:
        flags += ["--load-mode", mode]
    if options.get("kv_cache") == "q8":
        flags += ["--flash-attn", "on", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0"]
    if options.get("full_window_cache"):
        flags += ["--swa-full"]
    return flags


def fit_options(options: dict, model: dict, context: int, free_mb: int) -> dict:
    """Honor an on-machine tuning result while leaving room for context and display buffers."""
    if (options.get('prefer_full_gpu') and options.get('gpu_layers') is None
            and int(options.get('context') or context) <= CONTEXT_TOKENS
            and model['size'] + 1500 * 1_048_576 <= free_mb * 1_048_576):
        return {**options, 'gpu_layers': 99}
    return options


def memory_options(options: dict, size: int, ram_bytes: int, vram_bytes: int) -> dict:
    """Keep Windows from paging private model buffers when resident weights could not fit."""
    if options.get("memory") in ("ram", "locked") and size + 256 * 1_048_576 > ram_bytes + vram_bytes:
        return {**options, "memory": "ssd"}
    return options


def moe_fit_targets(gpu: dict, places: int) -> tuple[int, ...]:
    # On the tested 6 GiB CUDA card this leaves more expert weights on the GPU.
    # Use the conservative fit with other GPU workloads or more concurrent sessions.
    if places == 1 and gpu["total_mb"] == 6144 and gpu["free_mb"] >= 5500:
        return (384, MOE_FIT_BUFFER_MB)
    return (MOE_FIT_BUFFER_MB,)


MEMORY_LOAD_ERROR = re.compile(r"outof(?:device|host)memory|out of (?:device |host )?memory|not enough memory|"
                               r"(?:failed|unable) to (?:allocate|fit)|cannot allocate memory|does not fit", re.I)
CACHE_LOAD_ERROR = re.compile(r"flash.attention|flash_attn|quantiz\w+ [kv] cache|kv cache", re.I)


def speed_flags(mini: dict | None, mode: str, built_in: bool = False) -> list[str]:
    """How replies get sped up. A mini model guesses a few words ahead and the real model checks them all at
    once, which is cheaper than writing them one at a time. Wrong guesses are thrown away, so the reply is
    still entirely the real model's. Some models carry their own guesser (built_in): one extra layer trained
    with the model, so it needs no second model in memory. Without either, the 'repeat' mode guesses from text
    already in the conversation, which costs no memory and helps most when code or text gets repeated back."""
    if mode == "off":
        return []
    if mini:
        return ["-md", mini["path"], "-ngld", "99", "--spec-type", "draft-simple", "--spec-draft-n-max", "16",
                "--spec-draft-n-min", "2", "--spec-draft-p-min", "0.75"]
    if built_in:
        # Measured on the RTX 3050 with SC-Coder v13 (Qwen3.5 4B) writing Rust, HTML, CSS and JS: 6.1 tokens a
        # second without it, 12.6 with it, keeping 62-100% of its guesses. The 0.8B mini model ran out of memory.
        return ["--spec-type", "draft-mtp"]
    return ["--spec-type", "ngram-mod"]


def has_built_in_guesser(path: str) -> bool:
    """Qwen3.5 and similar models ship a next-word-prediction layer (MTP) that can draft for the model itself."""
    return gguf_uint(path, ".nextn_predict_layers") > 0


# Qwen's published settings for precise coding with Qwen3.5 (SC-Coder is a Qwen3.5 4B). Without them llama.cpp's own
# defaults apply (temperature 0.8, top_k 40, min_p 0.05) plus the app's light repeat penalty, which also counts against
# the braces, semicolons and keywords that code repeats on purpose.
QWEN_HYBRID_CODING = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0, "presence_penalty": 0.0, "repeat_penalty": 1.0}


def sampling_for(path: str) -> dict:
    """Sampling a model's makers recommend, where known. Qwen3.5 and Qwen3-Next mix in full attention every few layers,
    which their files record and no other family's do."""
    return dict(QWEN_HYBRID_CODING) if gguf_uint(path, ".full_attention_interval") > 0 else {}


class Job:
    """Windows closes this with our process, even after a crash or a kill, and that ends the model server. So it
    can never linger and hold on to the graphics memory."""

    def __init__(self) -> None:
        self.handle = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes as wt

        class Basic(ctypes.Structure):
            _fields_ = [("a", ctypes.c_longlong), ("b", ctypes.c_longlong), ("LimitFlags", wt.DWORD),
                        ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wt.DWORD), ("f", ctypes.c_size_t),
                        ("g", wt.DWORD), ("h", wt.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("Io", ctypes.c_ulonglong * 6), ("h", ctypes.c_size_t * 4)]

        kernel = ctypes.windll.kernel32
        kernel.CreateJobObjectW.restype = wt.HANDLE
        kernel.OpenProcess.restype = wt.HANDLE
        self._kernel = kernel
        handle = kernel.CreateJobObjectW(None, None)
        info = Extended()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if handle and kernel.SetInformationJobObject(wt.HANDLE(handle), 9, ctypes.byref(info), ctypes.sizeof(info)):
            self.handle = handle

    def add(self, pid: int) -> None:
        if not self.handle:
            return
        from ctypes import wintypes as wt
        process = self._kernel.OpenProcess(0x0101, False, pid)  # PROCESS_TERMINATE | PROCESS_SET_QUOTA
        if process:
            self._kernel.AssignProcessToJobObject(wt.HANDLE(self.handle), wt.HANDLE(process))
            self._kernel.CloseHandle(wt.HANDLE(process))


class Runner:
    """The one model loaded right now, in its own llama.cpp server process."""

    isolated = False
    isolated_key = ""
    spread_to = None  # async, gives the addresses of devices lending their power to one big model
    spread_over: list = []

    def __init__(self, root: Path, runtime: Runtime, library: Library, notify: Progress | None = None) -> None:
        self.root, self.runtime, self.library = root, runtime, library
        self.prism_runtime = Runtime(root, prism=True)
        self.notify = notify
        self.settings_path = root / "settings.json"
        self.process: subprocess.Popen | None = None
        self.port = 0
        self.context_limit: int | None = None
        self.load_profile: dict | None = None
        self.loaded_runtime: str | None = None
        self.model: dict | None = None
        self.mini: dict | None = None
        self.built_in_guesser = False
        self.mode = "off"
        self.state = "idle"  # idle | loading | ready | error
        self.low_memory = False
        self.detail = ""
        self.last_used = 0.0
        self.speed: dict = {}
        self.places, self._other_at, self._change_places = 1, 0.0, False
        self.task = ""  # what the current reply is for, for the token history
        self.is_quiet = None  # is nobody mid-answer? A change of places restarts the model, so it waits for that
        self.using_both = False
        self.mapped_moe = False
        self._lock = asyncio.Lock()
        self._use = asyncio.Condition()
        self._media_swap = asyncio.Lock()
        self._inference_calls = 0
        self._swapping = False
        self._job = Job()
        self._watcher: asyncio.Task | None = None
        self.settings = self._load_settings()

    # -- settings ------------------------------------------------------------------------------
    def _load_settings(self) -> dict:
        data = {"default": None, "mini": "auto", "gpus": "auto", "idle_minutes": IDLE_UNLOAD_MINUTES}
        with contextlib.suppress(OSError, ValueError):
            data.update(json.loads(self.settings_path.read_text("utf-8")))
        return data

    def save_settings(self, **changes) -> None:
        self.settings.update(changes)
        self.root.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(json.dumps(self.settings), "utf-8")

    def default_model(self) -> dict | None:
        """The last one used, or else the biggest model that fits in graphics memory (bigger is smarter, and
        a model that spills into normal memory runs many times slower)."""
        models = self.library.scan()
        chosen = next((m for m in models if m["id"] == self.settings["default"]), None)
        if chosen:
            return chosen
        full = models  # draft eligibility does not prevent a small model from being the main AI
        room = gpu_room()
        fits = [m for m in full if m["size"] <= room]
        return max(fits, key=lambda m: m["size"]) if fits else min(full, key=lambda m: m["size"], default=None)

    def pick_mini(self, model: dict) -> dict | None:
        """Which mini model goes with this model. Same family guesses best: their words are alike."""
        choice = self.settings["mini"]
        if choice in ("off", "repeat"):
            return None
        minis = [m for m in self.library.scan() if m["mini"] and m["id"] != model["id"]]
        if choice != "auto":
            return next((m for m in minis if m["id"] == choice), None)
        # Measured on an RTX 3050: a model too big for the graphics card more than doubled on code (2.4 to 5.5
        # tokens a second), but one that fits got slower on normal writing (28 to 20), so it only goes on where it pays.
        if model["size"] <= gpu_room():
            return None
        family = _family(model["name"])
        return next((m for m in minis if _family(m["name"]) == family), None)

    def speed_mode(self) -> str:
        return "off" if self.settings["mini"] == "off" else "on"

    # -- status --------------------------------------------------------------------------------
    def someone_else(self) -> None:
        """Another person or device is using the AI, so it should answer more than one at a time."""
        self._other_at = time.monotonic()

    def places_wanted(self) -> int:
        return PARALLEL_SLOTS if self._other_at and time.monotonic() - self._other_at < ALONE_AFTER_SECONDS else 1

    @property
    def default_context(self) -> int:
        return LOW_MEMORY_CONTEXT if self.low_memory else CONTEXT_TOKENS

    def context_capacity(self, model_id: str | None = None) -> dict:
        loaded = self.model if self.state == "ready" and self.alive() else None
        if loaded and (not model_id or loaded["id"] == model_id):
            model, limit = loaded, self.context_limit
        else:
            model = self.library.find(model_id) if model_id else self.default_model()
            limit = None
        if not model:
            return {"model": model_id, "limit": None}
        options = (self.settings.get("model_options") or {}).get(model["id"]) or {}
        return {"model": model["name"], "limit": limit or options.get("context") or self.default_context,
                "model_max": gguf_uint(model["path"], ".context_length") or None,
                "source": "loaded" if limit else "configured"}

    def describe(self) -> dict:
        return {"state": self.state, "detail": self.detail, "model": self.model and self.model["id"], "spread_over": self.spread_over, "sharing": self.places > 1,
                "mini": self.mini and self.mini["id"], "built_in_guesser": self.built_in_guesser, "both_gpus": self.using_both, "vision": bool(self.model and self.model.get("vision_loaded")),
                "speed": self.speed, "settings": self.settings, "runtime_release": self.loaded_runtime,
                "mapped_moe": self.mapped_moe, "context": self.context_limit, "load_profile": self.load_profile}

    async def _told(self) -> None:
        if self.notify:
            await self.notify({"stage": "runner", **self.describe()})

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def alive(self) -> bool:
        return bool(self.process and self.process.poll() is None)

    # -- running -------------------------------------------------------------------------------
    async def ensure(self, model_id: str | None = None, pictures: bool = False) -> dict:
        """Have this model (or the default) loaded and answering. Picture reading takes up graphics memory that
        can push a model partly off the card, making it several times slower, so it only loads once a message
        actually has a picture, and then stays until the model is next reloaded."""
        self.last_used = time.monotonic()
        async with self._lock:
            self._change_places = self.alive() and self.state == "ready" and self.places != self.places_wanted() and bool(self.is_quiet is None or self.is_quiet())
            model = self.library.find(model_id) if model_id else (self.model if self.alive() else self.default_model())
            if not model:
                drafter = next((d for d in self.library.drafters() if d["id"] == model_id), None) if model_id else None
                if drafter:
                    raise RuntimeError(f"{drafter['name']} is a speed-up drafter, not a model: it only guesses ahead for the "
                                       "model it was made for, so it can't load on its own. Download that model (from the same "
                                       "page) and it's used automatically to make it faster.")
                raise RuntimeError("No model yet. Open 📥 Models and download one.")
            if model.get("on_drive"):  # kept on Google Drive: copy it to the laptop first, then it loads like any other
                self.state, self.detail = "loading", f"Copying {model['name']} from Google Drive…"
                await self._told()
                def say(text: str) -> None:
                    self.detail = text
                copy = asyncio.create_task(asyncio.to_thread(self.library.fetch_from_drive, model, say))
                try:
                    while not copy.done():
                        await asyncio.wait({copy}, timeout=2)
                        await self._told()
                    model = copy.result()
                except Exception:
                    self.state, self.detail = ("ready" if self.alive() else "idle"), ""
                    await self._told()
                    raise
            same = self.alive() and self.state == "ready" and self.model and self.model["id"] == model["id"] and not self._change_places
            if same and (self.model.get("vision_loaded") or not pictures or not model.get("vision_file")):
                return self.model
            if getattr(self, "wait_for_card", None):  # a picture/video/3D job has the whole card: load after it, not over it
                async def say(text: str) -> None:
                    self.state, self.detail = "loading", text
                    await self._told()
                await self.wait_for_card(say)
            await self._stop_locked()
            await self._start(model, pictures)
            return self.model

    async def _start(self, model: dict, pictures: bool = False) -> None:
        self.state, self.detail, self.model = "loading", f"Loading {model['name']}…", dict(model)
        await self._told()
        try:
            file_type = await asyncio.to_thread(gguf_uint, model["path"], "general.file_type")
            requires_prism = file_type in PRISM_FILE_TYPES
            stock = self.runtime.exe
            prism_cuda = self.prism_runtime.dir / "cuda" / "llama-server.exe"
            # The verified Prism CUDA build is faster for the 1-bit Bonsai text model. Keep the established
            # runtime for vision, lending and the two-GPU path.
            fast_bonsai = (file_type == 40 and model["name"].casefold().startswith("bonsai-27b-")
                           and prism_cuda.is_file() and stock and stock.parent.name == "cuda"
                           and not (pictures or self.settings.get("bigger") or self.settings.get("gpus") == "both"))
            runtime = self.prism_runtime if requires_prism or fast_bonsai else self.runtime
            exe = prism_cuda if fast_bonsai else runtime.exe
            if not exe:
                if self.isolated:
                    raise RuntimeError("Local isolation needs a model runner that is already installed.")
                async def forward(update: dict) -> None:
                    if self.notify:
                        await self.notify(update)
                self.detail = "Getting the model runner (first time only)…"
                await self._told()
                exe = await runtime.install(forward)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                self.port = probe.getsockname()[1]
            # The server can't use a mini model on a message with a picture (the reply comes back empty).
            self.mini = None if pictures and model.get("vision_file") or self.low_memory else self.pick_mini(model)
            if self.settings.get("gpus") == "both":
                self.mini = None  # both together ran the 3050 out of memory and crashed
            servers = await self.spread_to() if not self.isolated and self.settings.get("bigger") and self.spread_to else []
            self.spread_over = servers
            options = (self.settings.get("model_options") or {}).get(model["id"]) or {}
            single_cuda = exe.parent.name == "cuda" and not (servers or pictures or self.settings.get("gpus") == "both")
            gpu = await asyncio.to_thread(nvidia_info) if single_cuda else None
            self.mapped_moe = False
            if gpu and options.get("gpu_layers") is None and model["size"] > (gpu["total_mb"] - GPU_SPARE_MB) * 1_048_576:
                self.mapped_moe = await asyncio.to_thread(gguf_uint, model["path"], ".expert_count") > 1
            if self.mapped_moe:
                # On a laptop, the second Vulkan device borrows the RAM needed by the CPU experts.
                self.mini, self.using_both = None, False
                devices = ["--device", "CUDA0"]
            else:
                devices = await self._device_flags(exe, model, runtime)
            if servers:
                self.mini = None  # a mini AI only slows a model that's already this far apart
                devices = []  # all of them, including the ones far away
            await self._graphics_memory_settled()
            log_path = self.root / "model_server.log"
            places = 1 if self.low_memory or servers else self.places_wanted()
            context = self.default_context
            effective = dict(options)
            if single_cuda and "kv_cache" not in effective:
                effective["kv_cache"] = "q8"
            if gpu and (self.mapped_moe or not self.using_both and
                        (options.get("gpu_layers") is None or options.get("memory") in ("ram", "locked"))):
                gpu = await asyncio.to_thread(nvidia_info) or gpu
            if effective.get("kv_cache") and (exe.parent.name != "cuda" or self.using_both or servers or pictures):
                effective.pop("kv_cache")
            if self.mapped_moe:
                effective["memory"] = "ssd"
            elif gpu and not self.using_both and options.get("memory") in ("ram", "locked"):
                available = await asyncio.to_thread(psutil.virtual_memory)
                free_vram = gpu["free_mb"] * 1_048_576 if options.get("gpu_layers") != 0 else 0
                effective = memory_options(effective, model["size"], available.available, free_vram)
            if not self.mapped_moe and gpu and options.get('gpu_layers') is None and not self.using_both:
                # Every model that fits goes all onto the card, not only ones with a tuning result. Measured on the 6 GB card:
                # --fit left part of Bonsai 27B on the processor at 9 tokens a second; all on the card it ran at 22.7.
                # -c is shared by every chat at once, so a second chat doesn't need more room. If it doesn't fit after all,
                # the attempt below falls back to --fit.
                full = fit_options({**effective, 'prefer_full_gpu': True}, model, context, gpu['free_mb'])
                if full.get('gpu_layers') == 99:
                    effective = full
                    if self.mini:
                        self.mini = None  # the whole model on the card is faster than a mini model with part of it off
            base_cmd = [str(exe), "--host", "127.0.0.1", "--port", str(self.port), "-m", model["path"], "--no-webui", "--alias", "shared-canvas"]
            runner_env = None
            if self.isolated:
                self.isolated_key = secrets.token_urlsafe(32)
                required = {"systemroot", "windir", "path", "temp", "tmp", "userprofile", "localappdata"}
                runner_env = {name: value for name, value in os.environ.items() if name.casefold() in required}
                runner_env["LLAMA_API_KEY"] = self.isolated_key
            vision = model.get("vision_file") if pictures else None
            # Only tried with one reply at a time, without pictures and on one machine, so only used that way.
            self.built_in_guesser = (not self.mini and not vision and not servers and places == 1 and not self.mapped_moe
                                     and self.settings["mini"] not in ("off", "repeat")
                                     and await asyncio.to_thread(has_built_in_guesser, model["path"]))
            extra = ["-np", str(places), *(["-kvu"] if places > 1 else []), "--cache-reuse", "256",
                   "--cache-ram", str(LOW_MEMORY_CACHE_MB if self.low_memory else CACHE_RAM_MB),
                   *devices, *speed_flags(self.mini, self.speed_mode(), self.built_in_guesser),
                   *(["--rpc", ",".join(servers)] if servers else [])]
            if vision:
                extra += ["--mmproj", vision]
            self.model["vision_loaded"] = bool(vision)
            self.root.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(_end_strays, exe)
            if self.mapped_moe:
                attempts = [(exe, effective, [*extra, "--no-warmup", "--fit-target", str(target)])
                            for target in moe_fit_targets(gpu, places)]
                attempts.append((exe, effective, [*attempts[-1][2], "--cpu-moe"]))
            else:
                attempts = [(exe, effective, extra)]
                if effective.get("gpu_layers") != options.get("gpu_layers"):
                    attempts.append((exe, {**effective, "gpu_layers": options.get("gpu_layers")}, extra))
            if effective.get("kv_cache"):
                attempts.extend((candidate, {k: v for k, v in attempt.items() if k != "kv_cache"}, flags)
                                for candidate, attempt, flags in list(attempts))
            if fast_bonsai:
                attempts.append((stock, {**effective, "gpu_layers": options.get("gpu_layers"), "kv_cache": "standard"}, extra))
            if self.built_in_guesser:
                # If a runner can't start with the model's own guesser, it still starts the way it always did.
                first, settings_used, flags_used = attempts[0]
                attempts.append((first, settings_used, ["ngram-mod" if flag == "draft-mtp" else flag for flag in flags_used]))
            for index, (candidate, attempt, flags) in enumerate(attempts):
                if candidate != exe:
                    await asyncio.to_thread(_end_strays, candidate)
                with log_path.open("w", encoding="utf-8") as log:
                    try:
                        self.process = subprocess.Popen([str(candidate), *base_cmd[1:], *load_flags(attempt, context), *flags],
                                                        executable=str(candidate), stdout=log, stderr=subprocess.STDOUT,
                                                        creationflags=_NO_WINDOW, env=runner_env)
                    except OSError:
                        if index == len(attempts) - 1:
                            raise
                        continue
                try:
                    self._job.add(self.process.pid)
                    await self._wait_ready(log_path)
                    self.loaded_runtime = candidate.parent.parent.name
                    self.load_profile = {
                        "memory": "ssd" if os.name == "nt" and attempt.get("memory") == "fast_ssd" else attempt.get("memory", "auto"),
                        "kv_cache": attempt.get("kv_cache", "standard"),
                        "full_window_cache": bool(attempt.get("full_window_cache")),
                        "context": self.context_limit or attempt.get("context") or context,
                        "fit_target_mib": int(flags[flags.index("--fit-target") + 1]) if "--fit-target" in flags else None,
                    }
                    break
                except RuntimeError as error:
                    reason = str(error)
                    cache_error = attempt.get("kv_cache") and CACHE_LOAD_ERROR.search(reason)
                    if index == len(attempts) - 1 or (self.mapped_moe and not (MEMORY_LOAD_ERROR.search(reason) or cache_error)):
                        raise
                    await self._stop_process()  # the GPU may have filled since the availability check
                    if attempt.get("kv_cache") == "q8" and attempts[index + 1][1].get("kv_cache") != "q8":
                        self.detail = "Retrying with the standard attention cache…"
                        await self._told()
                    elif self.mapped_moe:
                        self.detail = "Retrying the model with adjusted memory placement…"
                        await self._told()
            self.built_in_guesser = self.built_in_guesser and "draft-mtp" in flags
            self.mode = "mini" if self.mini else "built-in" if self.built_in_guesser else self.speed_mode()
            self.places = places
            self.state, self.detail = "ready", ""
            self.save_settings(default=model["id"])
            self.speed = {}
            self._watcher = self._watcher if self._watcher and not self._watcher.done() else asyncio.create_task(self._watch_idle())
        except BaseException as e:
            self.state, self.detail = "error", str(e) if not isinstance(e, asyncio.CancelledError) else "Stopped"
            await self._stop_process()
            await self._told()
            raise
        await self._told()

    @staticmethod
    async def _graphics_memory_settled() -> None:
        """A stopped model's graphics memory takes a moment to come back. Loading sooner makes the new model
        think the card is nearly full and leave most of itself in slow memory: measured at 3 tokens a second
        instead of 10."""
        last = None
        for _ in range(16):
            gpu = await asyncio.to_thread(nvidia_info)
            if not gpu or (last is not None and gpu["free_mb"] - last < 50):
                return
            last = gpu["free_mb"]
            await asyncio.sleep(0.5)

    async def _device_flags(self, exe: Path, model: dict, runtime: Runtime) -> list[str]:
        """Which graphics cards to use. Measured on an RTX 3050 + Radeon 740M: sharing a model with the Radeon
        took a too-big model from 3.3 to 3.7 tokens a second, but a model that fits fell from 34.6 to 8.7, and a mini
        AI does more for a big model than the Radeon does (5.5). So Automatic only adds it for a big model with no
        mini AI, and "both" is there for anyone who wants it anyway."""
        choice = self.settings.get("gpus", "auto")
        wanted = choice == "both" or (choice == "auto" and not self.mini and model["size"] > gpu_room())
        self.using_both = False
        if exe.parent.name != "cuda":
            return []
        if wanted and not self.isolated:
            with contextlib.suppress(Exception):
                await runtime.add_second_gpu()
        if not (exe.parent / "ggml-vulkan.dll").exists():
            return []
        found = await asyncio.to_thread(list_gpu_devices, exe)
        main = next((d for d in found if d.startswith("CUDA")), None)
        other = next((d for d, name in found.items() if d.startswith("Vulkan") and "nvidia" not in name.lower()), None)
        if not main:
            return []
        self.using_both = bool(wanted and other)
        # Always named: with the extra file there, the same 3050 shows up twice and could be used twice.
        return ["--device", f"{main},{other}" if self.using_both else main]

    async def _wait_ready(self, log_path: Path) -> None:
        self.context_limit = None
        headers = {"Authorization": f"Bearer {self.isolated_key}"} if self.isolated_key else {}
        async with httpx.AsyncClient(timeout=3, headers=headers, trust_env=not self.isolated) as client:
            for _ in range(LOAD_TIMEOUT * 4):
                if self.process.poll() is not None:
                    raise RuntimeError(self._load_failure(log_path))
                with contextlib.suppress(httpx.HTTPError):
                    if (await client.get(f"http://127.0.0.1:{self.port}/health")).status_code == 200:
                        with contextlib.suppress(httpx.HTTPError, ValueError, AttributeError):
                            props = (await client.get(f"http://127.0.0.1:{self.port}/props")).json()
                            self.context_limit = props.get("default_generation_settings", {}).get("n_ctx")
                        return
                await asyncio.sleep(0.25)
        raise RuntimeError(f"the model didn't finish loading in {LOAD_TIMEOUT // 60} minutes")

    @staticmethod
    def _load_failure(log_path: Path) -> str:
        with contextlib.suppress(OSError):
            tail = log_path.read_text("utf-8", "replace").splitlines()[-40:]
            errors = [line for line in tail if re.search(r"error|failed|unable|out of memory", line, re.I)]
            if errors:
                cause = next((line for line in errors if MEMORY_LOAD_ERROR.search(line)), errors[-1])
                return "the model couldn't start: " + cause.strip()[:240]
        return "the model couldn't start"

    async def _stop_process(self) -> None:
        process, self.process = self.process, None
        if process and process.poll() is None:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, 8)
            except subprocess.TimeoutExpired:
                process.kill()

    async def _stop_locked(self) -> None:
        await self._stop_process()
        self.state, self.detail, self.model, self.mini = "idle", "", None, None
        self.built_in_guesser = False
        self.context_limit = self.loaded_runtime = None
        self.load_profile = None
        self.mapped_moe = False

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_locked()
        await self._told()

    @contextlib.asynccontextmanager
    async def inference(self):
        async with self._use:
            await self._use.wait_for(lambda: not self._swapping)
            self._inference_calls += 1
        try:
            yield
        finally:
            async with self._use:
                self._inference_calls -= 1
                self.last_used = time.monotonic()
                self._use.notify_all()

    @contextlib.asynccontextmanager
    async def _exclusive_runtime(self):
        async with self._media_swap:
            try:
                async with self._use:
                    self._swapping = True
                    await self._use.wait_for(lambda: not self._inference_calls)
                yield
            finally:
                async with self._use:
                    self._swapping = False
                    self._use.notify_all()

    @contextlib.asynccontextmanager
    async def swapped_for_media(self, restoring):
        """Drain in-flight local calls, then give a media worker the machine until it exits."""
        async with self._exclusive_runtime():
            before = None
            result = {}
            try:
                if self.alive() and self.model:
                    before = self.model["id"], bool(self.model.get("vision_loaded"))
                    await self.stop()
                yield result
            finally:
                if before:
                    await restoring("Reloading the text model")
                    try:
                        await self.ensure(*before)
                    except (RuntimeError, OSError):
                        result["notice"] = "The text model couldn't reload. Select a model again before the next chat."

    async def restore_text_model(self, previous: tuple[str, bool], temporary: str, restoring) -> str:
        async with self._exclusive_runtime():
            if not self.alive() or not self.model or self.model["id"] != temporary:
                return ""  # another model was selected after the job finished
            await restoring("Reloading the text model")
            try:
                await self.ensure(*previous)
            except (RuntimeError, OSError):
                return "The text model couldn't reload. Select a model again before the next chat."
        return ""

    async def reload(self) -> None:
        """A setting that only applies at load time changed."""
        current = self.model and self.model["id"]
        if current:
            pictures = bool(self.model.get("vision_loaded"))
            await self.stop()
            await self.ensure(current, pictures)

    def shutdown(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()

    async def _watch_idle(self) -> None:
        """A loaded model holds graphics memory and RAM. Give them back when nobody's using it."""
        while True:
            await asyncio.sleep(60)
            minutes = LOW_MEMORY_IDLE_MINUTES if self.low_memory else self.settings.get("idle_minutes") or 0
            if minutes == OLD_IDLE_DEFAULT:
                minutes = IDLE_UNLOAD_MINUTES
            if minutes and self.alive() and not self._inference_calls and time.monotonic() - self.last_used > minutes * 60 and not self._lock.locked():
                await self.stop()

    def _log_speed(self, timings: dict) -> None:
        """Token history: how fast each reply went, and what it was doing."""
        speed = timings.get("predicted_per_second") or 0
        if not speed or not self.model:
            return
        row = {"at": time.time(), "model": self.model.get("name", ""), "speed": round(speed, 1), "tokens": timings.get("predicted_n") or 0,
               "reading": round(timings.get("prompt_per_second") or 0, 1), "read": timings.get("prompt_n") or 0, "task": " ".join(str(self.task).split())[:200], "sharing": self.places > 1}
        path = self.root / "token_history.jsonl"
        try:
            with path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
            if path.stat().st_size > TOKEN_HISTORY_BYTES:
                keep = path.read_text("utf-8").splitlines()[-TOKEN_HISTORY_KEEP:]
                path.write_text("\n".join(keep) + "\n", "utf-8")
        except OSError:
            pass

    def token_history(self, limit: int | None = 500) -> list[dict]:
        try:
            lines = (self.root / "token_history.jsonl").read_text("utf-8").splitlines()
            if limit is not None:
                lines = lines[-limit:]
        except OSError:
            return []
        rows = []
        for line in lines:
            with contextlib.suppress(ValueError):
                rows.append(json.loads(line))
        return rows

    def note_timings(self, timings: dict) -> None:
        """llama.cpp's own numbers for the reply it just wrote."""
        self.last_used = time.monotonic()
        self._log_speed(timings)
        drafted, accepted = timings.get("draft_n") or 0, timings.get("draft_n_accepted") or 0
        self.speed = {"tokens_per_second": round(timings.get("predicted_per_second") or 0, 1),
                      "prompt_per_second": round(timings.get("prompt_per_second") or 0, 1),
                      "prompt_tokens": timings.get("prompt_n"), "drafted": drafted, "accepted": accepted}


def _end_strays(exe: Path) -> None:
    """A copy of our own runner left over from a crash would hold the graphics memory. Other apps' are left alone."""
    try:
        import psutil
    except ImportError:
        return
    for process in psutil.process_iter(["name", "exe"]):
        with contextlib.suppress(psutil.Error, OSError):
            if process.info["name"] == exe.name and process.info["exe"] and Path(process.info["exe"]).resolve() == exe.resolve():
                process.kill()
                process.wait(5)


def _family(name: str) -> str:
    """'Qwen2.5-Coder-14B-Instruct-Q4_K_M' → 'qwen2.5'."""
    m = re.match(r"[a-z]+[-_]?\d*(?:\.\d+)?", name.lower())
    return m.group(0).replace("-", "").replace("_", "") if m else name.lower()


async def repo_tree(client, repo: str, headers=None, revision='main') -> list[dict]:
    prefix = f'/api/models/{repo}/tree/'
    url = f'{HF}{prefix}{revision}?recursive=1'
    found, visited = [], set()
    for _ in range(100):
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.netloc != 'huggingface.co' or not parsed.path.startswith(prefix) or url in visited:
            raise ValueError('Hugging Face returned an invalid or repeated listing page')
        visited.add(url)
        response = await client.get(url, headers=headers or {})
        if response.status_code in (401,403,404):
            raise ValueError("Hugging Face can't find that model, or it needs account permission")
        response.raise_for_status()
        page = response.json()
        if not isinstance(page,list):
            raise ValueError('Hugging Face returned an invalid file list')
        found.extend(page)
        if len(found)>100000:
            raise ValueError('This repository has too many files to download here')
        next_url = response.links.get('next',{}).get('url')
        if not next_url:
            return found
        url = urljoin(str(response.url), next_url)
    raise ValueError('Hugging Face file listing exceeded the page limit')


class Downloads:
    """Models straight from Hugging Face: no other app, and no account for public models."""

    def __init__(self, library: Library, notify: Progress | None = None) -> None:
        self.library, self.notify = library, notify
        self.items: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    @staticmethod
    def _headers() -> dict:
        token = os.environ.get("HF_TOKEN")
        return {"Authorization": f"Bearer {token}"} if token else {}

    CHAT_KINDS = {"text-generation", "image-text-to-text", "text2text-generation", "conversational", "any-to-any", None}

    async def gguf_builds(self, client: httpx.AsyncClient, repo: str, limit: int = 3, kind: str | None = None) -> list[str]:
        """Ready-made GGUF conversions of a model that isn't published as GGUF (Hugging Face's base_model links), of
        the same kind (a base text model's quantizations can include unrelated embedding models built on it)."""
        params = [("filter", f"base_model:quantized:{repo}"), ("filter", "gguf"), ("sort", "downloads"), ("direction", "-1"),
                  ("limit", str(limit))] + ([("pipeline_tag", kind)] if kind else [])
        r = await client.get(f"{HF}/api/models", headers=self._headers(), params=params)
        return [m["id"] for m in r.json()] if r.is_success else []

    async def search(self, query: str) -> list[dict]:
        """Every kind of model on Hugging Face, not only GGUF repos. A chat or vision model that isn't published as
        GGUF is offered through its most-downloaded GGUF build, so the same Download button works for it; anything
        this laptop can't run (and any model at all) can also run on your Colab GPU: /colab model <name>."""
        params = {"sort": "downloads", "direction": -1, "limit": 30}
        if query:
            params["search"] = query[:100]
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            r = await client.get(f"{HF}/api/models", params=params, headers=self._headers())
            r.raise_for_status()
            rows = r.json()
            convert = [m for m in rows if "gguf" not in (m.get("tags") or []) and m.get("pipeline_tag") in self.CHAT_KINDS][:10]
            builds = dict(zip((m["id"] for m in convert),
                              await asyncio.gather(*(self.gguf_builds(client, m["id"], 1, m.get("pipeline_tag")) for m in convert),
                                                   return_exceptions=True)))
        out, seen = [], set()
        for m in rows:
            row = {"id": m["id"], "downloads": m.get("downloads", 0), "likes": m.get("likes", 0), "gated": bool(m.get("gated")),
                   "kind": m.get("pipeline_tag"), "library": m.get("library_name")}
            if "gguf" not in (m.get("tags") or []):
                found = builds.get(m["id"])
                if not isinstance(found, list) or not found:
                    continue  # nothing this laptop can load: /colab model runs it on the Colab GPU instead
                row = {**row, "id": found[0], "build_of": m["id"]}
            if row["id"] not in seen:
                seen.add(row["id"])
                out.append(row)
        return out[:20]

    async def files(self, repo: str) -> list[dict]:
        if not REPO.fullmatch(repo):
            raise ValueError("That doesn't look like a Hugging Face model name")
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            tree = await repo_tree(client, repo, self._headers())
            gguf = [f for f in tree if f.get("type") == "file" and f["path"].lower().endswith(".gguf")]
            if not gguf:
                builds = await self.gguf_builds(client, repo)
                raise ValueError(f"{repo} isn't published as GGUF, the format this laptop's runner loads. "
                                 + (f"Ready-made GGUF builds: {', '.join(builds)}. " if builds else "")
                                 + f"Or run it on your Colab GPU: /colab model {repo}")
        gpu = await asyncio.to_thread(nvidia_info)
        room = (gpu["total_mb"] - GPU_SPARE_MB) * 1_048_576 if gpu else 0
        out, parts = [], {}
        for f in gguf:
            if is_drafter_file(f["path"]):
                continue  # a speed-up add-on (e.g. MTP/mtp-...-BF16.gguf), not a model: it can't be chatted with
            lfs = f.get("lfs") or {}
            size = lfs.get("size") or f.get("size") or 0
            if m := re.search(r"^(.*)-(\d{5})-of-\d{5}\.gguf$", f["path"], re.I):
                parts.setdefault(m.group(1), []).append(f)
                if m.group(2) != "00001":
                    continue
                size = None  # added up below
            out.append({"file": f["path"], "size": size, "sha256": lfs.get("oid"), "vision": is_projector(f["path"])})
        for row in out:
            if row["size"] is None:
                stem = re.sub(r"-\d{5}-of-\d{5}\.gguf$", "", row["file"], flags=re.I)
                row["size"] = sum((f.get("lfs") or {}).get("size") or f.get("size") or 0 for f in parts.get(stem, []))
            row["fit"] = "gpu" if room and row["size"] <= room else "slow"
            row["mini"] = is_mini(row["size"])
        return sorted(out, key=lambda r: r["size"])

    def describe(self) -> list[dict]:
        return list(self.items.values())

    async def _changed(self) -> None:
        if self.notify:
            await self.notify({"stage": "downloads", "items": self.describe()})

    async def start(self, repo: str, file: str, into: Path | None = None) -> dict:
        """into: another folder than the chat models' (embedding models go in their own, so they're never offered for chat)."""
        listing = await self.files(repo)  # names only ever come from Hugging Face's own listing
        chosen = next((f for f in listing if f["file"] == file and not f["vision"]), None)
        if not chosen:
            raise ValueError("That file isn't in this model")
        download_id = hashlib.sha1(f"{repo}/{file}".encode()).hexdigest()[:10]
        if download_id in self._tasks and not self._tasks[download_id].done():
            return self.items[download_id]
        wanted = await self._wanted_files(repo, chosen, listing)
        total = sum(f["size"] or 0 for f in wanted)
        free = shutil.disk_usage(self.library.dir.parent if self.library.dir.parent.exists() else Path.home()).free
        if total * 1.05 > free:
            raise ValueError(f"Not enough disk space: this needs {total / 1e9:.1f} GB and {free / 1e9:.1f} GB is free")
        self.items[download_id] = {"id": download_id, "repo": repo, "file": file, "done": 0, "total": total, "state": "downloading", "error": None}
        self._tasks[download_id] = asyncio.create_task(self._run(download_id, repo, wanted, into))
        await self._changed()
        return self.items[download_id]

    async def _wanted_files(self, repo: str, chosen: dict, listing: list[dict]) -> list[dict]:
        wanted = [chosen]
        if m := re.search(r"^(.*)-00001-of-\d{5}\.gguf$", chosen["file"], re.I):
            async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
                tree = await repo_tree(client, repo, self._headers())
            wanted = [{"file": f["path"], "size": (f.get("lfs") or {}).get("size") or f.get("size"), "sha256": (f.get("lfs") or {}).get("oid")}
                      for f in tree if f.get("type") == "file" and re.fullmatch(re.escape(m.group(1)) + r"-\d{5}-of-\d{5}\.gguf", f["path"], re.I)]
        # The file that lets this model read pictures, when there is one. Smallest-but-sensible: 16-bit.
        pictures = [f for f in listing if f["vision"] and os.path.dirname(f["file"]) == os.path.dirname(chosen["file"])]
        if pictures and not chosen["mini"]:
            wanted.append(next((f for f in pictures if re.search(r"f16", f["file"], re.I)), pictures[0]))
        return wanted

    async def _run(self, download_id: str, repo: str, wanted: list[dict], into: Path | None = None) -> None:
        item = self.items[download_id]
        base = 0
        home = into or self.library.dir
        try:
            for f in wanted:
                dest = (home / repo / os.path.basename(f["file"])).resolve()
                if not dest.is_relative_to(home.resolve()):
                    raise ValueError("unsafe file name")

                async def progress(done: int, total: int, start: int = base) -> None:
                    item["done"] = start + done
                    await self._changed()
                valid = dest.is_file() and (not f.get('size') or dest.stat().st_size == f['size'])
                if valid and f.get('sha256'):
                    valid = await asyncio.to_thread(_sha256, dest) == f['sha256']
                if not valid:
                    if dest.is_file():
                        # Keep incomplete older downloads resumable, and never select them as installed.
                        partial = dest.with_name(dest.name + '.part')
                        if partial.exists():
                            dest.unlink()
                        elif f.get('size') and dest.stat().st_size < f['size']:
                            dest.replace(partial)
                        else:
                            dest.unlink()  # a completed file with the wrong hash cannot be resumed
                    await fetch_file(f"{HF}/{repo}/resolve/main/{quote(f['file'])}", dest, f.get("sha256"), f.get("size"), progress, self._headers())
                base += f.get("size") or 0
            self.library.forget()
            item.update(state="done", done=item["total"])
        except asyncio.CancelledError:
            item.update(state="cancelled")
        except Exception as e:
            item.update(state="error", error=str(e)[:300])
        await self._changed()

    def cancel(self, download_id: str) -> None:
        task = self._tasks.get(download_id)
        if task and not task.done():
            task.cancel()
        else:
            self.items.pop(download_id, None)


def build_router(ctx) -> "APIRouter":
    """Host only: this server only listens on this PC, and phones reach it only through the checked control server."""
    from fastapi import APIRouter, HTTPException, Query

    router = APIRouter(prefix="/api/local")
    runner: Runner = ctx.runner
    downloads: Downloads = ctx.downloads
    runtime: Runtime = ctx.runtime

    def public_model(m: dict) -> dict:
        family, version = split_version(m["name"])
        return {k: v for k, v in m.items() if k != "path"} | {"vision": bool(m.get("vision_file")), "deletable": m["source"] in Library.DELETABLE, "family": family, "version": version,
                                                              "options": (runner.settings.get("model_options") or {}).get(m["id"]) or {}}

    @router.get("/status")
    async def status():
        gpu = await asyncio.to_thread(nvidia_info)
        return {"runner": runner.describe(), "runtime": {"build": runtime.build(), **runtime.state}, "gpu": gpu,
                "models": [public_model(m) for m in await asyncio.to_thread(runner.library.scan)], "downloads": downloads.describe()}

    @router.get("/history")
    async def history(retained: bool = False):
        if retained:
            return await asyncio.to_thread(runner.token_history, None)
        return await asyncio.to_thread(runner.token_history)

    @router.get("/layers")
    async def layers(id: str = Query(...)):
        found = runner.library.find(id)
        return await asyncio.to_thread(model_attention, found["path"]) if found and found.get("path") else {"layers": 0}

    @router.post("/model_options")
    async def model_options(body: dict):
        """How one model loads: how many layers on the graphics card, its working memory, and how it uses memory and the SSD."""
        model_id = str(body.get("id", ""))
        model = runner.library.find(model_id)
        if not model:
            raise HTTPException(404, "No such model")
        options: dict = {k: v for k, v in (runner.settings.get('model_options', {}).get(model_id) or {}).items() if k == 'prefer_full_gpu'}
        if body.get("gpu_layers") not in (None, ""):
            options["gpu_layers"] = max(0, min(999, int(body["gpu_layers"])))
        if body.get("context"):
            options["context"] = max(512, min(1048576, int(body["context"])))
        if body.get("memory") in ("ssd", "ram", "locked", "fast_ssd"):
            options["memory"] = body["memory"]
        if body.get("kv_cache") == "q8":
            options["kv_cache"] = "q8"
        if body.get("full_window_cache") is True and (await asyncio.to_thread(model_attention, model["path"]))["window"]:
            options["full_window_cache"] = True
        all_options = dict(runner.settings.get("model_options") or {})
        all_options[model_id] = options
        runner.save_settings(model_options=all_options)
        if runner.model and runner.model["id"] == model_id and runner.alive():
            asyncio.create_task(runner.reload())
        return {"options": options}

    @router.get("/search")
    async def search(q: str = ""):
        try:
            return await downloads.search(q)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Couldn't reach Hugging Face: {type(e).__name__}")

    @router.get("/files")
    async def files(repo: str):
        try:
            return await downloads.files(repo)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Couldn't reach Hugging Face: {type(e).__name__}")

    @router.post("/downloads")
    async def start_download(body: dict):
        try:
            return await downloads.start(str(body.get("repo", "")), str(body.get("file", "")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Couldn't reach Hugging Face: {type(e).__name__}")

    @router.delete("/downloads/{download_id}")
    async def cancel_download(download_id: str):
        downloads.cancel(download_id)
        await downloads._changed()
        return {"ok": True}

    @router.delete("/models")
    async def delete_model(id: str = Query(...)):
        if runner.model and runner.model["id"] == id:
            await runner.stop()
        try:
            runner.library.delete(id)
        except PermissionError as e:
            raise HTTPException(403, str(e))
        return {"ok": True}

    @router.post("/mini")
    async def set_mini(body: dict):
        """auto | off | repeat | the id of a downloaded mini model. Takes effect by reloading the model."""
        choice = str(body.get("mini", ""))
        if choice not in ("auto", "off", "repeat") and not any(m["id"] == choice and m["mini"] for m in runner.library.scan()):
            raise HTTPException(400, "unknown mini AI choice")
        runner.save_settings(mini=choice)
        asyncio.create_task(runner.reload())
        return runner.describe()

    @router.post("/gpus")
    async def set_gpus(body: dict):
        """auto | both | main. Takes effect by reloading the model."""
        choice = str(body.get("gpus", ""))
        if choice not in ("auto", "both", "main"):
            raise HTTPException(400, "unknown choice")
        runner.save_settings(gpus=choice)
        asyncio.create_task(runner.reload())
        return runner.describe()

    @router.post("/bigger")
    async def set_bigger(body: dict):
        """Spread the model over the host's devices, to run one too big for this computer. Slower, and only when asked for."""
        runner.save_settings(bigger=bool(body.get("on")))
        await runner.stop()  # it's next loaded the new way
        if ctx.lend:
            await ctx.lend(bool(body.get("on")))
        return runner.describe()

    @router.post("/unload")
    async def unload():
        await runner.stop()
        return runner.describe()

    @router.post("/runtime")
    async def get_runtime():
        """Download the model runner now, when you choose to, so the first reply doesn't sit waiting on it."""
        if runtime.exe:
            return {"installed": True, "build": runtime.build()}
        if runner.isolated:
            raise HTTPException(409, "Local isolation needs a model runner that is already installed.")
        if runtime.state.get("installing"):
            return {"installing": True}

        async def report(update: dict) -> None:
            if runner.notify:
                await runner.notify(update)
        task = asyncio.create_task(runtime.install(report))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # a failure is kept in runtime.state for the page
        return {"installing": True}

    return router
