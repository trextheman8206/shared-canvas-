"""Agent memory: what each agent has learned from watching the human, plus notes it was told to keep.

Every agent has its own folder, data/memories/<agent>/, and each memory is one small JSON file —
no screenshots or videos are kept. Two kinds:
  lesson — the human showed it how to do something (Train mode, or taking over mid-task); the
           steps are recorded by watching clicks and typing, then summarized into a reusable recipe
           with a first-person line like "The user showed me how to find his show on Netflix."
  note   — something the agent was asked (or decided) to remember.
data/memories/shared/ holds memories every agent can use (older memories were moved there).
When a request looks similar, the best matches go into the agent's prompt.
"""
from __future__ import annotations

import json
import queue
import re
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

KINDS = {"lesson": "Lessons it was shown", "note": "Things it remembers"}
SHARED = "shared"
STOP_KEY = "f9"
LOCKED_OWNERS = {"nova", "ledger", "pixel"}  # what the built-in agents have learned can't be deleted, even by accident
STOPWORDS = set("a an the to of in on for and or my me please can you could would will then it this that with "
                "using use is are be i do go up into onto from by at as".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in STOPWORDS and len(w) > 1}


def _slug(text: str) -> str:
    return (re.sub(r"[^a-z0-9]+", "-", (text or "memory").lower()).strip("-")[:40] or "memory") + "-" + uuid.uuid4().hex[:4]


def owner_of(agent: dict | None) -> str:
    """The memory folder name for an agent profile (its name), or the shared folder."""
    name = (agent or {}).get("name") or ""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or SHARED


