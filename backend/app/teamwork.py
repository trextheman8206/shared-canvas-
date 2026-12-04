"""AIs working with each other: any model (a local one, one of your AI accounts, an API one) can hand a task to any
other as a helper. The helper works by itself, with the same tools, as one of your agents (or a new agent made for the
job), and its answer goes back to whoever asked. A model can also switch which AI answers the chat from now on.

Where a helper works: in a subchat under the chat that asked (the usual), in a chat of its own, or quietly in the
background with nothing to open. You choose which AIs may be helpers with the Helpers menu by the chat box (the
`helpers` preference): several of the same AI is fine, that's two of them working at once.

A helper the asker waits for may use the computer: the asker is paused, so the two never use the mouse at the same
time. Helpers that work alongside (wait=false) don't get the computer, so any number can run at once. A helper can
ask a helper of its own, up to MAX_DEPTH deep.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import re
import time

from .chats import PHONE_HOST
from .gateway.base import model_override
from .gateway.cli import chat_account

MAX_DEPTH = 2
HELPER_STEPS = 40
LIST_CACHE = 60.0
MAX_ALONGSIDE = 6  # helpers running in the background at once, per person
SCREEN_TOOLS = {"computer", "app_hands"}  # files and notes are fine side by side: approvals still apply to files

# Who does what: for each kind of work, the AIs to try in order (the next one takes over when one runs out or fails).
ROLES = {"ui": "Look and design (UI, front end)", "code": "Code and backend", "writing": "Writing", "research": "Research"}
PICTURE_MAKERS = ("ChatGPT", "Gemini", "this computer")
OUT_OF_IT = re.compile(r"usage limit|quota|rate.?limit|out of (?:messages|credits)|credits? (?:are )?(?:used up|left)|"
                       r"RESOURCE_EXHAUSTED|429|isn't signed in|not signed in|couldn't start|stopped:|used today's", re.I)


def clean_roles(value) -> dict:
    """{role: [{"provider","model"}, ...] (up to 3, in order), "images": ["ChatGPT", "Gemini", "this computer"] (in order)}."""
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    for role in ROLES:
        picks = clean_helpers(value.get(role))[:3]
        if picks:
            out[role] = picks
    images = [m for m in (value.get("images") or []) if m in PICTURE_MAKERS] if isinstance(value.get("images"), list) else []
    if images:
        out["images"] = list(dict.fromkeys(images))
    return out

TEAM_TOOL = {
    "name": "team_up",
    "description": (
        "Work with the person's other AIs. delegate: hand a task to another AI as your helper (a subagent). It could be a local "
        "model on this laptop, one of their AI accounts (Claude, ChatGPT, Gemini) or an API model. It works by itself with the "
        "same tools you have, playing one of their agents, and you get its answer back. Give it everything it needs in `task`: "
        "it can't see this chat. Pick `agent` for who it plays, or `new_agent` to make a new agent for the job (it's kept in "
        "their agent list). `where`: subchat (they can open it and watch, the usual), chat (a chat of its own), or background "
        "(quietly, nothing to open). `wait`: true waits for its answer (it may use their computer then); false lets it work "
        "alongside you while you carry on, and its answer is posted in this chat when it's done: start several helpers at once "
        "this way. switch: from now on a different AI answers this chat. list: the AIs, the helpers they picked, and agents."),
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "delegate", "switch"]},
        "ai": {"type": "string", "description": "Which AI, as list shows it, e.g. 'Claude: Main · Opus', 'ChatGPT', 'local'. "
                                                "Leave empty to use the helpers they picked (or the AI answering now)"},
        "task": {"type": "string", "description": "delegate: the whole task, with every detail it needs"},
        "agent": {"type": "string", "description": "delegate: the name of one of their agents for the helper to play"},
        "new_agent": {"type": "object", "description": "delegate: make a new agent for this job",
                      "properties": {"name": {"type": "string"}, "role": {"type": "string"}, "personality": {"type": "string"}}},
        "where": {"type": "string", "enum": ["subchat", "chat", "background"]},
        "wait": {"type": "boolean", "description": "delegate: true (the usual) waits for its answer; false works alongside you"},
        "role": {"type": "string", "enum": list(ROLES), "description": "delegate: the kind of work. With no `ai`, the AI they picked "
                 "for it does it, and if that one runs out or fails, the next one they picked takes over"},
    }, "required": ["action"]},
}
TEAMWORK_GUIDE = (
    "\n\nWorking as a team: they've picked which AI does which kind of work ({roles}). For a bigger job, split it into parts "
    "and hand each part with team_up (action delegate, the matching `role`, wait false) so the AIs work at the same time: "
    "for an app, the look (ui) and the backend (code) separately, pictures with make_image. Give each the same project folder "
    "for its files and say exactly which files are its own. When their answers are in, check the pieces fit together, fix "
    "what doesn't, and tell them who did what.")
TEAM_WORDS = re.compile(r"\b(sub-?agents?|helpers?|delegate|team ?up|another (?:ai|model)|other (?:ais?|models?)|local (?:ai|model)s?|"
                        r"switch (?:to|over)|summon|claude|chatgpt|gpt|gemini|opus|sonnet|haiku|codex|new agent|make an agent|"
                        r"create an agent|agents?|in parallel|at the same time|background|together|team ?work|app|website|game|"
                        r"project|ui|front ?end|back ?end)\b", re.I)

AI_APP_TOOL = {
    "name": "ask_ai_app",
    "description": (
        "Only for the host. Ask the real ChatGPT, Claude or Gemini app on this laptop, the way the person would by hand, and "
        "get its answer back. Use it when a task needs something only that app does (Gemini's or ChatGPT's video and picture "
        "makers, their own projects, memory or connected apps) or when they ask you to. It works their screen, so computer "
        "control must be on, and the usual approvals apply. Give the whole prompt; the app can't see this chat."),
    "parameters": {"type": "object", "properties": {
        "app": {"type": "string", "enum": ["ChatGPT", "Claude", "Gemini"]},
        "prompt": {"type": "string", "description": "Exactly what to send it"},
        "wait_minutes": {"type": "integer", "description": "How long its answer may take: 1-15 (videos take longer). Default 3"},
    }, "required": ["app", "prompt"]},
}
AI_APP_WORDS = re.compile(r"\b(chatgpt|chat gpt|claude|gemini|veo|sora|nano banana)\b.{0,40}\b(app|website|site|desktop|video|real)\b|"
                          r"\b(in|on|with|use|using|through)\s+(the\s+)?(chatgpt|claude|gemini)( app)?\b", re.I)
APP_GUIDE = {
    "ChatGPT": "Open the ChatGPT desktop app (open_app ChatGPT). If it isn't installed, open https://chatgpt.com in the web browser.",
    "Claude": "Open the Claude desktop app (open_app Claude). If it isn't installed, open https://claude.ai in the web browser.",
    "Gemini": "Open https://gemini.google.com in the web browser (Gemini has no desktop app).",
}


async def ask_ai_app(agent, args: dict) -> dict:
    """Hands the real app's steps to a helper that uses the computer while the asking turn waits."""
    if agent._actor_context.get() not in (None,) or agent.mode == "off":
        return {"ok": False, "error": "Only the host can do this, at the laptop, with computer control on."}
    app = str(args.get("app") or "")
    prompt = str(args.get("prompt") or "").strip()
    if app not in APP_GUIDE or not prompt:
        return {"ok": False, "error": "Say which app (ChatGPT, Claude or Gemini) and the prompt."}
    minutes = max(1, min(15, int(args.get("wait_minutes") or 3)))
    task = (f"Use the computer to ask the real {app} app this, then bring back its answer.\n"
            f"1. {APP_GUIDE[app]} Start with a screenshot. If it asks them to sign in, stop and say so: don't type any password.\n"
            "2. Start a new chat in it, click its message box, type the prompt below exactly, and send it.\n"
            f"3. Wait for the whole answer, up to {minutes} minutes: look again every 20-30 seconds until it stops writing. "
            "If it makes a picture or video, wait until it's finished and say where it is shown and how to download it.\n"
            "4. Read the answer from the screen (scroll if it's long; its Copy button and the clipboard work too) and reply with it "
            "word for word. Don't add your own opinion.\n"
            f"The prompt:\n<prompt>\n{prompt}\n</prompt>")
    choice = None
    override = model_override.get()
    sel = agent.gateway.selection
    if override:
        choice = {"provider": override[0], "model": override[1]}
    elif sel.get("kind") == "model":
        choice = {"provider": sel["provider"], "model": sel["model"]}
    team: Team | None = getattr(agent, "team", None)
    if not choice or not team:
        return {"ok": False, "error": "Pick a model (one that can see the screen) in the Model list first."}
    choice["label"] = await team.label_of(choice["provider"], choice["model"])
    return await delegate(agent, choice, acting_as.get() or agent.profile, task, where="subchat", wait=True, screen=True)


