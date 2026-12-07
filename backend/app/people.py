"""People working together on the host's server, as far as the host allows:

- how many helper AIs (subagents) each person may have going at once (0 until the host raises it),
- giving some of today's credits on one of the host's AI sign-ins to someone else,
- teams: a join code, a shared pot of credits that members put into and draw from when theirs run out, and tools
  (HTML tools, APIs) a member chooses to share with the team,
- the tool store: anyone may offer an HTML tool, an API or an MCP server; it shows for everyone once the host approves
  it, and adding it puts a copy in your own app. Nothing anyone adds reaches anyone else's app any other way.

Credits are the AI-sign-in credits of gateway/cli.py's Allowances. Kept in data/people.json and data/store.json.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
import uuid
from pathlib import Path

MAX_TEAMS_PER_PERSON = 5
MAX_TEAM_SIZE = 20
MAX_STORE_PER_PERSON = 20
USER = re.compile(r"[A-Za-z0-9_-]{1,64}")
EVERYONE = "*"  # the rule for everyone the host hasn't set something for one by one
OWN_AGENTS = 5  # agents of their own each person may make, unless the host says otherwise


def _day() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


class People:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        self.rules: dict = data.get("rules") or {}   # user -> {"helpers", "can_give", "give_max", "can_team"}
        self.teams: dict = data.get("teams") or {}   # id -> {"name", "code", "owner", "members", "pot", "shared"}
        self.given: dict = data.get("given") or {}   # user -> {"day", "amount"}: given away today

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"rules": self.rules, "teams": self.teams, "given": self.given}), "utf-8")
        tmp.replace(self.path)

    # -- what the host allows each person ----------------------------------------------------------
    def rule(self, user: str) -> dict:
        """What the host allows this person; anything not set for them follows the rule for everyone ("*").
        agents: which of the host's agents they may use (None: all of them, []: none).
        own_agents / own_max: whether they may make agents of their own, and how many (theirs only: the host never sees them)."""
        everyone = self.rules.get(EVERYONE) or {}
        r = {**everyone, **(self.rules.get(user) or {})}
        agents = r.get("agents")
        return {"helpers": int(r.get("helpers") or 0), "can_give": bool(r.get("can_give")), "give_max": int(r.get("give_max") or 0),
                "can_team": bool(r.get("can_team")),
                "chat_only": user != EVERYONE and (self.rules.get(user) or {}).get("chat_only") is True,
                "agents": [str(a) for a in agents][:100] if isinstance(agents, list) else None,
                "own_agents": r.get("own_agents", True) is not False, "own_max": int(r.get("own_max", OWN_AGENTS) or 0)}

    def set_rule(self, user: str, change: dict) -> dict:
        if not (user == EVERYONE or USER.fullmatch(user or "")):
            raise ValueError("unknown person")
        if "chat_only" in change and (user == EVERYONE or type(change["chat_only"]) is not bool):
            raise ValueError("Chat Only must be on or off for one specific person")
        with self._lock:
            mine = dict(self.rules.get(user) or {})
            if "agents" in change:  # None: all of the host's agents; a list: only those
                mine["agents"] = [str(a)[:40] for a in change["agents"]][:100] if isinstance(change["agents"], list) else None
            if "own_agents" in change:
                mine["own_agents"] = bool(change["own_agents"])
            if "own_max" in change:
                mine["own_max"] = max(0, min(50, int(change["own_max"] or 0)))
            if "helpers" in change:
                mine["helpers"] = max(0, min(6, int(change["helpers"] or 0)))
            if "can_give" in change:
                mine["can_give"] = bool(change["can_give"])
            if "give_max" in change:
                mine["give_max"] = max(0, min(100_000_000, int(change["give_max"] or 0)))
            if "can_team" in change:
                mine["can_team"] = bool(change["can_team"])
            if "chat_only" in change:
                mine["chat_only"] = change["chat_only"]
            self.rules[user] = mine  # only what was set for them: the rest keeps following Everyone's rule
            self._save()
            return self.rule(user)

    # -- giving credits ---------------------------------------------------------------------------
    def give(self, allowances, giver: str, receiver: str, account: str, amount: int) -> dict:
        """Hands `amount` of today's credits on one AI sign-in from giver to receiver (counted as used by the giver)."""
        amount = int(amount)
        r = self.rule(giver)
        if not r["can_give"]:
            raise PermissionError("The host hasn't turned on giving credits for you.")
        if giver == receiver:
            raise ValueError("Pick someone else.")
        if amount <= 0:
            raise ValueError("Give at least 1 credit.")
        with self._lock:
            g = self.given.get(giver) or {}
            today = g.get("amount", 0) if g.get("day") == _day() else 0
            if r["give_max"] and today + amount > r["give_max"]:
                raise ValueError(f"You can give up to {r['give_max']:,} credits a day ({r['give_max'] - today:,} left today).")
            left = allowances.left(giver, account)
            if left is None:
                raise ValueError("You don't have a daily amount on that one to give from.")
            if amount > left:
                raise ValueError(f"You only have {left:,} credits left on it today.")
            allowances.charge(giver, account, "given", amount)
            allowances.add_bonus(receiver, account, amount)
            self.given[giver] = {"day": _day(), "amount": today + amount}
            self._save()
        return {"ok": True, "given": amount}

    # -- teams ------------------------------------------------------------------------------------
    def teams_of(self, user: str) -> list[dict]:
        return [{"id": k, **t} for k, t in self.teams.items() if user in t["members"]]

    def make_team(self, user: str, name: str) -> dict:
        if not self.rule(user)["can_team"]:
            raise PermissionError("The host hasn't turned on teams for you.")
        name = re.sub(r"\s+", " ", str(name or "")).strip()[:40]
        if not name:
            raise ValueError("Give the team a name.")
        with self._lock:
            if len(self.teams_of(user)) >= MAX_TEAMS_PER_PERSON:
                raise ValueError(f"You can be in up to {MAX_TEAMS_PER_PERSON} teams.")
            team_id = uuid.uuid4().hex[:10]
            self.teams[team_id] = {"name": name, "code": secrets.token_hex(3).upper(), "owner": user, "starter": user, "members": [user],
                                   "pot": {}, "pot_day": _day(), "shared": {}}
            self._save()
            return {"id": team_id, **self.teams[team_id]}

    def join(self, user: str, code: str) -> dict:
        if not self.rule(user)["can_team"]:
            raise PermissionError("The host hasn't turned on teams for you.")
        code = str(code or "").strip().upper()
        with self._lock:
            team_id, team = next(((k, t) for k, t in self.teams.items() if t["code"] == code), (None, None))
            if not team:
                raise KeyError("No team has that code.")
            if user not in team["members"]:
                if len(team["members"]) >= MAX_TEAM_SIZE:
                    raise ValueError("That team is full.")
                if len(self.teams_of(user)) >= MAX_TEAMS_PER_PERSON:
                    raise ValueError(f"You can be in up to {MAX_TEAMS_PER_PERSON} teams.")
                team["members"].append(user)
                self._save()
            return {"id": team_id, **team}

    def leave(self, user: str, team_id: str) -> dict:
        """Gets off the project. Returns {"starter", "shared"}: what they'd shared with it, for the caller to copy into the
        starter's app, so their work stays with whoever started the project."""
        with self._lock:
            team = self.teams.get(team_id)
            if not team or user not in team["members"]:
                raise KeyError(team_id)
            starter = team.get("starter") or team["owner"]
            team["members"].remove(user)
            shared = team["shared"].pop(user, None) or {"html": [], "api": []}
            team.get("caps", {}).pop(user, None)
            if not team["members"]:
                del self.teams[team_id]
            elif team["owner"] == user:
                team["owner"] = team["members"][0]
            self._save()
            return {"starter": starter if starter != user else None, "shared": shared}

    def set_cap(self, user: str, team_id: str, cap: int) -> dict:
        """The most of their own credits a member will put into this project a day (0: no cap of their own)."""
        with self._lock:
            team = self.teams.get(team_id)
            if not team or user not in team["members"]:
                raise KeyError(team_id)
            team.setdefault("caps", {})[user] = max(0, min(100_000_000, int(cap or 0)))
            self._save()
            return {"id": team_id, **team}

    def _put_today(self, team: dict, user: str) -> int:
        p = team.get("put", {}).get(user) or {}
        return int(p.get("amount") or 0) if p.get("day") == _day() else 0

    def remove_team(self, team_id: str) -> None:
        with self._lock:
            self.teams.pop(team_id, None)
            self._save()

    def _pot(self, team: dict) -> dict:
        if team.get("pot_day") != _day():  # what's put in is for today, like the credits it came from
            team["pot"], team["pot_day"] = {}, _day()
        return team["pot"]

    def put(self, allowances, user: str, team_id: str, account: str, amount: int) -> dict:
        """A member moves some of today's credits on one AI sign-in into the team's pot."""
        amount = int(amount)
        with self._lock:
            team = self.teams.get(team_id)
            if not team or user not in team["members"]:
                raise KeyError(team_id)
            if amount <= 0:
                raise ValueError("Put in at least 1 credit.")
            cap = int(team.get("caps", {}).get(user) or 0)
            already = self._put_today(team, user)
            if cap and already + amount > cap:
                raise ValueError(f"You set this project to take at most {cap:,} of your credits a day ({max(0, cap - already):,} left today).")
            left = allowances.left(user, account)
            if left is None or amount > left:
                raise ValueError("You don't have that many credits left on it today." if left is not None else
                                 "You don't have a daily amount on that one to put in.")
            allowances.charge(user, account, "to team", amount)
            pot = self._pot(team)
            pot[account] = pot.get(account, 0) + amount
            team.setdefault("put", {})[user] = {"day": _day(), "amount": already + amount}
            self._save()
            return {"id": team_id, **team}

    def pot_for(self, user: str, account: str) -> int:
        """Credits this person could draw from their teams' pots on one AI sign-in."""
        return sum(self._pot(t).get(account, 0) for t in self.teams.values() if user in t["members"])

    def draw(self, user: str, account: str, amount: int) -> int:
        """Takes up to `amount` from this person's teams' pots. Returns what it took."""
        took = 0
        with self._lock:
            for team in self.teams.values():
                if user not in team["members"] or took >= amount:
                    continue
                pot = self._pot(team)
                n = min(pot.get(account, 0), amount - took)
                if n:
                    pot[account] -= n
                    took += n
            if took:
                self._save()
        return took

    def share(self, user: str, team_id: str, kind: str, ref: str, on: bool) -> dict:
        """A member shares one of their own HTML tools or APIs with a team (or stops sharing it)."""
        if kind not in ("html", "api"):
            raise ValueError("Teams can share HTML tools and APIs.")
        with self._lock:
            team = self.teams.get(team_id)
            if not team or user not in team["members"]:
                raise KeyError(team_id)
            mine = team["shared"].setdefault(user, {"html": [], "api": []})
            items = set(mine.get(kind) or [])
            items = items | {ref} if on else items - {ref}
            mine[kind] = sorted(items)[:50]
            self._save()
            return {"id": team_id, **team}

    def shared_with(self, user: str | None, kind: str) -> set[str]:
        """Ids of tools or APIs teammates shared with this person (their own excluded: they have those anyway)."""
        if not user:
            return set()
        out: set[str] = set()
        for team in self.teams.values():
            if user in team["members"]:
                for member, items in team["shared"].items():
                    if member != user and member in team["members"]:
                        out |= set(items.get(kind) or [])
        return out


