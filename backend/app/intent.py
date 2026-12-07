"""Suggestions while you type, and one-shot actions: the chat box guesses what you're asking for as you type it.

Like an intent model, but phase 1 uses no model at all: fast patterns built from the app's own tools, filled with real
options (your canvas tools, your smart-home devices, the laptop's read-only checks). Each keystroke asks for suggestions;
the answer comes back in a few milliseconds.

When what you've typed is a complete request for one of a few simple, safe actions (a reminder, a light, opening a
canvas tool, a laptop check, something to remember), it's offered as a ⚡ chip that runs straight away through the AI's
own tool code (the same checks and approvals), without a chat turn: instant, and no tokens. Anything else goes to the AI
as before. Host only.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from .gateway.base import ToolCall
from .intent_model import GUESS_CHIPS
from .schedules import parse_when

STARTERS = ["remind me to ", "remember that ", "open the ", "turn off the ", "turn on the ", "check my battery", "check my memory",
            "check my disk space", "check my graphics card", "what's the weather in ", "search the web for ", "make a dataset for "]
WHEN_CHOICES = ["in 20 minutes", "in 1 hour", "at 7pm", "tomorrow at 9am"]
CHECKS = {  # words you might use → (target, the terminal tool's command, how it's said)
    "battery": ("laptop", "battery", "battery"), "memory": ("laptop", "ram", "memory"), "ram": ("laptop", "ram", "memory"),
    "disk space": ("laptop", "disk", "disk space"), "disk": ("laptop", "disk", "disk space"), "storage": ("laptop", "disk", "disk space"),
    "graphics card": ("laptop", "gpu", "graphics card"), "gpu": ("laptop", "gpu", "graphics card"), "processor": ("laptop", "cpu", "processor"),
    "cpu": ("laptop", "cpu", "processor"), "network": ("laptop", "network", "network"), "temperature": ("laptop", "temps", "temperature"),
    "temps": ("laptop", "temps", "temperature"), "uptime": ("laptop", "uptime", "uptime"), "phone battery": ("phone", "battery", "phone battery"),
    "phone storage": ("phone", "storage", "phone storage")}
CHECK_NAMES = ["battery", "memory", "disk space", "graphics card", "processor", "network", "temperature", "phone battery"]

REMIND = re.compile(r"^(?:please\s+)?remind me (?:to )?(?P<rest>.*)$", re.I)
WHEN_TAIL = re.compile(r"\s+(?P<when>in \d+ ?(?:min(?:ute)?s?|hours?|hrs?)|at \d{1,2}(?::\d{2})?\s*(?:am|pm)?|(?:tomorrow|today)(?: at)? \d{1,2}(?::\d{2})?\s*(?:am|pm)?|tonight|this evening|at noon|tomorrow morning)"
                       r"(?P<repeat>\s+every (?:day|weekday|week|hour))?\s*$", re.I)
REMEMBER = re.compile(r"^(?:please\s+)?remember (?:that )?(?P<fact>.+)$", re.I)
OPEN = re.compile(r"^(?:open|switch to|show me|show|go to) (?:the |my )?(?P<what>.*)$", re.I)
SWITCH = re.compile(r"^(?:turn|switch) (?P<how>on|off) (?:the |my )?(?P<what>.*)$|^(?:turn|switch) (?:the |my )?(?P<what2>.+?) (?P<how2>on|off)$", re.I)
DIM = re.compile(r"^(?:dim|set|turn) (?:the |my )?(?P<what>.+?) (?:to |at )?(?P<level>\d{1,3}) ?%?$", re.I)
CHECK = re.compile(r"^(?:check|show|what'?s|what is|how'?s|how is|how much)(?: is)?(?: my| the)? ?(?P<what>[a-z ]*?)(?: is| am i| are)?(?: left| free| used| using| in use| use| usage| level| at)?\??$", re.I)
REPEATS = {"every day": "daily", "every weekday": "weekdays", "every week": "weekly", "every hour": "hourly"}
SPOKEN_TIMES = {"tonight": "9pm", "this evening": "7pm", "at noon": "noon", "tomorrow morning": "tomorrow 9am"}


def _chip(label: str, text: str) -> dict:
    return {"label": label, "text": text}


MAX_PHRASES = 400
MAX_PHRASE = 120
HALF_LIFE_DAYS = 30
PRIVATE = re.compile(r"\d{6,}|passw|password|pin\b|code is|ssn|card number|\bkey\b|token|@", re.I)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower()).rstrip(" .!?")


class Habits:
    """What you actually use, kept only on this laptop (data/intent_habits.json), to put your usual choices first.

    Counted: suggestions you take, ⚡ actions you run, and short messages you send (a message is only ever suggested back
    once you've sent it twice). Anything that looks private (long numbers, passwords, codes, keys, email addresses) is
    never kept. Older use counts for less: it halves every 30 days. "Forget my suggestions" wipes it."""

    def __init__(self, path) -> None:
        self.path = path
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError, AttributeError):
            data = {}
        self.phrases: dict[str, dict] = data.get("phrases") or {}
        self.whens: dict[str, dict] = data.get("whens") or {}

    @staticmethod
    def _weight(entry: dict) -> float:
        return entry.get("n", 0) * 0.5 ** ((time.time() - entry.get("last", 0)) / 86400 / HALF_LIFE_DAYS)

    def record(self, text: str, kind: str, tool: str | None = None) -> None:
        key = _norm(text)
        if not key or len(key) > MAX_PHRASE or PRIVATE.search(key) or kind not in ("chip", "ran", "sent"):
            return
        entry = self.phrases.setdefault(key, {"n": 0, "text": str(text).strip()[:MAX_PHRASE], "kinds": {}})
        if tool:
            entry["tool"] = tool  # what the intent model learns from: you typed this, and this tool did it
        entry["n"] += 1
        entry["last"] = time.time()
        entry["kinds"][kind] = entry["kinds"].get(kind, 0) + 1
        if w := (WHEN_TAIL.search(" " + key) if REMIND.match(key) else None):
            when = w.group("when").lower()
            slot = self.whens.setdefault(when, {"n": 0})
            slot["n"] += 1
            slot["last"] = time.time()
        if len(self.phrases) > MAX_PHRASES:  # the least used go first
            for old in sorted(self.phrases, key=lambda k: self._weight(self.phrases[k]))[:len(self.phrases) - MAX_PHRASES]:
                del self.phrases[old]
        self._save()

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".tmp")
        part.write_text(json.dumps({"phrases": self.phrases, "whens": self.whens}, ensure_ascii=False), "utf-8")
        part.replace(self.path)

    def forget(self) -> int:
        count = len(self.phrases)
        self.phrases, self.whens = {}, {}
        self._save()
        return count

    def score(self, text: str) -> float:
        """How much you use this, or things that start with it (so "open the Kanban" counts for "open the Kanban board")."""
        key = _norm(text)
        return sum(self._weight(e) for k, e in self.phrases.items() if k == key or k.startswith(key + " "))

    def yours(self, typed: str, limit: int = 3) -> list[dict]:
        """Your own requests that start with what's typed, most used first. A message you only sent once isn't offered."""
        low = _norm(typed)
        hits = [e for k, e in self.phrases.items() if k.startswith(low) and k != low
                and (e["kinds"].get("chip") or e["kinds"].get("ran") or e["kinds"].get("sent", 0) >= 2)]
        hits.sort(key=self._weight, reverse=True)
        return [{"label": e["text"], "text": e["text"], "yours": True} for e in hits[:limit]]

    def times(self, limit: int = 2) -> list[str]:
        return [w for w, _ in sorted(self.whens.items(), key=lambda kv: self._weight(kv[1]), reverse=True)[:limit]]


class Intents:
    def __init__(self, agent, tool_names, habits_path=None, model=None, dataset=None, onboarding=None) -> None:
        self.agent = agent
        self.tool_names = tool_names  # () -> the canvas tools' names
        self.habits = Habits(habits_path)
        self.model = model  # intent_model.IntentModel: guesses the tool when no pattern catches the wording
        self.dataset = dataset  # the tool-calling dataset it learns from
        self.onboarding = onboarding  # intent_onboard.MCPOnboarding: what your MCP servers' tools are for
        self._devices: tuple[float, list[str]] = (0.0, [])
        self._training = None

    def keep_model_fresh(self) -> None:
        """In the background: learns any new MCP tools, then trains the intent model again if what it learns from
        changed (it checks every 5 minutes)."""
        if self.model and not (self._training and not self._training.done()):
            def work():
                if self.onboarding:
                    self.onboarding.scan()
                self.model.refresh(self.dataset, self.habits, self.onboarding)
            try:
                self._training = asyncio.get_running_loop().run_in_executor(None, work)
            except RuntimeError:
                pass

    async def guessed(self, typed: str) -> list[dict]:
        """Chips from the model's guess, when no pattern understood the wording. Marked ✨: they're guesses."""
        found = self.model.guess(typed) if self.model else None
        if not found:
            return []
        tool, _p = found
        words = set(re.findall(r"[a-z0-9]+", typed.lower()))
        overlap = lambda name: len(words & set(re.findall(r"[a-z0-9]+", name.lower())))  # noqa: E731
        chips = []
        if tool == "terminal":
            names = sorted(CHECK_NAMES, key=lambda n: -max(overlap(n), max((overlap(k) for k, v in CHECKS.items() if v[2] == n), default=0)))
            if any(w in typed.lower() for w in ("hot", "warm", "heat", "temperature")):
                names = ["temperature", *[n for n in names if n != "temperature"]]
            chips = [_chip(f"check my {n}", f"check my {n}") for n in names[:3]]
        elif tool == "smart_home":
            names = sorted(await self.devices(), key=lambda n: -overlap(n))[:2]
            chips = [_chip(f"turn {how} the {n}", f"turn {how} the {n}") for n in names for how in ("on", "off")]
        elif tool == "open_canvas_tool":
            names = [n for n in self.tool_names() if overlap(n)] or self.tool_names()[:3]
            chips = [_chip(f"open the {n}", f"open the {n}") for n in names[:3]]
        elif tool.startswith("mcp__") and self.onboarding and tool in self.onboarding.tools:
            chips = [self.onboarding.chip(tool)]
        elif tool in GUESS_CHIPS:
            label, pattern = GUESS_CHIPS[tool]
            chips = [_chip(label, pattern.format(text=typed.rstrip(" ?.!")))]
        for c in chips:
            c["guess"] = True
        return chips

    async def devices(self) -> list[str]:
        """Smart-home device names, kept for a minute so typing never waits on Home Assistant."""
        home = getattr(self.agent, "smart_home", None)
        if not home or not home.configured():
            return []
        at, names = self._devices
        if time.monotonic() - at > 60:
            try:
                found = await home.run({"action": "list"})
                names = [d["name"] for d in found.get("devices") or [] if d.get("name")] if found.get("ok") else []
            except Exception:
                names = []
            self._devices = (time.monotonic(), names)
        return names

    # -- understanding what's typed -----------------------------------------------------------------
    async def read(self, text: str) -> dict:
        """{"chips": [...], "ready": {...} or None}. A chip finishes what's typed; ready is a complete one-shot action."""
        raw = str(text or "")[:300]
        typed = raw.strip()
        low = typed.lower()
        chips: list[dict] = []
        ready = None
        if not typed:
            return {"chips": [], "ready": None}

        if m := REMIND.match(typed):
            rest = m.group("rest").strip()
            if w := WHEN_TAIL.search(" " + rest):
                what = (" " + rest)[:w.start()].strip()
                when = SPOKEN_TIMES.get(w.group("when").lower()) or re.sub(r"\s+at\s+", " ", re.sub(r"^at\s+", "", w.group("when"), flags=re.I), flags=re.I)
                repeat = REPEATS.get((w.group("repeat") or "").strip().lower(), "once")
                if what and _valid_when(when):
                    ready = {"tool": "schedule_task", "args": {"action": "add", "prompt": f"Remind them to {what}.", "when": when, "repeat": repeat},
                             "say": f"Remind you to {what} {w.group('when')}{(' ' + w.group('repeat').strip()) if w.group('repeat') else ''}"}
                    if not w.group("repeat"):
                        chips += [_chip(r, f"{typed} {r}") for r in ("every day", "every weekday")]
            elif rest:
                usual = [t for t in self.habits.times() if t not in WHEN_CHOICES]
                chips += [_chip(c, f"{typed} {c}") for c in [*usual, *WHEN_CHOICES]]
        elif m := REMEMBER.match(typed):
            fact = m.group("fact").strip()
            if len(fact) >= 4:
                ready = {"tool": "remember", "args": {"text": fact[0].upper() + fact[1:]}, "say": f"Remember: {fact}"}
        elif m := DIM.match(typed):
            device = _match(m.group("what"), await self.devices())
            level = min(100, int(m.group("level")))
            if device:
                ready = {"tool": "smart_home", "args": {"action": "control", "device": device, "do": "brightness", "value": str(level)}, "say": f"Set {device} to {level}%"}
        elif m := SWITCH.match(typed):
            how = (m.group("how") or m.group("how2") or "").lower()
            what = (m.group("what") if m.group("what") is not None else m.group("what2") or "").strip()
            names = await self.devices()
            device = _match(what, names)
            if device:
                ready = {"tool": "smart_home", "args": {"action": "control", "device": device, "do": how}, "say": f"Turn {how} {device}"}
            else:
                chips += [_chip(n, f"turn {how} the {n}") for n in _starting(what, names)]
        elif m := OPEN.match(typed):
            what, lead = m.group("what").strip(), typed[:m.start("what")]
            if what.lower() in ("the", "my"):  # "open the", before the space: every tool
                what, lead = "", f"{typed} "
            names = self.tool_names()
            tool = _match(what, names)
            if tool:
                ready = {"tool": "open_canvas_tool", "args": {"tool": tool}, "say": f"Open {tool}"}
            chips += [_chip(n, f"{lead}{n}") for n in _starting(what, names) if n != tool]
        elif (m := CHECK.match(typed)) and (what := m.group("what").strip().lower()):
            if what in CHECKS:
                target, command, said = CHECKS[what]
                ready = {"tool": "terminal", "args": {"target": target, "command": command}, "say": f"Check your {said}"}
            else:
                chips += [_chip(n, f"check my {n}") for n in CHECK_NAMES if n.startswith(what)]

        if len(low) <= 24 and not ready:  # the start of something: ways to finish it
            chips += [_chip(s.strip(), s) for s in STARTERS if s.startswith(low) and s.strip() != low]
        # Your usual choices first: what you use most moves up (a stable sort, so ties keep their order).
        chips.sort(key=lambda c: -self.habits.score(c["text"]))
        if not ready:
            chips = [*self.habits.yours(typed), *chips]
            if not chips and self.onboarding:  # your MCP servers' tools, by their names and descriptions
                chips = self.onboarding.chips(typed)
            if not chips:  # nothing matched the wording: the intent model's guess, if it's sure
                chips = await self.guessed(typed)
        self.keep_model_fresh()
        seen, unique = set(), []
        for c in chips:
            if c["text"].lower() != low and c["text"] not in seen:
                seen.add(c["text"])
                unique.append(c)
        return {"chips": unique[:6], "ready": ready}

    # -- doing it ---------------------------------------------------------------------------------------
    async def run(self, text: str) -> dict:
        """Runs what's typed, if it reads as a complete one-shot action. Worked out again here, never taken from the page."""
        found = (await self.read(text))["ready"]
        if not found:
            return {"ok": False, "error": "That isn't something I can do straight away: send it to the AI instead."}
        if self.agent.busy:
            return {"ok": False, "error": "The AI is busy right now: send it as a message, or try again in a moment."}
        try:
            result, _pictures = await self.agent._execute(ToolCall(id=f"intent-{int(time.time() * 1000)}", name=found["tool"], arguments=found["args"]))
        finally:
            if not self.agent.busy:
                await self.agent._set_status("idle")
        ok = bool(result.get("ok", True)) and not result.get("error")
        if ok:
            self.habits.record(text, "ran", found["tool"])
        return {"ok": ok, "did": found["say"], "tool": found["tool"], "result": _plain(found["tool"], result)}

    def used(self, text: str, kind: str) -> None:
        """The chat box says a suggestion was taken ("chip") or a message was sent ("sent")."""
        if kind in ("chip", "sent"):
            self.habits.record(text, kind)


def _valid_when(when: str) -> bool:
    try:
        parse_when(when)
        return True
    except Exception:
        return False


def _match(what: str, names: list[str]) -> str | None:
    """The one name that what's typed means: the same, or the same without 'light'/'lights'."""
    want = re.sub(r"\s+", " ", what.strip().lower())
    if not want:
        return None
    for n in names:
        if n.lower() == want or n.lower() == re.sub(r"\s+lights?$", " light", want).strip() or n.lower().rstrip("s") == want.rstrip("s"):
            return n
    return None


def _starting(what: str, names: list[str]) -> list[str]:
    want = what.strip().lower()
    hits = [n for n in names if n.lower().startswith(want)] + [n for n in names if want and want in n.lower() and not n.lower().startswith(want)]
    return hits[:6]


def _plain(tool: str, result: dict) -> str:
    """The result in a few words, for the line under the chat box."""
    if result.get("error"):
        return str(result["error"])[:200]
    if tool == "terminal":
        return str(result.get("result") or "")[:300]
    if tool == "schedule_task":
        return "Set. The laptop needs to be on then."
    if tool == "remember":
        return f"Remembered: {result.get('remembered', '')}"[:200]
    if tool == "smart_home":
        return f"{result.get('device', '')}: {result.get('did', 'done')}".strip(": ")
    return "Done."


def build_router(intents: Intents):
    from fastapi import APIRouter
    router = APIRouter(prefix="/api/intent")

    @router.get("/suggest")
    async def suggest(text: str = ""):
        return await intents.read(text)

    @router.post("/run")
    async def run(body: dict):
        return await intents.run(str(body.get("text", "")))

    @router.post("/used")
    async def used(body: dict):
        intents.used(str(body.get("text", ""))[:300], str(body.get("kind", "")))
        return {"ok": True}

    @router.delete("/habits")
    async def forget():
        return {"forgot": intents.habits.forget()}

    @router.get("/model")
    async def model():
        """How the intent model scored on examples it never trained on."""
        m = intents.model
        return {"ready": bool(m and m.ready), **((m.report or {}) if m else {})}

    @router.post("/model")
    async def retrain():
        if not intents.model:
            return {"ready": False}
        intents.model._checked = 0
        intents.model.report = {**(intents.model.report or {}), "sources": None}
        if intents.onboarding:
            await asyncio.to_thread(intents.onboarding.scan, True)
        await asyncio.to_thread(intents.model.refresh, intents.dataset, intents.habits, intents.onboarding)
        return {"ready": intents.model.ready, **intents.model.report}

    @router.get("/mcp")
    async def mcp_learned():
        """The MCP tools the suggestions have learned, with the ways of asking they made for each."""
        ob = intents.onboarding
        if ob:
            await asyncio.to_thread(ob.scan, True)
        return {"tools": [{"name": n, **{k: t[k] for k in ("server", "phrase", "about", "asks")}} for n, t in (ob.tools.items() if ob else [])]}

    return router
