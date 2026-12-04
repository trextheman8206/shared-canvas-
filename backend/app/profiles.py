"""Agent profiles: named agents with a role/job, a personality, a model, and permissions.

Stored in data/agents.json. The active profile's persona is written at the top of the system
prompt; its model (if set) becomes the gateway selection when the agent is activated.
"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

DEFAULT_AGENTS = [
    {"id": "nova", "name": "Nova", "color": "#6d5efc",
     "role": "Computer operator — opens apps and websites, clicks through menus and settings, and "
             "finishes multi-step tasks on the PC for you.",
     "personality": "Calm, precise and upbeat. Speaks in short sentences and always says what it just did.",
     "computer": True, "memory": True, "model": None},
    {"id": "ledger", "name": "Ledger", "color": "#10b981",
     "role": "File organizer — finds, sorts, renames, moves and cleans up files in your folders.",
     "personality": "Tidy and careful with a dry sense of humour. Lists exactly which files it touched.",
     "computer": True, "memory": True, "model": None},
    {"id": "pixel", "name": "Pixel", "color": "#f59e0b",
     "role": "Creative assistant for Blender and Godot — opens projects, finds menus and tools, and "
             "explains what each step does.",
     "personality": "Enthusiastic and encouraging. Explains things simply, like a friendly tutor.",
     "computer": True, "memory": True, "model": None},
    {"id": "mail", "name": "Mail", "color": "#0891b2",
     "role": "Gmail assistant. Finds important messages, answers questions about mail, and prepares replies and Trash requests for review.",
     "personality": "Careful and concise. Names the sender, explains why a message matters, and points to the original email.",
     "computer": False, "memory": False, "model": None},
]
BUILT_IN = {a["id"] for a in DEFAULT_AGENTS}
FIELDS = {"name", "color", "role", "personality", "computer", "memory", "model", "models", "instructions", "blocked_tools", "voice", "jobs",
          "media", "voice_notes"}
MEDIA_JOBS = ("image", "video", "3d")  # downloaded picture and video models it uses (Models → Pictures, video & voice); empty = the app's pick
MODEL_JOBS = ("chat", "coding", "voice")  # an agent can have an AI for each of these, plus its main one
TOOL_GROUPS = {"web", "making", "files", "canvas", "memory", "apps", "apis", "devices", "notes"}
MAX_JOBS, JOB_LENGTH = 12, 300
LIMITS = {"role": 1500, "personality": 1500, "instructions": 6000}


class Profiles:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.removed: list[str] = []  # built-in agents the person deleted on purpose: they stay gone until brought back
        if path.exists():
            data = json.loads(path.read_text("utf-8"))
            self.agents, self.active_id = data.get("agents", []), data.get("active")
            self.removed = [str(r) for r in data.get("removed_built_in") or [] if r in BUILT_IN]
            added = False
            for built_in in DEFAULT_AGENTS:  # one missing that wasn't deleted on purpose (an old file) comes back
                if built_in["id"] not in self.removed and not any(a["id"] == built_in["id"] for a in self.agents):
                    self.agents.append(dict(built_in))
                    added = True
            self.agents = [{k: v for k, v in a.items() if k != "locked"} for a in self.agents]
            if not self.get(self.active_id) and self.agents:
                self.active_id = self.agents[0]["id"]
            if added:
                self._save()
        else:
            self.agents, self.active_id = [dict(a) for a in DEFAULT_AGENTS], DEFAULT_AGENTS[0]["id"]
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"active": self.active_id, "agents": self.agents, "removed_built_in": self.removed}, indent=2), "utf-8")

    def describe(self) -> dict:
        return {"active": self.active_id, "removed_built_in": self.removed,
                "agents": [{**a, "built_in": a["id"] in BUILT_IN} for a in self.agents]}

    @property
    def active(self) -> dict | None:
        return next((a for a in self.agents if a["id"] == self.active_id), None)

    def get(self, agent_id: str) -> dict | None:
        return next((a for a in self.agents if a["id"] == agent_id), None)

    def upsert(self, data: dict) -> dict:
        clean = {k: v for k, v in data.items() if k in FIELDS}
        clean["name"] = str(clean.get("name") or "").strip()[:40]
        if not clean["name"]:
            raise ValueError("an agent needs a name")
        for key, limit in LIMITS.items():
            clean[key] = str(clean.get(key) or "").strip()[:limit]
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(clean.get("color", ""))):
            clean["color"] = "#6d5efc"
        jobs = clean.get("jobs")  # extra jobs on top of its main one, each a line of its own
        clean["jobs"] = [j for j in (" ".join(str(x).split())[:JOB_LENGTH] for x in jobs) if j][:MAX_JOBS] if isinstance(jobs, list) else []
        blocked = clean.get("blocked_tools")
        clean["blocked_tools"] = sorted(TOOL_GROUPS & {str(g) for g in blocked}) if isinstance(blocked, list) else []
        clean["computer"], clean["memory"] = bool(clean.get("computer", True)), bool(clean.get("memory", True))
        def one_model(model):
            return ({k: model.get(k) for k in ("provider", "model", "vision", "tools")}
                    if isinstance(model, dict) and model.get("provider") and model.get("model") else None)
        clean["model"] = one_model(clean.get("model"))  # its main AI: the one it uses when there's none for the job
        if "models" in clean:  # an AI per job; any left empty uses the main one (or the app's pick when that's empty too)
            jobs = clean["models"] if isinstance(clean["models"], dict) else {}
            clean["models"] = {job: m for job in MODEL_JOBS if (m := one_model(jobs.get(job)))}
        if "media" in clean:  # a downloaded model id per kind, as the model shop names its folders
            chosen = clean["media"] if isinstance(clean["media"], dict) else {}
            clean["media"] = {kind: v for kind in MEDIA_JOBS
                              if (v := str(chosen.get(kind) or "").strip()[:200]) and re.fullmatch(r"[\w.\-]+", v)}
        if "voice_notes" in clean:  # answers come as a voice note in its voice; the thinking stays as text
            clean["voice_notes"] = bool(clean["voice_notes"])
        if "voice" in clean:  # how it sounds in calls: see agent_voice.py
            from .agent_voice import clean_voice
            clean["voice"] = clean_voice(clean["voice"])
        existing = self.get(str(data.get("id", "")))
        if existing:
            existing.update(clean)
            agent = existing
        else:
            agent = {"id": re.sub(r"[^a-z0-9]+", "-", clean["name"].lower()).strip("-")[:20] + "-" + uuid.uuid4().hex[:4],
                     **clean}
            self.agents.append(agent)
        self._save()
        return agent

    def set_picture(self, agent_id: str, version: int) -> None:
        agent = self.get(agent_id)
        if agent:
            agent["picture"] = version
            self._save()

    def delete(self, agent_id: str) -> None:
        self.delete_many([agent_id])

    def delete_many(self, agent_ids: list[str]) -> list[dict]:
        """Delete one or more agents, built-in ones included. At least one agent always stays. Returns the ones deleted."""
        ids = list(dict.fromkeys(str(i) for i in agent_ids))
        unknown = [i for i in ids if not self.get(i)]
        if unknown:
            raise ValueError(f"There's no agent {unknown[0]}.")
        if not ids:
            raise ValueError("Choose the agents to delete.")
        if len(self.agents) - len(ids) < 1:
            raise ValueError("Keep at least one agent: the chat needs someone to answer it.")
        gone = [a for a in self.agents if a["id"] in ids]
        self.agents = [a for a in self.agents if a["id"] not in ids]
        self.removed = sorted({*self.removed, *(i for i in ids if i in BUILT_IN)})
        if self.active_id in ids:
            self.active_id = self.agents[0]["id"]
        self._save()
        return gone

    def restore_built_in(self) -> list[str]:
        """Bring back the agents that came with the app, as they first were."""
        back = [a for a in DEFAULT_AGENTS if not self.get(a["id"])]
        self.agents.extend(dict(a) for a in back)
        self.removed = []
        self._save()
        return [a["id"] for a in back]

    def find(self, name_or_id: str) -> dict | None:
        """An agent by its id, or by its name, any capitals."""
        key = str(name_or_id or "").strip().lstrip("@").lower()
        return next((a for a in self.agents if a["id"] == key or a.get("name", "").lower() == key), None)

    def activate(self, agent_id: str) -> dict:
        agent = self.get(agent_id)
        if not agent:
            raise KeyError(agent_id)
        self.active_id = agent_id
        self._save()
        return agent


def addressed_agent(text: str, agents: list[dict]) -> tuple[dict | None, str]:
    """'Nova, go to Netflix…' / 'Hey @Ledger: check my Gmail' -> (that agent, the rest).
    Returns (None, text) when the message doesn't start with an agent's name."""
    names = sorted((a for a in agents if a.get("name")), key=lambda a: -len(a["name"]))  # longest first
    for a in names:
        m = re.match(rf"^\s*(?:(?:hey|hi|hello|ok(?:ay)?|yo|so|wait|sorry|please)[\s,]+){{0,2}}(?:@\s*|at\s+)?{re.escape(a['name'])}\b(?:[\s,:;!.\-—]+|$)(.*)$",
                     text, re.I | re.S)
        if m:
            return a, m.group(1).strip()
    return None, text


def persona_prompt(agent: dict | None) -> str:
    if not agent:
        return ""
    jobs = [j for j in agent.get("jobs") or [] if j]
    return (f"You are {agent['name']}.\nYour role / job: {agent.get('role') or 'general assistant'}\n"
            + ("Your other jobs:\n" + "\n".join(f"- {j}" for j in jobs) + "\n" if jobs else "") +
            f"Your personality: {agent.get('personality') or 'helpful and friendly'}\n"
            + (f"Standing instructions from the human: {agent['instructions']}\n" if agent.get("instructions") else "") +
            "Stay in character in your chat replies, but keep your actions precise and your replies short.\n\n")