# Who the turn is playing: a helper plays the agent it was given, not the one active in the app.
acting_as: contextvars.ContextVar[dict | None] = contextvars.ContextVar("acting_as", default=None)
depth: contextvars.ContextVar[int] = contextvars.ContextVar("helper_depth", default=0)
alongside: contextvars.ContextVar[bool] = contextvars.ContextVar("helper_alongside", default=False)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def clean_helpers(value) -> list[dict]:
    """The Helpers menu's choice: [{"provider", "model"}], repeats allowed (two Geminis), at most 6. Empty: the AI decides."""
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:MAX_ALONGSIDE]:
        if isinstance(item, dict) and isinstance(item.get("provider"), str) and isinstance(item.get("model"), str):
            out.append({"provider": item["provider"][:80], "model": item["model"][:300],
                        **({"role": item["role"]} if item.get("role") in ROLES or item.get("role") == "images" else {})})
    return out


class Team:
    """Set up by main: knows the models (discover), the agents (profiles), and how to pin a model (choose)."""

    def __init__(self, discover, profiles, choose, notify_agents) -> None:
        self.discover, self.profiles, self.choose, self.notify_agents = discover, profiles, choose, notify_agents
        self._listed: tuple[float, list[dict]] = (0.0, [])
        self.running: dict[str, set[asyncio.Task]] = {}  # helpers working alongside, by person

    async def choices(self) -> list[dict]:
        """Every model that can answer right now: {"provider", "model", "label", "local", "account"}."""
        if time.monotonic() - self._listed[0] < LIST_CACHE and self._listed[1]:
            return self._listed[1]
        found = []
        for group in await self.discover():
            if not group.get("reachable", True):
                continue
            glabel = group.get("label") or group["provider"]
            for m in group.get("models") or []:
                if m.get("untrusted") or not m.get("id"):
                    continue  # someone else's device doesn't do your work
                name = str(m.get("label") or m["id"])
                found.append({"provider": group["provider"], "model": m["id"], "label": name if name.startswith(glabel) else f"{glabel} · {name}",
                              "local": group.get("kind") == "local", "account": bool(group.get("account")),
                              "loaded": bool(m.get("loaded"))})
        self._listed = (time.monotonic(), found)
        return found

    def labels(self) -> dict:
        """(provider, model) -> label, from the last listing (no waiting: it's for the prompt)."""
        return {(o["provider"], o["model"]): o["label"] for o in self._listed[1]}

    async def label_of(self, provider: str, model: str) -> str:
        return next((o["label"] for o in await self.choices() if o["provider"] == provider and o["model"] == model), f"{provider} · {model}")

    async def find(self, wanted: str, among: list[dict] | None = None) -> dict | None:
        """'Claude: Main · Opus', 'opus', 'chatgpt', 'local', 'ornith'... the best match, or None."""
        options = among if among is not None else await self.choices()
        words = _words(wanted)
        if not words or not options:
            return None
        if words == ["local"] or words in (["local", "ai"], ["local", "model"]):
            local = [o for o in options if o.get("local")]
            return next((o for o in local if o.get("loaded")), local[0] if local else None)
        scored = []
        for o in options:
            label = set(_words(o["label"] + " " + o["model"] + " " + o["provider"] + (" local" if o.get("local") else "")))
            hits = sum(1 for w in words if w in label or any(part.startswith(w) for part in label))
            if hits:
                scored.append((hits / len(words), o.get("account", False), o.get("loaded", False), o))
        scored.sort(key=lambda s: (s[0], s[1], s[2]), reverse=True)
        return scored[0][3] if scored and scored[0][0] >= 0.5 else None

    async def picked(self, prefs: dict) -> list[dict]:
        """The helpers they picked in the Helpers menu, with labels."""
        return [{**h, "label": await self.label_of(h["provider"], h["model"])} for h in clean_helpers(prefs.get("helpers"))]

    async def describe(self, prefs: dict) -> dict:
        options = await self.choices()
        mine = await self.picked(prefs)
        return {"ok": True, "ais": [o["label"] for o in options][:60],
                "helpers_they_picked": [h["label"] for h in mine] or "none: you choose",
                "agents": [{"name": a["name"], "role": (a.get("role") or "")[:120]} for a in self.profiles.agents]}

    def agent_for(self, args: dict, fallback: dict | None) -> tuple[dict | None, str]:
        """The agent the helper plays, making a new one when asked. Returns (agent, note for the reply)."""
        new = args.get("new_agent")
        if isinstance(new, dict) and str(new.get("name") or "").strip():
            existing = self.profiles.find(str(new["name"]))
            if existing:
                return existing, f"used the existing agent {existing['name']}"
            made = self.profiles.upsert({"name": new["name"], "role": new.get("role") or "", "personality": new.get("personality") or "",
                                         "computer": True, "memory": True})
            return made, f"made a new agent, {made['name']}"
        if args.get("agent"):
            found = self.profiles.find(str(args["agent"]))
            if not found:
                return None, f"there's no agent called {args['agent']}"
            return found, ""
        return fallback, ""


