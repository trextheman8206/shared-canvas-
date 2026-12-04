"""Hold Ctrl+V to talk to the AI, Ctrl+C to type with your voice, and Ctrl+N for notes. A quick tap still pastes, copies and opens.
Or tap Ctrl+C twice to talk without holding anything, and press it once more when you're done.

The keys and the voice box live in a small program of their own (voice_helper.py). This side records, works out what
was said by you, and passes it on. It works while you talk, cutting at your pauses, so there's little left to do when you stop.
"""
from __future__ import annotations

import difflib
import json
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Awaitable, Callable

import numpy as np

from . import shortcuts, speech, voice_me
from .corrections import fix as fix_corrections
from .voice_notes import Phrases
from .voiceprint import RATE

LONGEST_SECONDS = 30 * 60
PAUSE_TO_CUT = 0.55
LEVEL_EVERY = 0.06
CREATE_NO_WINDOW = 0x08000000
LEAD_IN = {"hey", "hi", "hello", "ok", "okay", "yo", "so", "um", "uh", "oh", "wait", "please", "sorry"}
FILLER = re.compile(r"(?:(?<=^)|(?<=[\s,.!?]))(?:um+|uh+|erm+|er|ah+|hmm+|mm+)[,.]?(?=\s|$)\s*", re.I)
RED, GREEN, BLUE = "#f87171", "#34d399", "#22d3ee"
LEARN_SECONDS = 15
LEARN_WORDS = "Read anything out loud in your normal voice until this goes away."
KEEP_LAST = 20
SILENT = 0.0004  # a recording never louder than this is a muted or wrong microphone: even a quiet room is louder


def tidy(text: str) -> str:
    """Dictation shouldn't type the ums, or the mistakes you corrected out loud ("15, oh wait, I meant 50" types "50")."""
    from .corrections import fix
    text = re.sub(r"\s{2,}", " ", FILLER.sub("", fix(text))).strip()
    return text[:1].upper() + text[1:] if text else text


def fix_name(text: str, names: list[str]) -> str:
    """Speech-to-text often gets unusual names nearly right. Near the start of what was said, put the real name back."""
    words = text.split()
    for at, word in enumerate(words[:4]):
        plain = re.sub(r"[^\w]", "", word).lower()
        if not plain or plain in LEAD_IN:
            continue
        match = difflib.get_close_matches(plain, [n.lower() for n in names], n=1, cutoff=0.7)
        if match and len(plain) >= 3 and plain[0] == match[0][0]:
            right = next(n for n in names if n.lower() == match[0])
            words[at] = re.sub(r"[\w]+", right, word, count=1)
            return " ".join(words)
        break
    return text


def in_a_text_box() -> bool:
    """Is the cursor in somewhere that takes typing? If Windows won't say, the answer's no, so the words stay ready to paste."""
    if sys.platform != "win32":
        return False
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            found = auto.GetFocusedControl()
            return bool(found and found.ControlTypeName in ("EditControl", "DocumentControl", "ComboBoxControl"))
    except Exception:
        return False


class LiveWords:
    """Takes sound as it arrives, and hears each phrase in the background as soon as you pause."""

    def __init__(self, hear: Callable[[np.ndarray, str], tuple[list[str], list[str]]]) -> None:
        self.hear = hear
        self.cutter = Phrases(lowest=0.0015, pause=PAUSE_TO_CUT)  # low enough for a whisper; it still follows the room's noise
        self.kept: list[str] = []
        self.raw: list[str] = []
        self.errors: list[str] = []
        self.pieces: queue.Queue = queue.Queue()
        self.first: list[np.ndarray] | None = []  # all of it, until a phrase shows the microphone's loud enough to cut
        self.worker = threading.Thread(target=self._work, daemon=True)
        self.worker.start()

    def feed(self, block: np.ndarray) -> None:
        if self.first is not None:
            self.first.append(block)
        if found := self.cutter.feed(block, time.time()):
            self.first = None
            self.pieces.put(found[1])

    def _work(self) -> None:
        while (piece := self.pieces.get()) is not None:
            try:
                kept, raw = self.hear(piece, " ".join(self.raw)[-120:])
                self.kept += kept
                self.raw += raw
            except Exception as e:
                self.errors.append(str(e)[:200])

    def finish(self) -> str:
        last = self.cutter.flush()
        if last is not None:
            self.pieces.put(last[1])
        elif self.first and not self.raw and self.pieces.empty():  # a very quiet microphone never set off the cutter
            self.pieces.put(np.concatenate(self.first))
        self.first = None
        self.pieces.put(None)
        self.worker.join()
        if self.errors and not self.raw:
            raise RuntimeError(self.errors[0])
        # Using the key means you meant to talk, so if it thinks none of this was you, it's more likely to be wrong than you silent.
        return " ".join(self.kept or self.raw).strip()


