"""Notebook Studio's local audio, video and image jobs."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile

import psutil

from .media import MediaError, MODEL_MB, NO_WINDOW
from .training import Trainer

VOICE_VERSION = "0.4.9"
VOICE_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
VOICE_FILES = {
    "kokoro-v1.0.int8.onnx": "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
VIDEO_REPO = "ali-vilab/text-to-video-ms-1.7b"
VIDEO_ID = VIDEO_REPO.replace("/", "__")
HERE = Path(__file__).parent


def podcast_lines(text: str) -> list[dict]:
    lines = []
    for line in text.splitlines():
        hit = re.match(r"\s*[*-]*\s*(female|male)\s*[*]*\s*:\s*[*]*\s*(.+)", line, re.I)
        if hit:
            lines.append({"gender": hit[1].capitalize(), "text": hit[2][:350].strip()})
    lines = lines[:24]
    if {line["gender"] for line in lines} == {"Female", "Male"}:
        return lines
    sentences = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text) if p.strip()]
    if len(sentences) == 1:
        words = sentences[0].split()
        mid = max(1, len(words) // 2)
        sentences = [" ".join(words[:mid]), " ".join(words[mid:])]
    if len(sentences) < 2 or not all(sentences[:2]):
        raise MediaError("The model didn't write enough for two speakers. Try a different text model.")
    return [{"gender": "Female" if i % 2 == 0 else "Male", "text": part[:350]} for i, part in enumerate(sentences[:24])]


def _points(text: str) -> list[str]:
    parts = [p.strip(" -*•.") for p in re.split(r"\s*[;•]\s*|\s+-\s+", text) if p.strip(" -*•.")]
    return [p[:90] for p in parts][:4]


def _short_points(narration: str) -> list[str]:
    """When the model gave no key points: the first few words of each sentence it says."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", narration) if s.strip()]
    return [(" ".join(s.split()[:9]) + ("…" if len(s.split()) > 9 else "")).rstrip(".") for s in sentences[:3]]


def video_scenes(text: str) -> list[dict]:
    """Each scene: what's on screen (a title, a few key points, a picture) and what the narrator says over it."""
    scenes = []
    for line in text.splitlines():
        fields = [value.strip(" -*#") for value in line.split("|", 3)]
        if len(fields) == 4 and fields[0] and fields[1]:
            narration = fields[1][:900]
            scenes.append({"title": fields[0][:110], "narration": narration, "caption": narration[:470],
                           "points": _points(fields[2]) or _short_points(narration), "visual": (fields[3] or fields[0])[:500]})
        elif len(fields) == 3 and all(fields):  # the older three-part form
            scenes.append({"title": fields[0][:110], "narration": fields[1][:900], "caption": fields[1][:470],
                           "points": _short_points(fields[1]), "visual": fields[2][:500]})
    if scenes:
        return scenes[:14]
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()] or [p.strip() for p in text.splitlines() if p.strip()]
    if not paragraphs:
        raise MediaError("The text model didn't write any usable scenes.")
    return [{"title": f"Part {i + 1}", "narration": p[:900], "caption": p[:470], "points": _short_points(p), "visual": p[:300]}
            for i, p in enumerate(paragraphs[:10])]


def video_brief(seconds: int) -> str:
    scenes = max(3, min(12, round(seconds / 30)))
    words = max(25, min(140, round(seconds * 2.4 / scenes)))
    return (f"\nThis becomes a narrated video overview of about {seconds} seconds, like NotebookLM's: a narrator explains it while "
            f"slides show a picture and a few key points. Write {scenes} scenes, one per line, each exactly in this form:\n"
            "Title | What the narrator says | Key point; Key point; Key point | Picture description\n"
            f"The narrator part is about {words} words of natural, spoken English that teaches the material from the sources, with "
            "real facts, names and numbers from them, and flows on from the scene before. The first scene opens the topic and the last "
            "wraps up. Key points are 2 to 4 very short phrases (under 8 words) shown on screen. The picture description is a concrete "
            "scene for an illustration, with no words or letters in it. No Markdown, no numbering, nothing else.")


def _worker_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSWORD", k, re.I)}
    env.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", PYTHONIOENCODING="utf-8", OMP_NUM_THREADS="2")
    return env