def teamwork_note(prefs: dict, labels: dict | None = None) -> str:
    """For the AI answering: who they picked for which kind of work, so it can split a bigger job between them."""
    roles = clean_roles(prefs.get("roles"))
    for helper in clean_helpers(prefs.get("helpers")):  # helpers set up with a role count first for that job
        if helper.get("role") in ROLES:
            roles[helper["role"]] = [helper, *[h for h in roles.get(helper["role"], []) if h != helper]]
    if not roles or depth.get():
        return ""
    said = [f"{ROLES[r]}: " + " then ".join((labels or {}).get((h["provider"], h["model"]), h["model"]) for h in roles[r]) for r in ROLES if r in roles]
    if roles.get("images"):
        said.append("pictures: " + " then ".join(roles["images"]) + " (make_image does this by itself)")
    return TEAMWORK_GUIDE.format(roles="; ".join(said))


def _prefs(agent, actor: str | None) -> dict:
    return agent.prefs.get(actor) if getattr(agent, "prefs", None) else {}


async def run_tool(agent, args: dict) -> dict:
    """team_up, for whichever model is answering."""
    team: Team | None = getattr(agent, "team", None)
    if not team:
        return {"ok": False, "error": "Working with other AIs isn't set up here."}
    actor = agent._actor_context.get()
    prefs = _prefs(agent, actor)
    action = str(args.get("action") or "")
    user = actor if actor and actor != PHONE_HOST else None
    among = None  # a user's helpers: only the host's AI sign-ins the host lets them use, and only as many as allowed
    if user:
        from .gateway import cli
        limit = team.people.rule(user)["helpers"] if getattr(team, "people", None) else 0
        if action != "list" and limit <= 0:
            return {"ok": False, "error": "The host hasn't given you helpers. Do this yourself."}
        among = [{"provider": m["provider"], "model": m["model"], "label": m["label"], "local": False, "account": True, "loaded": False}
                 for m in (cli.ALLOWANCES.usable(user) if cli.ALLOWANCES else [])]
        if action == "list":
            return {"ok": True, "ais": [o["label"] for o in among], "helpers_allowed": limit}
        busy = len([t for t in team.running.get(user, set()) if not t.done()])
        if action == "delegate" and busy + 1 > limit:  # the new one counts too
            return {"ok": False, "error": f"You can have {limit} helper{'s' if limit != 1 else ''} at a time, and that's how many are working."}
        if not among:
            return {"ok": False, "error": "The host hasn't given you any AI to use as a helper."}
    if action == "list":
        return await team.describe(prefs)
    wanted = str(args.get("ai") or "").strip()
    mine = await team.picked(prefs)
    if among is not None:
        mine = [h for h in mine if any(o["provider"] == h["provider"] and o["model"] == h["model"] for o in among)] or among[:1]
    if action == "switch":
        choice = await team.find(wanted, among) if wanted else None
        if not choice:
            return {"ok": False, "error": f"No AI matches {wanted!r}." if wanted else "Say which AI to switch to.", "ais": (await team.describe(prefs))["ais"]}
        if actor:
            agent.prefs.update(actor, {"model": {"provider": choice["provider"], "model": choice["model"]}})
        else:
            try:
                await team.choose(choice["provider"], choice["model"])
            except (ValueError, KeyError) as e:
                return {"ok": False, "error": str(e)}
        return {"ok": True, "switched_to": choice["label"], "note": "It answers from their next message on. Tell them."}
    if action != "delegate":
        return {"ok": False, "error": "action is list, delegate or switch"}
    task = str(args.get("task") or "").strip()
    if not task:
        return {"ok": False, "error": "Say what the helper should do, with every detail it needs."}
    if depth.get() >= MAX_DEPTH:
        return {"ok": False, "error": "A helper's helper can't ask for another one: do this part yourself."}
    fallbacks: list[dict] = []
    role = str(args.get("role") or "")
    # A helper they set up for this job (Helpers menu: AI, version and role) comes first, then who does what.
    picked_for_role = [h for h in mine if h.get("role") == role] + \
        [{**h, "label": await team.label_of(h["provider"], h["model"])} for h in clean_roles(prefs.get("roles")).get(role, [])]
    if among is not None:  # a user: only what the host allows them
        picked_for_role = [h for h in picked_for_role if any(o["provider"] == h["provider"] and o["model"] == h["model"] for o in among)]
    if role and not wanted and picked_for_role:  # who does what: the first that's ready, the rest take over if it runs out
        ready = [h for h in picked_for_role if _ready(agent, h)] or picked_for_role
        choice, fallbacks = ready[0], [h for h in picked_for_role if h is not ready[0]]
    elif mine:  # they chose their helpers: only those, in turn
        choice = await team.find(wanted, mine) if wanted else None
        if wanted and not choice:
            return {"ok": False, "error": f"They picked these helpers, and {wanted!r} isn't one: " + ", ".join(h["label"] for h in mine)}
        if not choice:
            busy = len([t for t in team.running.get(actor or "host", set()) if not t.done()])
            choice = mine[busy % len(mine)]
    else:
        choice = await team.find(wanted, among) if wanted else None
        if wanted and not choice:
            return {"ok": False, "error": f"No AI matches {wanted!r}.", "ais": (await team.describe(prefs))["ais"]}
    persona, note = team.agent_for(args, acting_as.get() or agent.profile)
    if persona is None:
        return {"ok": False, "error": note, "agents": [a["name"] for a in team.profiles.agents]}
    if note.startswith("made"):
        await team.notify_agents()
    if not choice:  # the same AI as now, as a helper of its own
        override = model_override.get()
        sel = agent.gateway.selection
        chosen = prefs.get("model") if actor else None
        provider, model = (override if override else (chosen["provider"], chosen["model"]) if chosen
                           else (sel.get("provider"), sel.get("model")) if sel.get("kind") == "model" else (None, None))
        if not provider:
            return {"ok": False, "error": "Say which AI the helper should be (action list shows them)."}
        choice = {"provider": provider, "model": model, "label": await team.label_of(provider, model)}
    where = args.get("where") if args.get("where") in ("subchat", "chat", "background") else "subchat"
    wait = args.get("wait") is not False
    if not wait:
        running = team.running.setdefault(actor or "host", set())
        running -= {t for t in running if t.done()}
        if len(running) >= MAX_ALONGSIDE:
            return {"ok": False, "error": f"{MAX_ALONGSIDE} helpers are already working alongside you. Wait for one to finish."}
    return await delegate(agent, choice, persona, task, note, where=where, wait=wait, fallbacks=fallbacks)


