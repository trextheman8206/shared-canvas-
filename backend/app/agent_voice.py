"""Each agent's own voice, for calls and for reading replies aloud.

An agent can have a Kokoro voice (natural, on the processor, so the chat model stays loaded and replies stay quick),
a Windows voice, a downloaded voice model (which takes the graphics card from the chat model for each sentence, like the
Notebook does, so it's slow in a call), or the browser's own voice. "auto" is Kokoro when it's here, then Windows.
Kokoro stays loaded in its own process while you talk, and closes after ten quiet minutes.
"""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
from pathlib import Path

from .media import MediaError, NO_WINDOW
from .notebook_media import HERE, _worker_env

ENGINES = ("auto", "kokoro", "windows", "model", "browser")
IDLE_SECONDS = 600
DEFAULT_KOKORO = {"Female": "af_heart", "Male": "am_michael"}


def clean_voice(value) -> dict | None:
    if not isinstance(value, dict) or value.get("engine") not in ENGINES:
        return None
    return {"engine": value["engine"], "name": str(value.get("name") or "")[:120]}


def speakable(text: str) -> str:
    """What a reply sounds like said out loud: no code, links, Markdown marks or emoji."""
    text = re.sub(r"```.*?```", " (code shown on screen) ", text or "", flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"[*_#>|~]+", "", text)
    text = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", text)
    return " ".join(text.split())[:1200]


KOKORO_ACCENT = {"a": "American", "b": "British", "e": "Spanish", "f": "French", "h": "Hindi", "i": "Italian", "j": "Japanese",
                 "p": "Brazilian", "z": "Chinese"}


def kokoro_label(name: str) -> str:
    """af_heart -> Heart (American woman)."""
    if name.startswith("my:"):
        return name[3:] + " (yours)"
    if len(name) > 3 and name[2] == "_":
        who = {"f": "woman", "m": "man"}.get(name[1], "")
        return f"{name[3:].replace('_', ' ').title()} ({KOKORO_ACCENT.get(name[0], '')} {who})".replace("( ", "(").replace(" )", ")")
    return name