async def _child(command, *, timeout: int, progress=None) -> None:
    with tempfile.TemporaryFile() as errors:
        proc = await asyncio.create_subprocess_exec(*map(str, command), stdin=subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                   stderr=errors, creationflags=NO_WINDOW, env=_worker_env())
        try:
            async with asyncio.timeout(timeout):
                async for raw in proc.stdout:
                    if not progress or not raw.startswith(b'{"done":'):
                        continue
                    report = json.loads(raw)
                    await progress(int(report["done"]), max(1, int(report["total"])))
                code = await proc.wait()
            if code:
                errors.seek(max(0, errors.seek(0, 2) - 1800))
                tail = errors.read().decode("utf-8", errors="replace").strip().splitlines()
                raise MediaError((tail[-1] if tail else f"Worker exited with code {code}")[:350])
        finally:
            if proc.returncode is None:
                try:
                    for child in psutil.Process(proc.pid).children(recursive=True):
                        try:
                            child.kill()
                        except psutil.Error:
                            pass
                except psutil.Error:
                    pass
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()


def _windows_pair() -> list[dict]:
    if sys.platform != "win32":
        return []
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        done = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-File", str(HERE / "notebook_voice.ps1"), "list"],
                              capture_output=True, text=True, timeout=12, creationflags=NO_WINDOW, check=True)
        raw = json.loads(done.stdout)
        return raw if isinstance(raw, list) else [raw]
    except (subprocess.SubprocessError, ValueError, OSError):
        return []