def _ready(agent, choice: dict) -> bool:
    """Can this AI take work right now? Not when its provider is down, or its plan says it's out for now."""
    provider = agent.gateway.providers.get(choice.get("provider", ""))
    if not provider or not provider.available()[0]:
        return False
    from .gateway import cli
    account = getattr(provider, "cfg", {}).get("account")
    if account and cli.ACCOUNTS:
        cached = cli.ACCOUNTS._usage.get(account)
        if cached and cached[1].get("limited"):
            return False
    return True


async def delegate(agent, choice: dict, persona: dict | None, task: str, note: str = "", *, where: str = "subchat",
                   wait: bool = True, screen: bool = False, fallbacks: list[dict] | None = None) -> dict:
    actor = agent._actor_context.get()
    caller_turn = agent._turn_context.get() or {}
    caller = (acting_as.get() or agent.profile or {}).get("name") or "the AI"
    book = agent.chats.book(actor)
    parent = caller_turn.get("chat_id") or book.index["active"]
    who = (persona or {}).get("name") or "Helper"
    title = f"{who} · {choice['label'].split(' · ')[-1]}: {task[:40]}"
    bound = {"provider": choice["provider"], "model": choice["model"], **({"agent": persona["id"]} if persona else {})}
    chat = None
    if where == "background":
        history: list[dict] = []
    else:
        chat = book.new(title, parent=parent if where == "subchat" else None, ai=bound, activate=False, blank=True)
        chat["working"] = True
        history = book.messages(chat["id"])
    history.append({"role": "user", "content": task, "ts": time.time(), "display": f"From {caller}: {task}"})
    if chat:
        book.save(chat["id"])
        if agent.on_files_changed:
            await agent.on_files_changed(actor, chats_only=True)
    await agent._telemetry("helper", f"{caller} asked {who} ({choice['label']}) to help" + (f" in “{title}”" if chat else " in the background"))
    started = time.monotonic()
    doer = dict(choice)  # who actually finished it: the next one they picked takes over when one runs out or can't start

    async def finish() -> str:
        try:
            line = [choice, *(fallbacks or [])]
            for i, who_now in enumerate(line):
                doer.update(who_now)
                reply = await _work(agent, chat["id"] if chat else None, history, who_now, persona, task, caller, caller_turn, not wait, screen)
                failed = reply.startswith("The helper couldn't carry on") and OUT_OF_IT.search(reply)
                if not failed or i == len(line) - 1:
                    return reply
                handover = f"{who_now['label']} couldn't do it ({reply.split(':', 1)[-1].strip()[:160]}), so {line[i + 1]['label']} takes over."
                history.append({"role": "assistant", "content": handover, "ts": time.time()})
                await agent._telemetry("helper", handover)
                if chat:
                    message = {"type": "chat", "role": "notice", "text": handover, "chat_id": chat["id"]}
                    if actor:
                        message["actor_id"] = actor
                    await agent.hub.broadcast(message)
            return "Nobody could do it."
        finally:
            if chat:
                chat.pop("working", None)
                book.save(chat["id"])
                if agent.on_files_changed:
                    await agent.on_files_changed(actor, chats_only=True)

    where_said = {"subchat": "the subchat", "chat": "its own chat", "background": "the background"}[where]
    if not wait:
        async def report() -> None:
            answer = await finish()
            text = f"{who} ({doer['label']}) finished “{task[:80]}”:\n\n{answer}"
            parent_history = book.messages(parent)
            parent_history.append({"role": "assistant", "content": text, "ts": time.time(), "meta": agent._meta(doer["provider"], doer["model"])})
            book.save(parent)
            message = {"type": "chat", "role": "assistant", "text": text, "chat_id": parent, "meta": agent._meta(doer["provider"], doer["model"])}
            if actor:
                message["actor_id"] = actor
            await agent.hub.broadcast(message)
        # A task of its own, started from a clean context: the asking turn's model and helper depth don't leak in.
        ctx = contextvars.copy_context()
        task_obj = asyncio.get_running_loop().create_task(report(), context=ctx)
        agent.team.running.setdefault(actor or "host", set()).add(task_obj)
        return {"ok": True, "started": True, "helper": who, "ai": choice["label"], "where": where_said,
                **({"subchat": title} if chat else {}), **({"note": note} if note else {}),
                "tell_them": f"{who} is working alongside you in {where_said}; its answer is posted in this chat when it's done."}
    waiting = asyncio.create_task(finish())
    agent.team.running.setdefault(actor or "host", set()).add(waiting)  # counts against a user's helper limit too
    reply = await waiting
    return {"ok": True, "helper": who, "ai": doer["label"], "where": where_said, **({"subchat": title} if chat else {}),
            "seconds": round(time.monotonic() - started), "answer": reply[:12000], **({"note": note} if note else {}),
            **({"tell_them": f"Their helper's whole work is in {where_said}."} if chat else {})}