# ----------------------------------------------------------------------------------------------
# Store
# ----------------------------------------------------------------------------------------------
class MemoryStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self._migrate_old_layout()

    def _path(self, owner: str, mem_id: str) -> Path:
        if not re.fullmatch(r"[a-z0-9-]+", owner or "") or not re.fullmatch(r"[a-z0-9-]+", mem_id or ""):
            raise ValueError("bad memory id")
        return self.root / owner / f"{mem_id}.json"

    def _migrate_old_layout(self) -> None:
        """Older versions kept demos in recorded/, step-ins/ and uploaded/ folders (with screenshots).
        Copy their text into shared/ once; the old folders are left alone on disk."""
        for old in ("recorded", "step-ins", "uploaded"):
            for f in (self.root / old).glob("*/memory.json"):
                target = self.root / SHARED / f"{f.parent.name}.json"
                if target.exists():
                    continue
                try:
                    mem = json.loads(f.read_text("utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                for key in ("frames", "video", "source"):
                    mem.pop(key, None)
                mem.update(owner=SHARED, kind="lesson", id=f.parent.name)
                mem.setdefault("summary", f"The user showed me: {mem.get('title', 'a task')}.")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(mem, indent=2), "utf-8")

    def list(self, owner: str | None = None) -> list[dict]:
        out = []
        folders = [self.root / owner] if owner else [p for p in self.root.iterdir() if p.is_dir()]
        for folder in folders:
            for f in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                try:
                    mem = json.loads(f.read_text("utf-8"))
                    mem["locked"] = folder.name in LOCKED_OWNERS
                    out.append(mem)
                except (OSError, json.JSONDecodeError):
                    continue
        return out

    def owners(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir() if p.is_dir() and any(p.glob("*.json")))

    def get(self, owner: str, mem_id: str) -> dict | None:
        f = self._path(owner, mem_id)
        return json.loads(f.read_text("utf-8")) if f.exists() else None

    def create(self, owner: str, kind: str, title: str, **fields) -> dict:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        mem = {"id": _slug(title), "owner": owner, "kind": kind, "title": title, "summary": "", "applies_to": "",
               "when_to_use": "", "steps": [], "raw_steps": [], "tags": [], "status": "recording",
               "created": datetime.now().strftime("%Y-%m-%d %H:%M"), **fields}
        return self.save(mem)

    def save(self, mem: dict) -> dict:
        path = self._path(mem["owner"], mem["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(mem, indent=2), "utf-8")
        return mem

    def delete(self, owner: str, mem_id: str, force: bool = False) -> None:
        """force: only for an empty recording that never became a lesson."""
        if owner in LOCKED_OWNERS and not force:
            raise ValueError(f"What {owner.title()} has learned is locked, so it can't be deleted.")
        from send2trash import send2trash
        send2trash(str(self._path(owner, mem_id)))  # recoverable from the Recycle Bin

    def remember(self, owner: str, text: str) -> dict:
        """A note the agent keeps (e.g. "Jamie's favourite show is Cyberpunk: Edgerunners")."""
        text = " ".join(str(text).split())[:500]
        if not text:
            raise ValueError("nothing to remember")
        return self.create(owner, "note", text[:60], summary=text, status="ready", tags=sorted(_words(text))[:8])

    # -- recall ----------------------------------------------------------------------------------
    def recall(self, query: str, owner: str | None = None, limit: int = 3, always: list[str] | None = None) -> list[dict]:
        """The memories that fit a request best, from this agent's folder and the shared one."""
        q = _words(query)
        pool = self.list(owner) + (self.list(SHARED) if owner and owner != SHARED else []) if owner else self.list()
        scored = []
        for m in pool:
            if m.get("status") not in ("ready", "raw"):
                continue
            if always and m["id"] in always:
                scored.append((1e9, m))
                continue
            text = " ".join([m.get("title", ""), m.get("summary", ""), m.get("applies_to", ""),
                             m.get("when_to_use", ""), " ".join(m.get("tags", []))])
            score = len(q & _words(text)) * 2 + len(q & _words(" ".join(m.get("steps", [])))) * 0.5
            if m.get("owner") == owner:
                score += 0.5  # its own lessons win ties over shared ones
            # generalized lessons ("any app") also help with requests about other apps
            if re.search(r"\bany\b|\{app\}|\bevery\b", m.get("applies_to", ""), re.I) and \
                    q & {"open", "launch", "start", "app"}:
                score += 1.5
            if score >= 2:
                scored.append((score, m))
        return [m for _, m in sorted(scored, key=lambda s: -s[0])[:limit]]

    @staticmethod
    def prompt_block(mems: list[dict]) -> str:
        if not mems:
            return ""
        parts = ["\n\nMEMORY — things you learned from the human. Follow these, substituting the right names, "
                 "and use numbered elements to click:"]
        for m in mems:
            if m.get("kind") == "note":
                parts.append(f"\n* {m.get('summary') or m['title']}")
                continue
            steps = m.get("steps") or m.get("raw_steps") or []
            head = m.get("summary") or f"\"{m['title']}\""
            parts.append(f"\n* {head}" + (f" (applies to: {m['applies_to']})" if m.get("applies_to") else ""))
            parts += [f"  {i}. {s}" for i, s in enumerate(steps[:15], 1)]
        return "\n".join(parts)


# ----------------------------------------------------------------------------------------------
# Recorder (watching the human — nothing but step text is kept)
# ----------------------------------------------------------------------------------------------
class Recorder:
    """Global mouse/keyboard hooks while learning. Clicks are resolved to the UI element under the
    pointer (via UI Automation) and noted by name; typing is grouped into text; password fields are
    never recorded; the AI's own synthetic input is ignored. No images are saved."""

    def __init__(self, store: MemoryStore, computer, on_stop_hotkey) -> None:
        self.store, self.computer, self.on_stop_hotkey = store, computer, on_stop_hotkey
        self.mem: dict | None = None
        self._events: queue.Queue = queue.Queue()
        self._listeners: list = []
        self._worker: threading.Thread | None = None
        self._buffer = ""
        self._mods: set[str] = set()
        self.started = 0.0
        self.auto = False         # started by a takeover: stops by itself once the human goes idle
        self.training = False     # Train mode: lessons are cut at pauses and learning carries on
        self.last_input = 0.0

    @property
    def active(self) -> bool:
        return self.mem is not None

    def status(self) -> dict:
        if not self.mem:
            return {"active": False, "training": False}
        return {"active": True, "owner": self.mem["owner"], "title": self.mem["title"], "training": self.training,
                "steps": len(self.mem["raw_steps"]), "seconds": int(time.time() - self.started)}

    def start(self, owner: str, title: str, context: str = "", auto: bool = False, banner: str | None = None,
              training: bool = False) -> dict:
        if self.active:
            raise RuntimeError("already watching")
        from pynput import keyboard, mouse
        self.mem = self.store.create(owner, "lesson", title, context=context)
        self.started = self.last_input = time.time()
        self.auto, self.training = auto, training
        self._buffer, self._mods = "", set()
        self._worker = threading.Thread(target=self._work, name="recorder", daemon=True)
        self._worker.start()
        self._listeners = [mouse.Listener(on_click=self._on_click, on_scroll=self._on_scroll, on_move=self._on_move),
                           keyboard.Listener(on_press=self._on_press, on_release=self._on_release)]
        for listener in self._listeners:
            listener.start()
        self.computer.overlay.set_recording(banner or f"Watching: {title[:50]}  ·  press F9 to stop")
        return self.mem

    def feed(self, event: tuple) -> None:
        """Record an event that happened just before watching started (the click that took over)."""
        if self.active:
            self.last_input = time.time()
            self._events.put(event)

    def idle_for(self) -> float:
        """Seconds since the human last moved, clicked, scrolled or typed (0 when not watching)."""
        return time.time() - self.last_input if self.active else 0.0

    def stop(self) -> dict | None:
        if not self.active:
            return None
        for listener in self._listeners:
            listener.stop()
        self._flush_text()
        self._events.put(None)
        self._worker.join(timeout=10)
        self.computer.overlay.set_recording(None)
        self.auto = self.training = False
        mem, self.mem = self.mem, None
        mem["status"] = "raw"
        mem["duration"] = int(time.time() - self.started)
        return self.store.save(mem)

    # -- hook callbacks (pynput threads: keep them tiny) ---------------------------------------
    def _human(self) -> bool:
        return self.active and not self.computer.ai_is_injecting()

    def _on_move(self, x, y):
        if self._human():
            self.last_input = time.time()

    def _on_click(self, x, y, button, pressed):
        if self._human():
            self.last_input = time.time()
        if pressed and self._human():
            self._flush_text()
            self._events.put(("click", int(x), int(y), getattr(button, "name", str(button))))

    def _on_scroll(self, x, y, dx, dy):
        if self._human():
            self.last_input = time.time()
            self._flush_text()
            self._events.put(("scroll", "down" if dy < 0 else "up"))

    def _on_press(self, key):
        if not self._human():
            return
        self.last_input = time.time()
        name = getattr(key, "name", None)
        if name == STOP_KEY:
            self.on_stop_hotkey()
            return
        if name in ("ctrl_l", "ctrl_r", "alt_l", "alt_r", "alt_gr", "cmd", "cmd_l", "cmd_r", "shift", "shift_l", "shift_r"):
            self._mods.add(name.split("_")[0])
            return
        char = getattr(key, "char", None)
        if char and char.isprintable() and not (self._mods & {"ctrl", "alt", "cmd"}):
            if not self._buffer:
                self._events.put(("text_start",))
            self._buffer += char
        elif name == "space" and not (self._mods & {"ctrl", "alt", "cmd"}):
            self._buffer += " "
        elif name == "backspace" and self._buffer:
            self._buffer = self._buffer[:-1]
        else:
            self._flush_text()
            combo = [m for m in ("ctrl", "alt", "shift", "cmd") if m in self._mods]
            k = name or (char or "").lower() or str(key)
            if combo or k in ("enter", "tab", "esc", "delete", "up", "down", "left", "right", "home", "end",
                              "page_up", "page_down") or (k.startswith("f") and k[1:].isdigit()):
                self._events.put(("key", "+".join(combo + [("win" if k.startswith("cmd") else k)])))

    def _on_release(self, key):
        name = getattr(key, "name", "") or ""
        for m in ("ctrl", "alt", "cmd", "shift"):
            if name.startswith(m):
                self._mods.discard(m)

    def _flush_text(self):
        if self._buffer:
            self._events.put(("type", self._buffer))
            self._buffer = ""

    # -- worker: element lookups (needs COM, so it lives on one thread) --------------------------
    def _work(self):
        import uiautomation as auto
        redact = False
        last_scroll = None
        with auto.UIAutomationInitializerInThread(debug=False):
            while (ev := self._events.get()) is not None:
                kind = ev[0]
                try:
                    if kind == "text_start":
                        focused = auto.GetFocusedControl()
                        redact = bool(focused and focused.GetPropertyValue(auto.PropertyId.IsPasswordProperty))
                    elif kind == "type":
                        self._add("type " + ("[a password — not recorded]" if redact else json.dumps(ev[1])))
                        redact = False
                    elif kind == "key":
                        self._add(f"press {ev[1]}")
                    elif kind == "scroll":
                        if last_scroll != ev[1]:
                            self._add(f"scroll {ev[1]}")
                        last_scroll = ev[1]
                        continue
                    elif kind == "click":
                        _, x, y, button = ev
                        el = auto.ControlFromPoint(x, y)
                        top = el.GetTopLevelControl() if el else None
                        window = (top.Name if top else "") or ""
                        if "Shared Canvas" in window:
                            continue  # the human using the app itself (Stop, chat, the hologram)
                        role = el.ControlTypeName.removesuffix("Control") if el else "spot"
                        name = (el.Name or "").strip().replace("\n", " ")[:60] if el else ""
                        what = f'{role} "{name}"' if name else f"the {role.lower()} at ({x}, {y})"
                        where = " on the taskbar" if top and top.ClassName == "Shell_TrayWnd" else \
                            (f' in "{window[:50]}"' if window else "")
                        verb = {"left": "click", "right": "right-click", "middle": "middle-click"}.get(button, "click")
                        self._add(f"{verb} {what}{where}")
                    last_scroll = None
                except Exception as e:  # one bad lookup must not end the lesson
                    print(f"[recorder] {kind}: {e}", file=sys.stderr)

    def _add(self, step: str) -> None:
        self.mem["raw_steps"].append(step)
        self.store.save(self.mem)


# ----------------------------------------------------------------------------------------------
# Summarizing a lesson into a reusable, generalized memory
# ----------------------------------------------------------------------------------------------
SUMMARY_PROMPT = """You turn a demonstration of a computer task into a reusable memory for an AI
agent that controls a Windows PC (it can open apps by name, click numbered UI elements, type,
press keys and use files).

Generalize: if the demo opens or uses one specific app, website or file, describe the steps so
they work for ANY app/website/file of that kind and write the specific one as an example
(e.g. applies_to "opening any app pinned to the taskbar (e.g. Netflix)"). Refer to UI elements by
their visible names, not pixel positions. Leave out accidental or repeated clicks.

Reply with ONLY one JSON object:
{"title": "short name", "summary": "one first-person sentence, e.g. The user showed me how to find his favourite show on Netflix.",
 "applies_to": "what tasks this works for", "when_to_use": "one sentence",
 "steps": ["step 1", "step 2", "..."], "tags": ["keyword", "..."]}"""


def summary_request(mem: dict) -> list[dict]:
    lines = [f"Demonstration title: {mem['title']}"]
    if mem.get("context"):
        lines.append(f"The agent was trying to do this when the human showed it: {mem['context']}")
    if mem.get("raw_steps"):
        lines.append("Recorded steps:\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(mem["raw_steps"], 1)))
    return [{"role": "system", "content": SUMMARY_PROMPT}, {"role": "user", "content": "\n\n".join(lines)}]


def apply_summary(mem: dict, text: str) -> dict:
    """Merge the model's JSON reply into the memory; fall back to the raw steps if it's unusable."""
    from .gateway.openai_compat import _json_values
    data = next((v for v in _json_values(text or "") if isinstance(v, dict) and v.get("steps")), None)
    if data:
        mem.update(title=str(data.get("title") or mem["title"])[:80],
                   summary=str(data.get("summary") or "")[:300],
                   applies_to=str(data.get("applies_to", ""))[:200],
                   when_to_use=str(data.get("when_to_use", ""))[:300],
                   steps=[str(s)[:200] for s in data["steps"]][:20],
                   tags=[str(t)[:30] for t in data.get("tags", [])][:10], status="ready")
    else:
        mem.update(steps=list(mem.get("raw_steps", [])), status="ready" if mem.get("raw_steps") else "raw")
    if not mem.get("summary"):
        what = (mem.get("context") or mem["title"]).rstrip(".")
        mem["summary"] = f"The user showed me how to: {what}."
    return mem


def append_training_example(root: Path, mem: dict) -> Path:
    """Every finished lesson is also saved as a training example (JSON Lines), ready for fine-tuning a
    model later with a trainer of your choice."""
    path = root / mem["owner"] / "lessons.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    example = {"time": datetime.now().isoformat(timespec="seconds"), "agent": mem["owner"], "task": mem.get("context")
               or mem["title"], "summary": mem.get("summary", ""), "steps": mem.get("steps") or mem.get("raw_steps", []),
               "raw_steps": mem.get("raw_steps", [])}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(example) + "\n")
    return path
