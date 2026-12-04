"""Agents for the host's users: which of the host's agents each person may use, and agents of their own.

- The host's agents: each person may use the ones the host allows them (people.People rule "agents"; None is all).
  They get the agent's name, look and manner in their chats. Not its tools, its AI or its computer access: what a
  person may use is set by their own limits, as always.
- Their own agents: made by them, used only by them, and seen only by them. Nothing on the host's screens lists,
  counts or opens them, and no host API returns them. (They're kept in a file of theirs on this laptop, like their
  chats; the app just never shows them to anyone else.)

Each person picks which agent answers them (prefs "agent": a host agent's id, "own:<id>", or "" for none).
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path

FIELDS = {"name": 40, "role": 1500, "personality": 1500, "instructions": 6000}
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
USER = re.compile(r"[A-Za-z0-9_-]{1,64}")


class UserAgents:
    def __init__(self, root: Path, people, host_agents) -> None:
        self.root, self.people, self.host_agents = root, people, host_agents  # host_agents(): the host's agent list
        self._lock = threading.Lock()

    # -- their own ---------------------------------------------------------------------------------
    def _path(self, user: str) -> Path:
        if not USER.fullmatch(user or ""):
            raise ValueError("unknown person")
        return self.root / f"{user}.json"

    def own(self, user: str) -> list[dict]:
        try:
            data = json.loads(self._path(user).read_text("utf-8"))
        except (OSError, ValueError):
            return []
        return [a for a in data if isinstance(a, dict) and a.get("id")] if isinstance(data, list) else []

    def _write(self, user: str, agents: list[dict]) -> None:
        path = self._path(user)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(agents, ensure_ascii=False), "utf-8")
        tmp.replace(path)

    def save(self, user: str, body: dict) -> dict:
        """Makes one (no id) or changes one of theirs."""
        rule = self.people.rule(user)
        with self._lock:
            agents = self.own(user)
            found = next((a for a in agents if a["id"] == body.get("id")), None) if body.get("id") else None
            if not found:
                if not rule["own_agents"]:
                    raise PermissionError("The host hasn't turned on making your own agents.")
                if len(agents) >= rule["own_max"]:
                    raise PermissionError(f"You can have {rule['own_max']} agents of your own. Delete one to make another.")
                found = {"id": uuid.uuid4().hex[:10]}
                agents.append(found)
            for key, longest in FIELDS.items():
                if key in body:
                    found[key] = str(body[key] or "").strip()[:longest]
            if "color" in body and COLOR.fullmatch(str(body["color"] or "")):
                found["color"] = body["color"]
            if not found.get("name"):
                raise ValueError("Give your agent a name.")
            found.setdefault("color", "#8b5cf6")
            self._write(user, agents)
            return dict(found)

    def delete(self, user: str, agent_id: str) -> None:
        with self._lock:
            agents = self.own(user)
            self._write(user, [a for a in agents if a["id"] != agent_id])

    # -- the host's, as far as allowed -----------------------------------------------------------------
    def allowed_host_agents(self, user: str) -> list[dict]:
        allowed = self.people.rule(user)["agents"]
        agents = [a for a in self.host_agents() if a.get("id") and a.get("name")]
        return agents if allowed is None else [a for a in agents if a["id"] in allowed]

    def listing(self, user: str, chosen: str | None) -> dict:
        """What this person sees: the host's agents they may use (name and look only), and all of their own."""
        rule = self.people.rule(user)
        host = [{"id": a["id"], "name": a["name"], "color": a.get("color") or "#64748b", "role": (a.get("role") or "")[:200]}
                for a in self.allowed_host_agents(user)]
        return {"host": host, "own": self.own(user), "chosen": self._valid(user, chosen), "can_make": rule["own_agents"],
                "max": rule["own_max"]}

    def _valid(self, user: str, chosen: str | None) -> str:
        """Their choice, if they may still use it ("" otherwise: no agent's character, just the AI)."""
        chosen = str(chosen or "")
        if chosen.startswith("own:"):
            return chosen if any(a["id"] == chosen[4:] for a in self.own(user)) else ""
        return chosen if any(a["id"] == chosen for a in self.allowed_host_agents(user)) else ""

    def persona(self, user: str, chosen: str | None) -> dict | None:
        """Who answers this person: their chosen agent, if they may use it. Only what makes the character (name, look,
        role, manner, standing instructions): the host's agent's tools and AI don't come with it."""
        chosen = self._valid(user, chosen)
        if not chosen:
            return None
        if chosen.startswith("own:"):
            found = next((a for a in self.own(user) if a["id"] == chosen[4:]), None)
        else:
            found = next((a for a in self.allowed_host_agents(user) if a["id"] == chosen), None)
        if not found:
            return None
        # The host's standing instructions to their own agent may be about the host: they stay with the host.
        keys = ("id", "name", "color", "role", "personality", "jobs") + (("instructions",) if chosen.startswith("own:") else ())
        return {k: found.get(k) for k in keys if found.get(k)}