async def _work(agent, chat_id: str | None, history: list[dict], choice: dict, persona: dict | None, task: str, caller: str,
                caller_turn: dict, beside: bool, screen: bool = False) -> str:
    """The helper's own loop, in a task of its own so its model, agent and chat stay its own."""
    actor = agent._actor_context.get()
    # Set for this helper only, and put back afterwards: the next AI taking over starts from the same place.
    tokens = [model_override.set((choice["provider"], choice["model"])),
              chat_account.set({"provider": choice["provider"], "model": choice["model"], "label": choice["label"]}),
              acting_as.set(persona), depth.set(depth.get() + 1), alongside.set(beside)]
    turn = {"chat_id": chat_id, "history": history, "thinking": [], "attachments": [], "opts": {}, "attached": [],
            "thinking_level": caller_turn.get("thinking_level", "medium"), "continuing": False, "asked_text": task,
            "my_devices": caller_turn.get("my_devices") or [], "about_apps": caller_turn.get("about_apps") or [],
            "tool_note": (f"\n\nYou're a helper: {caller} handed you this task. Nobody is watching live, so don't ask "
                          "questions: do it yourself with your tools, then reply with what you did and found. Your reply goes "
                          f"back to {caller}." + (" You're working alongside them, so you can't use the computer's screen." if beside else ""))}
    agent._turn_context.set(turn)
    if chat_id:
        agent._start_stream(turn)
    saved_request = agent.current_request
    saved_screen = agent._turn_uses_computer
    if not actor and not beside:  # a helper alongside leaves the main turn's request alone
        agent.current_request = task
    if screen and not actor and not beside:  # the asking turn waits, so this helper may use the screen
        agent._turn_uses_computer = True
    workspace = agent.canvas_for(actor) if actor and getattr(agent, "canvas_for", None) else None
    own_mcp = await agent.user_mcp.manager(actor) if actor and getattr(agent, "user_mcp", None) else None
    transcript: list[dict] = [{"role": "user", "content": task}]

    async def say(text: str, meta: dict) -> None:
        if chat_id:
            await agent._broadcast_chat("assistant", text, meta=meta)

    try:
        tier = agent.gateway.classify(task)
        for _ in range(HELPER_STEPS):
            if actor:
                tools = agent._user_tools(actor, workspace, task, turn, [])
                system = agent._user_prompt(actor, workspace, turn)
            else:
                tools = agent._tools()
                system = agent._system_prompt()
                from .agent import FILES_TOOL
                if agent.mode != "off" and not any(t["name"] == "files" for t in tools):
                    tools = [*tools, FILES_TOOL]  # a project's helpers share its folder; approvals still apply
            tools = [t for t in tools if (t["name"] != "team_up" or depth.get() < MAX_DEPTH) and not (beside and t["name"] in SCREEN_TOOLS)]
            messages = [{"role": "system", "content": system}, *transcript]
            result = await agent.gateway.complete(tier, messages, tools, agent._telemetry)
            if chat_id:
                await agent._note_thinking(result)
            meta = agent._meta(result.provider, result.model)
            if not result.tool_calls:
                reply = result.content.strip() or "Done."
                history.append({"role": "assistant", "content": reply})
                await say(reply, meta)
                return reply
            transcript.append({"role": "assistant", "content": result.content, "tool_calls": result.tool_calls})
            from .agent import describe_tool
            steps = []
            for call in result.tool_calls:
                images = None
                if beside and call.name in SCREEN_TOOLS:
                    outcome = {"ok": False, "error": "You're working alongside the main AI, so the screen isn't yours to use."}
                elif actor:
                    outcome = await agent._execute_user(call, actor, own_mcp)
                elif call.name == "computer":
                    outcome, images = await agent._execute_computer(call.arguments)
                else:
                    outcome, images = await agent._execute(call)
                message = {"role": "tool", "tool_call_id": call.id, "name": call.name, "content": json.dumps(outcome)}
                if images:
                    message["images"] = images
                transcript.append(message)
                steps.append(("✓ " if outcome.get("ok", True) else "✗ ") + describe_tool(call.name, call.arguments))
            said = (result.content or "").strip()
            line = (said + "\n" if said else "") + "\n".join(steps)
            history.append({"role": "assistant", "content": line, "meta": meta, "ts": time.time()})
            await say(line, meta)
        reply = f"I stopped after {HELPER_STEPS} steps without finishing."
        history.append({"role": "assistant", "content": reply})
        await say(reply, agent._meta(choice["provider"], choice["model"]))
        return reply
    except Exception as e:  # the helper failing is an answer too: the caller decides what to do next
        reply = f"The helper couldn't carry on: {e}"
        history.append({"role": "assistant", "content": reply})
        if chat_id:
            await agent._broadcast_chat("system", reply)
        return reply
    finally:
        if not actor and not beside:  # a helper alongside leaves the main turn's request alone
            agent.current_request = saved_request
            agent._turn_uses_computer = saved_screen
        transcript.clear()
        for var, token in reversed(list(zip((model_override, chat_account, acting_as, depth, alongside), tokens))):
            var.reset(token)