class NotebookMedia:
    def __init__(self, media, runner) -> None:
        self.media, self.runner = media, runner
        self.voice_root = media.root / "notebook-voice"
        self._voices = None
        self._downloads: dict[str, tuple[asyncio.Task, dict]] = {}

    def _voice_python(self) -> Path:
        return self.voice_root / f"runtime-{VOICE_VERSION}" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

    def _voice_ready(self) -> bool:
        return (self.voice_root / f"ready-{VOICE_VERSION}").is_file() and self._voice_python().is_file() and all(
            (self.voice_root / name).is_file() for name in VOICE_FILES)

    async def notebook_models(self, kind: str) -> dict:
        installed, suggested = [], []
        if kind == "voice":
            if self._voices is None:
                self._voices = await asyncio.to_thread(_windows_pair)
            if {voice["gender"] for voice in self._voices} >= {"Female", "Male"}:
                installed.append({"id": "windows-voices", "name": "Windows offline voices (female and male)"})
            kokoro = {"id": "kokoro", "name": "Kokoro 82M INT8", "detail": "CPU speech model with a female and male voice. About 121 MB of model files plus an isolated Python 3.10–3.12 runtime."}
            (installed if self._voice_ready() else suggested).append(kokoro)
        else:
            rows = await asyncio.to_thread(self.media.shop.installed)
            for row in rows:
                if row["kind"] != kind:
                    continue
                model = self.media.shop.folder(kind, row["id"])
                if kind == "video":
                    try:
                        if json.loads((model / "model_index.json").read_text("utf-8")).get("_class_name") != "TextToVideoSDPipeline":
                            continue
                    except (OSError, ValueError):
                        continue
                installed.append({"id": row["id"], "name": row["name"], "size": row["size"]})
            if kind == "video":
                installed.insert(0, {"id": "storyboard", "name": "Local storyboard renderer (text model + FFmpeg)"})
                if not any(row["id"] == VIDEO_ID for row in installed):
                    suggested.append({"id": VIDEO_ID, "name": "ModelScope 1.7B video (noncommercial)",
                                      "detail": "Experimental short generated clips with CPU offload. A five-minute run uses up to 150 clips and can take hours."})
            if kind == "image":
                turbo = {"id": "sd-turbo", "name": "SD-Turbo Vulkan", "detail": f"Local picture model. About {MODEL_MB} MB of weights."}
                (installed if self.media.status()["ready"] else suggested).append(turbo)
        for row in suggested:
            if row["id"] in self._downloads:
                _, job = self._downloads[row["id"]]
                if job.get("state") != "done":
                    row["detail"] += f" {job.get('error') or 'Download in progress.'}"
        light = {"windows-voices", "kokoro", "storyboard", "sd-turbo"}  # run well on this laptop's 6 GB card or its processor
        sizes = {"kokoro": 121_000_000, "sd-turbo": MODEL_MB * 1048576, VIDEO_ID: 5_700_000_000}
        for row in (*installed, *suggested):
            row.setdefault("size", sizes.get(row["id"], 0))
            row["recommended"] = row["id"] in light
            row["slow"] = row["id"] == VIDEO_ID
            row["custom"] = "" if row["id"] in light or row["id"] == VIDEO_ID else "custom"
        preferred = "kokoro" if kind == "voice" and self._voice_ready() else (installed[0]["id"] if installed else "")
        return {"installed": installed, "suggestions": suggested, "preferred": preferred}

    async def notebook_download(self, kind: str, option: str) -> dict:
        catalog = await self.notebook_models(kind)
        if option not in {row["id"] for row in catalog["suggestions"]}:
            raise ValueError("Choose a listed download that isn't already installed.")
        if option == VIDEO_ID:
            return self.media.shop.start(VIDEO_REPO, self.media.shop.folder("video", VIDEO_ID), VIDEO_REPO)
        previous = self._downloads.get(option)
        if previous and not previous[0].done():
            return previous[1]
        job = {"label": "Kokoro" if option == "kokoro" else "SD-Turbo", "state": "downloading"}

        async def install():
            try:
                if option == "kokoro":
                    await self._install_voice()
                else:
                    async with self.media._lock:
                        await self.media.install()
                job["state"] = "done"
            except Exception as error:
                job.update(state="error", error=str(error)[:300])

        self._downloads[option] = (asyncio.create_task(install()), job)
        return job

    async def _install_voice(self):
        python = self._voice_python()
        if not python.exists():
            maker = await asyncio.to_thread(Trainer.worker_python)
            if not maker:
                raise MediaError("Kokoro needs Python 3.10, 3.11 or 3.12. Windows offline voices are also available on this laptop.")
            await _child([*maker, "-I", "-m", "venv", self.voice_root / f"runtime-{VOICE_VERSION}"], timeout=180)
        self.voice_root.mkdir(parents=True, exist_ok=True)
        for name, digest in VOICE_FILES.items():
            target = self.voice_root / name
            if not target.is_file():
                await self.media._download(VOICE_BASE + name, target, digest, name)
        await _child([python, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "install", "--no-input", "--only-binary=:all:",
                      "--index-url", "https://pypi.org/simple", f"kokoro-onnx=={VOICE_VERSION}"], timeout=900)
        await _child([python, "-I", "-c", "from kokoro_onnx import Kokoro"], timeout=60)
        (self.voice_root / f"ready-{VOICE_VERSION}").touch()

    async def say(self, text: str, gender: str = "Female", only: str | None = None, step=None) -> bytes:
        """Speech from Kokoro, or Windows' own voices without it: for "say this out loud" when no other voice model is picked."""
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if s.strip()]
        lines, current = [], ""
        for sentence in sentences:
            if current and len(current) + len(sentence) > 160:  # about a sentence a part: quicker to start, and the percent moves
                lines.append(current)
                current = ""
            current = f"{current} {sentence}".strip()[:345]
        lines = [{"gender": gender, "text": line} for line in [*lines, current] if line][:40]
        if not lines:
            raise MediaError("Say what to say.")
        with tempfile.TemporaryDirectory(prefix="cw-say-") as tmp:
            out = Path(tmp) / "said.wav"
            await self._speak_lines(Path(tmp), lines, out, only, step)
            return out.read_bytes()

    async def _speak_lines(self, folder: Path, lines: list[dict], out: Path, only: str | None = None, step=None) -> str:
        """voice-000.wav … in folder, and all of them joined in out. Kokoro runs in its own Python, which has it."""
        problems = []
        for model in [only] if only else (["kokoro"] if self._voice_ready() else []) + ["windows-voices"]:
            job = {"kind": "voice", "model": str(self.voice_root) if model == "kokoro" else model, "lines": lines}
            manifest = folder / "voice.json"
            manifest.write_text(json.dumps(job, ensure_ascii=False), "utf-8")
            python = self._voice_python() if model == "kokoro" else sys.executable
            async def parts(done, total, model=model):
                if step:
                    step(0.04 + 0.96 * done / total, f"{'Kokoro' if model == 'kokoro' else 'Windows voice'}: " + (f"part {done} of {total}" if done else "voice loaded"))
            try:
                await _child([python, "-I", HERE / "notebook_media_worker.py", manifest, out], timeout=1800, progress=parts)
                return model
            except MediaError as e:
                problems.append(f"{model}: {e}")
        raise MediaError("No voice could speak it. " + " / ".join(problems)[:300])

    async def _narrate(self, folder: Path, job: dict, notify, step=None) -> None:
        """The narrator's voice for every scene, made before the video, so a voice problem is said, not silently dropped."""
        await notify(f"Recording the narration ({len(job['lines'])} parts)")
        try:
            job["voice_model"] = await self._speak_lines(folder, job["lines"], folder / "narration.wav", step=step)
            job["narrated"] = True
        except MediaError as e:
            job["narrated"] = False
            await notify(f"Making it without a voice: {e}")

    async def _pictures(self, folder: Path, job: dict, notify, step=None) -> None:
        """A picture for each scene from the picture model, if it's here. The chat model is already off the graphics card."""
        if not self.media.status()["ready"]:
            return
        count = len(job["scenes"])
        for index, scene in enumerate(job["scenes"]):
            await notify(f"Painting picture {index + 1} of {count}")
            path = folder / f"pic-{index:03}.png"
            prompt = f"{scene['visual']}, detailed illustration, cinematic soft lighting, rich colors, no text, no letters"
            try:
                one = (lambda f, text=None, i=index: step((i + f) / count, f"Painting picture {i + 1} of {count}")) if step else None
                await asyncio.to_thread(self.media._paint, prompt[:700], path, 512, 512, random.randrange(1 << 30), None, one)
                scene["picture"] = path.name
            except Exception as e:  # one picture failing leaves that slide with its drawn panel instead
                await notify(f"Picture {index + 1} didn't work: {str(e)[:120]}")

    async def notebook_output(self, actor, kind, model, seconds, evidence, instruction, answer, notify) -> tuple[str, dict]:
        script = instruction
        if kind == "voice":
            script += "\nReturn 6 to 16 short lines in English, alternating exactly FEMALE: and MALE:. No stage directions or Markdown."
        elif kind == "video":
            script += video_brief(int(seconds or 120))
        else:
            script += "\nReturn only one short image prompt."
        job_progress = getattr(notify, "job", None)  # the percent shown in the tool, the window and the phone

        def at(percent, text=None):
            if job_progress:
                job_progress.set(percent, text)

        def span(start, end):
            return job_progress.span(start, end) if job_progress else None

        at(3, "Writing the script with the text model")
        text = await answer(script, evidence)
        at(20, "Script written")
        suffix = {"voice": ".wav", "video": ".mp4", "image": ".png"}[kind]
        job = {"kind": kind, "model": model, "seconds": seconds, "ffmpeg": self.media.trainer.ffmpeg}
        python = sys.executable
        if kind == "voice":
            job["lines"] = podcast_lines(text)
            text = "\n\n".join(f"{line['gender']}: {line['text']}" for line in job["lines"])
            if model == "kokoro":
                job["model"] = str(self.voice_root)
                python = self._voice_python()
        elif kind == "video":
            job["scenes"] = video_scenes(text)
            # One narrator, like NotebookLM's video overviews, reading the whole of each scene's part.
            job["lines"] = [{"gender": "Female", "text": scene["narration"]} for scene in job["scenes"]]
            text = "\n\n".join(f"{scene['title']}\n{scene['narration']}" for scene in job["scenes"])

        needs_diffusion = (kind == "video" and model != "storyboard") or (kind == "image" and model != "sd-turbo")
        async with self.media._lock:
            if self.media.trainer.job.get("state") == "running":
                raise MediaError("Wait for model training to finish before generating media.")
            if needs_diffusion:
                await self.media.trainer.ensure_ready()
                python = self.media.trainer.python
                job["model"] = str(self.media.shop.folder(kind, model))
            async with self.runner.swapped_for_media(notify) as swap:
                await notify("Generating locally")
                with tempfile.TemporaryDirectory(prefix="cw-notebook-media-") as tmp:
                    output = Path(tmp) / f"overview{suffix}"
                    manifest = Path(tmp) / "job.json"
                    if kind == "video":
                        await self._narrate(Path(tmp), job, notify, span(22, 45))
                        if model == "storyboard":
                            await self._pictures(Path(tmp), job, notify, span(45, 80))
                    manifest.write_text(json.dumps(job, ensure_ascii=False), "utf-8")
                    finishing = span(80 if kind == "video" else 22, 99)

                    async def parts(done, total):
                        if finishing:
                            finishing(done / total, f"{'Putting the video together' if kind == 'video' else 'Speaking'}: part {done} of {total}")
                    if kind == "image" and model == "sd-turbo":
                        await asyncio.to_thread(self.media._paint, text[:800], output, 512, 512, random.randrange(1 << 30), None, finishing)
                    else:
                        if kind == "image":
                            command = [python, "-I", HERE / "media_worker.py", "--kind", "image", "--model", job["model"],
                                       "--prompt", text[:800], "--result", output, "--width", "512", "--height", "512"]
                        else:
                            command = [python, "-I", HERE / "notebook_media_worker.py", manifest, output]
                        await _child(command, timeout=43200 if needs_diffusion and kind == "video" else 1800, progress=parts)
                    if not output.is_file() or not output.stat().st_size:
                        raise MediaError("The media worker didn't create an output file.")
                    asset = await asyncio.to_thread(self.media.assets.save_path, actor, f"notebook-{kind}{suffix}", output)
            asset.update(swap)
            return text, asset