class AgentVoice:
    """Speaks for the agents. The voice studio's own voices (a mix of two Kokoro voices, at a speed) are kept in
    my_voices.json and named "my:<name>", so any agent can pick one like any other Kokoro voice."""

    def __init__(self, voices, media) -> None:
        self.voices, self.media = voices, media  # notebook_media.NotebookMedia, media.Media
        self.proc: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()
        self.last = 0.0
        self._kokoro_names: list[str] | None = None
        self.mine_path = Path(voices.voice_root).parent / "my_voices.json"

    # -- the voice studio's own voices ---------------------------------------------------------------------------
    def mine(self) -> dict:
        try:
            data = json.loads(self.mine_path.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_mine(self, name: str, first: str, second: str, share: int, speed: float) -> dict:
        name = re.sub(r"[^\w '-]", "", str(name)).strip()[:40]
        if not name:
            raise MediaError("Give your voice a name.")
        known = set(self._kokoro_names or [])
        if known and (first not in known or second not in known):
            raise MediaError("Pick two voices from the list.")
        mine = self.mine()
        if len(mine) >= 50 and name not in mine:
            raise MediaError("That's 50 voices of your own. Remove one first.")
        mine[name] = {"first": first, "second": second, "share": max(0, min(100, int(share))), "speed": round(max(0.5, min(2.0, float(speed))), 2)}
        self.mine_path.parent.mkdir(parents=True, exist_ok=True)
        self.mine_path.write_text(json.dumps(mine, indent=1), "utf-8")
        return mine

    def remove_mine(self, name: str) -> dict:
        mine = self.mine()
        mine.pop(name, None)
        self.mine_path.write_text(json.dumps(mine, indent=1), "utf-8")
        return mine

    @staticmethod
    def recipe(first: str, second: str, share: int) -> str:
        return first if share >= 100 or first == second else second if share <= 0 else f"mix:{first}:{int(share)}:{second}"

    async def say_kokoro(self, text: str, voice: str, speed: float = 1.0) -> bytes:
        """Kokoro saying text in a voice, a mix ("mix:a:70:b") or one of yours ("my:name")."""
        if voice.startswith("my:"):
            mix = self.mine().get(voice[3:])
            if not mix:
                raise MediaError("That voice of yours isn't saved any more. Pick another.")
            voice, speed = self.recipe(mix["first"], mix["second"], mix["share"]), mix["speed"]
        with tempfile.TemporaryDirectory(prefix="cw-voice-") as tmp:
            out = Path(tmp) / "said.wav"
            answer = await self._ask({"text": text, "voice": voice, "speed": speed, "out": str(out)})
            if not answer.get("ok"):
                raise MediaError(answer.get("error") or "Kokoro couldn't say that.")
            return out.read_bytes()

    async def _start(self) -> None:
        if self.proc and self.proc.returncode is None:
            return
        self.proc = await asyncio.create_subprocess_exec(
            str(self.voices._voice_python()), "-I", str(HERE / "voice_server.py"), str(self.voices.voice_root),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            creationflags=NO_WINDOW, env=_worker_env())
        ready = await asyncio.wait_for(self.proc.stdout.readline(), 90)
        if not ready.startswith(b'{"ready"'):
            await self.close()
            raise MediaError("Kokoro didn't start.")

    async def _ask(self, request: dict) -> dict:
        async with self.lock:
            await self._start()
            self.proc.stdin.write((json.dumps(request) + "\n").encode())
            await self.proc.stdin.drain()
            answer = json.loads(await asyncio.wait_for(self.proc.stdout.readline(), 120) or b"{}")
            self.last = time.monotonic()
            return answer

    async def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc and proc.returncode is None:
            try:
                proc.stdin.close()
                await asyncio.wait_for(proc.wait(), 5)
            except Exception:
                proc.kill()

    async def rest_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            if self.proc and time.monotonic() - self.last > IDLE_SECONDS:
                await self.close()

    async def choices(self) -> dict:
        kokoro = []
        if self.voices._voice_ready():
            if self._kokoro_names is None:
                try:
                    self._kokoro_names = (await self._ask({"list": True})).get("voices") or []
                except Exception:
                    self._kokoro_names = list(DEFAULT_KOKORO.values())
            kokoro = [*(f"my:{n}" for n in sorted(self.mine())), *self._kokoro_names]
        shop = self.media.shop
        models = [{"id": r["id"], "name": r["name"]} for r in (await asyncio.to_thread(shop.installed) if shop else []) if r["kind"] == "voice"]
        return {"kokoro": kokoro, "labels": {n: kokoro_label(n) for n in kokoro}, "windows": ["Female", "Male"], "models": models}

    async def speak(self, text: str, choice: dict | None) -> bytes | None:
        """The sound of text in this voice, or None when the browser should say it."""
        text = speakable(text)
        if not text:
            return None
        choice = choice or {"engine": "auto", "name": ""}
        engine, name = choice["engine"], choice.get("name") or ""
        if engine == "auto":
            engine = "kokoro" if self.voices._voice_ready() else "windows"
        if engine == "browser":
            return None
        if engine == "kokoro":
            if not self.voices._voice_ready():
                engine = "windows"
            else:
                return await self.say_kokoro(text, name or DEFAULT_KOKORO["Female"])
        if engine == "windows":
            return await self.voices.say(text, "Male" if name == "Male" else "Female", only="windows-voices")
        # A downloaded voice model: the chat model steps off the graphics card for it, like the Notebook's audio.
        folder = self.media.shop.folder("voice", name) if self.media.shop and name else None
        if not folder or not folder.is_dir():
            raise MediaError("That agent's voice model isn't on this laptop any more. Pick another voice for it.")
        async with self.media._lock:
            await self.media.trainer.ensure_ready()
            await self.media.free_memory()
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "said.wav"
                await asyncio.to_thread(self.media._run_worker, "voice", folder, text, out, {})
                return out.read_bytes()