class VoiceKeys:
    def __init__(self, hearing, taker, store, send_to_ai: Callable[[str], Awaitable], run_on_loop: Callable, names: Callable[[], list[str]], setting: Callable[[str], object],
                 character: Callable[[str, float], None] | None = None, character_done: Callable[[], None] | None = None, save_position: Callable[[int, int], None] | None = None,
                 app_closed: Callable[[], bool] | None = None, open_app: Callable[[], None] | None = None, quit_app: Callable[[], None] | None = None) -> None:
        self.hearing, self.taker, self.store = hearing, taker, store
        self.send_to_ai, self.run_on_loop, self.names, self.setting = send_to_ai, run_on_loop, names, setting
        self.character, self.character_done, self.save_position = character, character_done, save_position
        self.app_closed, self.open_app, self.quit_app = app_closed or (lambda: False), open_app, quit_app
        self.process: subprocess.Popen | None = None
        self.problem = ""
        self._stream = None
        self._recording = False
        self._kind = ""
        self._started = 0.0
        self._last_level = 0.0
        self._peak = 0.0
        self._live: LiveWords | None = None
        self._lock = threading.Lock()
        self._hide_timer: threading.Timer | None = None
        self._asking: dict | None = None
        self._next_ask = 0
        self.said: list[str] = []  # the last few things, to copy again
        self.log_file: Path | None = None
        self.on_notify: Callable[[dict], None] | None = None  # a reply to a note, from the voice box (main.py)
        self._log_lock = threading.Lock()
        self._loudest = 0.0  # this recording's loudest moment: none at all means the microphone gave silence
        self.learner = voice_me.Learner(hearing, Path(getattr(hearing, "print_path", Path("print.json"))).with_name("learning.json"))

    # -- the helper program ------------------------------------------------------------------------
    @property
    def on(self) -> bool:
        return bool(self.process and self.process.poll() is None)

    def start(self) -> None:
        if self.on or sys.platform != "win32":
            return
        self.process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("voice_helper.py"))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=CREATE_NO_WINDOW, text=True, encoding="utf-8", bufsize=1)
        threading.Thread(target=self._read, args=(self.process,), daemon=True).start()
        self.log("voice keys helper started")
        self.apply_keys()
        self.apply_style()

    def stop(self) -> None:
        process, self.process = self.process, None
        if process:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()

    def key_label(self, kind: str) -> str:
        return shortcuts.label(shortcuts.clean(self.setting("shortcuts"))[kind]) if isinstance(self.setting("shortcuts"), dict) else shortcuts.label(shortcuts.DEFAULTS[kind])

    def apply_keys(self) -> None:
        """What the helper listens for, from Settings."""
        chosen = self.setting("shortcuts")
        chosen = shortcuts.clean(chosen) if isinstance(chosen, dict) else dict(shortcuts.DEFAULTS)
        items = []
        for kind in ("talk", "type", "notes"):
            mods, vk = shortcuts.parse(chosen[kind])
            items.append({"kind": kind, "vk": vk, "mods": mods})
        self._send(do="keys", items=items)

    def pause_keys(self, on: bool) -> None:
        self._send(do="pause_keys", on=on)

    def apply_style(self) -> None:
        self._send(do="style", color=str(self.setting("voice_color") or BLUE), pill=self.setting("voice_pill") is not False, position=self.setting("voice_box_at") or None)
        self._send_buttons()

    def _send_buttons(self) -> None:
        items = [{"id": "notes", "label": "⏹ Stop notes" if self.taker.running else "📝 Note taker"}, {"id": "copy", "label": "📋 Copy last"}]
        if self.app_closed():
            items += [{"id": "open", "label": "⬜ Open app"}, {"id": "quit", "label": "✕ Quit"}]
        self._send(do="buttons", items=items)

    def _send(self, **order) -> None:
        if self.on:
            try:
                self.process.stdin.write(json.dumps(order) + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError):
                pass

    def _show(self, text: str, small: str = "", dot: str = "", seconds: float = 0, bars: bool = False, copy: bool = False) -> None:
        if self._hide_timer:
            self._hide_timer.cancel()
        self._send(do="show", text=text, small=small, dot=dot, bars=bars, copy=copy)
        if seconds:
            self._hide_timer = threading.Timer(seconds, self._after_message)
            self._hide_timer.daemon = True
            self._hide_timer.start()

    def _after_message(self) -> None:
        if self.taker.running:
            self.show_notes_running()
        else:
            self._send(do="hide")

    def show_notes_running(self) -> None:
        name = ""
        try:
            name = self.store.meta(self.taker.note_id)["name"]
        except KeyError:
            pass
        self._show("Taking notes", f"{name}. Tell people they're being written down.", RED)

    def _read(self, process: subprocess.Popen) -> None:
        for line in process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            try:
                self.on_event(event)
            except Exception as e:
                self.problem = str(e)[:200]
        # The helper stopped without being asked to (it crashed, or Windows ended it): the voice keys would be dead
        # until the app restarts, so start it again. A few times at most, in case it can't run at all.
        if self.process is process:
            now = time.monotonic()
            self._restarts = [t for t in getattr(self, "_restarts", []) if now - t < 600] + [now]
            self.process = None
            if len(self._restarts) <= 5:
                time.sleep(2)
                if self.process is None and self.setting("voice_keys") is not False:
                    self.start()
            else:
                self.problem = "The voice keys helper keeps stopping. Turn the voice keys off and on in Settings to try again."

    def log(self, text: str) -> None:
        """A short local record of each try (what happened, never the words said), to find out where it stops."""
        if not self.log_file:
            return
        try:
            with self._log_lock:
                lines = self.log_file.read_text("utf-8").splitlines()[-300:] if self.log_file.exists() else []
                lines.append(time.strftime("%Y-%m-%d %H:%M:%S ") + text)
                self.log_file.write_text("\n".join(lines) + "\n", "utf-8")
        except OSError:
            pass

    def on_event(self, event: dict) -> None:
        kind = event.get("event")
        if kind not in ("moved", "level"):
            self.log(f"helper: {kind} {event.get('kind') or event.get('text') or ''}{' hands-free' if event.get('hands_free') else ''}")
        if kind == "error":
            self.problem = str(event.get("text", ""))
        elif kind == "start":
            if event.get("kind") == "notes":
                self.notes_key()
            else:
                self.begin(str(event.get("kind")), bool(event.get("hands_free")))
        elif kind == "end" and event.get("kind") in ("talk", "type"):
            self.finish(str(event.get("kind")))
        elif kind == "cancel":
            self.cancel()
        elif kind == "chose":
            self.chosen(event)
        elif kind == "moved" and self.save_position:
            self.save_position(int(event.get("x", 0)), int(event.get("y", 0)))
        elif kind == "button":
            self.button(str(event.get("id")))
        elif kind in ("notify_reply", "notify_open") and self.on_notify:
            self.on_notify(event)

    def notify(self, note_id: str, title: str, text: str, choices: list[str] | None = None) -> bool:
        """A note on the laptop's screen while you're away from Shared Canvas, answerable from there. False if the
        voice box isn't running (voice keys off)."""
        if not self.on:
            return False
        if self._hide_timer:
            self._hide_timer.cancel()
        self._send(do="notify", id=note_id, title=title, text=text, choices=list(choices or [])[:6])
        return True

    def button(self, which: str) -> None:
        if which == "notes":
            self.notes_key()
        elif which == "copy":
            self.copy_last()
        elif which == "open" and self.open_app:
            self.open_app()
        elif which == "quit" and self.quit_app:
            self.quit_app()

    def copy_last(self) -> None:
        if not self.said:
            return self._show("Nothing to copy yet", seconds=2)
        import pyperclip
        pyperclip.copy(self.said[-1])
        self._show("Copied", "Now paste it wherever you want", GREEN, 2.5)

    # -- talking and typing ------------------------------------------------------------------------
    def _uses_character(self, kind: str) -> bool:
        return kind == "talk" and self.character is not None and not self.app_closed() and self.setting("character") in ("hologram", "fox")

    def begin(self, kind: str, hands_free: bool = False) -> None:
        if not speech.available():
            self.log("speech-to-text isn't installed")
            return self._show("Speech-to-text isn't installed", dot=RED, seconds=4)
        if kind == "talk" and self.app_closed():  # nothing can tell the AI to do anything without signing in
            self.log("talk key while the app is closed")
            return self._show("The app is closed", f"Open it and sign in to talk to the AI. {self.key_label('type')} and notes still work.", dot=RED, seconds=4)
        import sounddevice
        with self._lock:
            if self._recording:
                return
            self._recording, self._kind, self._started, self._peak, self._loudest = True, kind, time.monotonic(), 0.0, 0.0
            self._live = LiveWords(self.hear)

            def arrived(data, frames, when, status):
                block = data[:, 0].copy()
                live = self._live
                if live:
                    live.feed(block)
                self._peak = max(self._peak, float(np.sqrt(np.mean(block ** 2))))
                self._loudest = max(self._loudest, self._peak)
                now = time.monotonic()
                if now - self._last_level >= LEVEL_EVERY:
                    self._last_level = now
                    self._send(do="level", v=min(1.0, (self._peak * 14) ** 0.7))
                    self._peak = 0.0
                if now - self._started > LONGEST_SECONDS:
                    threading.Thread(target=self.finish, args=(kind,), daemon=True).start()
            try:
                self._stream = sounddevice.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=RATE // 20, callback=arrived)
                self._stream.start()
            except Exception as e:
                self._recording = False
                self.log(f"microphone wouldn't open: {str(e)[:160]}")
                return self._show("The microphone isn't working", str(e)[:100], RED, 5)
        try:
            import sounddevice as sd
            self.log(f"recording {kind} from {sd.query_devices(kind='input')['name']}")
        except Exception:
            self.log(f"recording {kind}")
        threading.Thread(target=self._warm, daemon=True).start()
        if self._uses_character(kind):
            self.character("I'm listening…", 0)
        else:
            self._show("Listening to you" if kind == "talk" else "Listening to type it", f"Press {self.key_label('type')} when you're done · Esc cancels" if hands_free else "Let go when you're done", bars=True)

    def _warm(self) -> None:
        """Gets everything loaded while you talk, so it isn't still loading when you stop."""
        try:
            speech.warm()
            if self.setting("noise_filter"):
                self.hearing.warm()
        except Exception as e:
            self.problem = str(e)[:200]

    def _stop_recording(self) -> LiveWords | None:
        with self._lock:
            if not self._recording:
                return None
            self._recording = False
            stream, self._stream = self._stream, None
            live, self._live = self._live, None
        if stream:
            stream.stop()
            stream.close()
        return live

    def cancel(self) -> None:
        live = self._stop_recording()
        if live:
            threading.Thread(target=live.finish, daemon=True).start()
        self._after_message()

    def finish(self, kind: str) -> None:
        started = self._started
        live = self._stop_recording()
        if not live:
            return
        took = time.monotonic() - started
        self.log(f"stopped after {took:.1f}s, loudest {self._loudest:.4f}")
        if took < 0.25:
            threading.Thread(target=live.finish, daemon=True).start()
            return self._end_character() if self._uses_character(kind) else self._after_message()
        if self._loudest < SILENT and not self._uses_character(kind):
            threading.Thread(target=live.finish, daemon=True).start()
            return self._show("The microphone gave only silence", "Check it isn't muted (the mic key on your keyboard), or pick the right one in Windows sound settings", RED, 8)
        if self._uses_character(kind):
            self.character("Got it, one moment…", 0)
        else:
            self._show("Working it out…")
        threading.Thread(target=self._understand, args=(kind, live), daemon=True).start()

    def _end_character(self) -> None:
        if self.character_done:
            self.character_done()

    def _understand(self, kind: str, live: LiveWords) -> None:
        character = self._uses_character(kind)
        try:
            text = live.finish()
            self.log(f"heard {len(text.split())} words")
        except Exception as e:
            self.log(f"couldn't hear it: {str(e)[:160]}")
            if character:
                self.character("Sorry, I couldn't understand that.", 4)
                return self._end_character()
            return self._show("Couldn't understand that", str(e)[:100], RED, 5)
        if not text:
            if character:
                self.character("I didn't catch anything.", 3)
                return self._end_character()
            return self._show("Didn't catch anything", dot=RED, seconds=2.5)
        learned = self.learner.learned_now
        if learned:
            self.learner.learned_now = False
            self.log("learned your voice from your dictation")
        self.said = [*self.said, text][-KEEP_LAST:]
        if kind == "talk":
            text = fix_name(fix_corrections(text).strip() or text, self.names())
            self.said[-1] = text
            self.run_on_loop(self.send_to_ai(text))
            if character:
                self.character(text[:120], 5)
                return self._end_character()
            self._show("Sent", "Learned your voice: other people are left out from now on" if learned else text[:100], GREEN, 3)
            return
        typed = tidy(text)
        self.said[-1] = typed
        try:
            boxed = self._paste(typed)
        except Exception as e:
            self.log(f"couldn't type it: {str(e)[:160]}")
            return self._show("Couldn't type it", str(e)[:100], RED, 6)
        self.log("typed into a text box" if boxed else "no text box: left it ready to paste")
        if boxed:
            self._show("Typed", "Learned your voice: other people are left out from now on" if learned else typed[:100], GREEN, 5, copy=True)
        else:
            self._show("No text box here, so it's copied", "Click where you want it and paste", GREEN, 10, copy=True)

    def hear(self, samples: np.ndarray, earlier: str = "") -> tuple[list[str], list[str]]:
        """One phrase: what you said, and what was said by anyone. Only drops what it's sure was someone else.
        A whisper skips the noise filter (which would take it for background), and is turned up before it's heard."""
        whisper = voice_me.is_whisper(samples)
        if self.setting("noise_filter") and not whisper:
            samples = self.hearing.clean(samples)
        names = ", ".join(self.names())
        hint = " ".join(x for x in (f"{names}." if names else "", earlier) if x)
        only_me = self.setting("voice_only_me") is not False and getattr(self.hearing, "available", lambda: True)()
        if only_me and not whisper:
            try:
                self.learner.observe(samples)  # you're holding the key, so this is mostly you: it learns your voice
            except Exception as e:
                self.problem = str(e)[:200]
        mine, share = samples, 1.0
        if only_me and self.hearing.mine:
            try:
                mine, share = voice_me.only_me(samples, self.hearing)
            except Exception as e:
                self.problem = str(e)[:200]
        if share < 1.0:
            self.log(f"silenced {100 - share * 100:.0f}% of a phrase as someone else")
        heard = mine if share > 0 else samples  # none of it like you: heard whole, kept only as the fallback
        parts = speech.transcribe_parts(voice_me.level(heard), hint=hint, **({"quiet": True} if whisper else {}))
        raw = [p[2] for p in parts]
        if share == 0:
            return [], raw
        if only_me and self.hearing.mine and not whisper:  # and each thing said is checked once more, as a whole
            return [p[2] for p in parts if self.hearing.is_me(heard[int(p[0] * RATE):int(p[1] * RATE)]) is not False], raw
        return raw, raw

    def what_i_said(self, samples: np.ndarray) -> str:
        kept, raw = self.hear(samples)
        return " ".join(kept or raw).strip()

    @staticmethod
    def _paste(text: str) -> bool:
        """Through the clipboard, which works in every app and with every language. In a text box the clipboard is put
        back as it was. Anywhere else your words stay on it, ready to paste. True if it was a text box."""
        import pyautogui
        import pyperclip
        boxed = in_a_text_box()
        try:
            before = pyperclip.paste()
        except Exception:
            before = None
        pyperclip.copy(text)
        time.sleep(0.05)
        pyautogui.hotkey("ctrl", "v")
        if boxed:
            time.sleep(0.4)
            if before is not None:
                pyperclip.copy(before)
        return boxed

    # -- notes -------------------------------------------------------------------------------------
    def notes_key(self) -> None:
        if self.taker.running:
            self.stop_notes()
            return
        latest = self.store.latest()
        recent = self.store.listing()[:3]
        choices = [{"id": "new", "label": "＋ Make a new note"}]
        choices += [{"id": n["id"], "label": f"{'Keep using' if n['id'] == (latest or {}).get('id') else 'Use'}: {n['name'][:40]}"} for n in recent]
        choices.append({"id": "cancel", "label": "Cancel"})
        self._next_ask += 1
        self._asking = {"id": self._next_ask}
        if self._hide_timer:
            self._hide_timer.cancel()
        self._send(do="ask", id=self._next_ask, text="Take notes in…", small="Is this a new conversation, or more of one you've got?", choices=choices)
        timer = threading.Timer(30, self._ask_expired, (self._next_ask,))
        timer.daemon = True
        timer.start()

    def _ask_expired(self, number: int) -> None:
        if self._asking and self._asking["id"] == number:
            self._asking = None
            self._send(do="hide")

    def chosen(self, event: dict) -> None:
        if not self._asking or event.get("id") != self._asking["id"]:
            return
        self._asking = None
        choice = str(event.get("choice"))
        if choice == "cancel":
            self._send(do="hide")
            return
        self.start_notes(None if choice == "new" else choice)

    def start_notes(self, note_id: str | None) -> dict | None:
        self.taker.cleaning = bool(self.setting("noise_filter"))
        try:
            meta = self.taker.start(note_id)
        except (ValueError, KeyError) as e:
            self._show("Couldn't start notes", str(e)[:100], RED, 5)
            return None
        self._send_buttons()
        self.show_notes_running()
        return meta

    def stop_notes(self) -> None:
        self._show("Saving your notes…", dot=BLUE)
        threading.Thread(target=self._finish_notes, daemon=True).start()

    def _finish_notes(self) -> None:
        self.taker.stop()
        self._send_buttons()
        self._show("Notes saved", "Find them in the Voice Notes tool", GREEN, 3)

    # -- learning your voice -------------------------------------------------------------------------
    def learn_voice(self) -> None:
        """Blocking: records you reading, and keeps a voice print of it."""
        import sounddevice
        self._show("Learning your voice", LEARN_WORDS, GREEN)
        try:
            recording = sounddevice.rec(LEARN_SECONDS * RATE, samplerate=RATE, channels=1, dtype="float32")
            sounddevice.wait()
            self.hearing.learn(self.hearing.clean(recording[:, 0]))
        except Exception:
            self._show("That didn't work", "Try again, and read for the whole time", RED, 4)
            raise
        self.learner.forget()  # the 15 seconds you read beat anything it was piecing together
        self._show("Got your voice", dot=GREEN, seconds=3)