class Store:
    """Tools people offer to everyone. Pending until the host approves; adding one copies it into your own app."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        try:
            self.items: list[dict] = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            self.items = []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items), "utf-8")
        tmp.replace(self.path)

    @staticmethod
    def public(item: dict) -> dict:
        return {k: v for k, v in item.items() if k != "payload"} | {"has_secrets_removed": bool(item.get("secrets_removed"))}

    def get(self, item_id: str) -> dict | None:
        return next((i for i in self.items if i["id"] == item_id), None)

    def offer(self, owner: str | None, owner_name: str, kind: str, name: str, description: str, icon: str, payload: dict,
              secrets_removed: bool = False) -> dict:
        with self._lock:
            if owner and sum(i["owner"] == owner for i in self.items) >= MAX_STORE_PER_PERSON:
                raise ValueError(f"You can offer up to {MAX_STORE_PER_PERSON} things in the store.")
            item = {"id": uuid.uuid4().hex[:12], "kind": kind, "name": name[:60], "description": description[:600], "icon": icon[:8],
                    "owner": owner, "owner_name": owner_name[:40], "status": "approved" if owner is None else "pending",
                    "created": int(time.time()), "adds": 0, "payload": payload, "secrets_removed": secrets_removed}
            self.items.append(item)
            self._save()
            return item

    def review(self, item_id: str, action: str) -> dict | None:
        with self._lock:
            item = self.get(item_id)
            if not item:
                raise KeyError(item_id)
            if action == "remove":
                self.items.remove(item)
                self._save()
                return None
            if action not in ("approve", "reject"):
                raise ValueError("approve, reject or remove")
            item["status"] = "approved" if action == "approve" else "rejected"
            self._save()
            return item

    def withdraw(self, item_id: str, user: str | None) -> None:
        with self._lock:
            item = self.get(item_id)
            if not item or (user and item["owner"] != user):
                raise KeyError(item_id)
            self.items.remove(item)
            self._save()

    def listing(self, user: str | None, host: bool) -> list[dict]:
        """Approved ones for everyone; the host also sees what waits; each person also sees their own."""
        return [self.public(i) for i in self.items if i["status"] == "approved" or host or (user and i["owner"] == user)]

    def counted(self, item_id: str) -> None:
        with self._lock:
            if item := self.get(item_id):
                item["adds"] = item.get("adds", 0) + 1
                self._save()
