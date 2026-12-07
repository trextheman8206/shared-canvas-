"""Phase 4: when you add an MCP server, the suggestions learn its tools by themselves.

Like an onboarding agent reading a project, this reads what each connected MCP server says about its tools (their names
and descriptions) and, for every tool it hasn't seen before, writes:
  * a short phrase for it ("Create issue"), so typing the start of it shows a 🔌 chip,
  * several ways a person might ask for it, which the intent model trains on, so it can tell the AI which tool is meant.
It's all made from the server's own words, with no AI call (no tokens). Kept in data/intent_mcp.json; a tool that's gone
is dropped. Nothing here ever runs an MCP tool: the chips only fill the box, and the AI still decides and asks as usual.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

SCAN_EVERY = 60
WORDS = re.compile(r"[a-z0-9]+")
SMALL = {"a", "an", "the", "to", "of", "in", "on", "for", "and", "or", "with", "by", "from", "my", "me", "it", "this", "that", "is", "be", "get"}


def _human(name: str) -> str:
    """create_issue / createIssue / create-issue → Create issue."""
    words = re.sub(r"([a-z])([A-Z])", r"\1 \2", name).replace("_", " ").replace("-", " ").split()
    text = " ".join(words).lower()
    return text[:1].upper() + text[1:]


def _first_sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", re.sub(r"^\[MCP server [^\]]+\]\s*", "", str(text or ""))).strip()
    return re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].rstrip(".!? ")[:140]


def _plain_verb(word: str) -> str:
    """creates → create, searches → search, queries → query. Only for words that are clearly a verb with an s."""
    w = word.lower()
    if len(w) < 4 or not w.endswith("s") or w.endswith(("ss", "us", "is")):
        return word
    if w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith(("ches", "shes", "sses", "xes", "zes")):
        return w[:-2]
    return w[:-1]


def examples_for(server: str, tool: str, description: str) -> tuple[str, list[str]]:
    """The tool's phrase, and ways someone might ask for it, from the server's own words."""
    phrase = _human(tool)
    sentence = _first_sentence(description)
    act = phrase.lower()
    asks = [act, f"{act} in {server}", f"use {server} to {act}", f"can you {act}", f"please {act} for me"]
    if sentence and len(sentence.split()) >= 3:
        s = sentence[0].lower() + sentence[1:]
        first, _, rest = s.partition(" ")
        s = f"{_plain_verb(first)} {rest}".strip()  # "Creates a new issue" → "create a new issue"
        asks += [s, f"can you {s}", f"{s} using {server}"]
    return phrase, list(dict.fromkeys(a.strip() for a in asks if a.strip()))


class MCPOnboarding:
    def __init__(self, mcp, path: Path | None) -> None:
        self._mcp = mcp  # mcp_client.MCPManager, or () -> it (it's attached to the AI after start-up), or None
        self.path = path
        self._scanned = 0.0
        try:
            self.tools: dict[str, dict] = json.loads(path.read_text("utf-8")).get("tools") or {} if path else {}
        except (OSError, ValueError):
            self.tools = {}

    @property
    def mcp(self):
        return self._mcp() if callable(self._mcp) else self._mcp

    def scan(self, force: bool = False) -> int:
        """Learns tools it hasn't seen and drops ones that are gone. At most once a minute. Returns how many were new."""
        if not self.mcp or (not force and time.monotonic() - self._scanned < SCAN_EVERY):
            return 0
        self._scanned = time.monotonic()
        try:
            specs = self.mcp.tool_specs()
        except Exception:
            return 0
        live = {s["name"]: s for s in specs if s.get("name", "").startswith("mcp__")}
        added = 0
        for name, spec in live.items():
            if name in self.tools:
                continue
            _, server, tool = name.split("__", 2)
            phrase, asks = examples_for(server, tool, spec.get("description", ""))
            self.tools[name] = {"server": server, "tool": tool, "phrase": phrase, "about": _first_sentence(spec.get("description", "")), "asks": asks, "learned": time.time()}
            added += 1
        gone = [n for n in self.tools if n not in live and self._server_known(n)]
        for n in gone:
            del self.tools[n]
        if added or gone:
            self._save()
        return added

    def _server_known(self, name: str) -> bool:
        """Only a tool whose server is still connected but no longer lists it is dropped: a sleeping or briefly
        failing server keeps what was learned."""
        server = name.split("__", 2)[1]
        return any(getattr(s, "name", None) == server and not getattr(s, "error", None) and getattr(s, "tools", None)
                   for s in getattr(self.mcp, "servers", {}).values())

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".tmp")
        part.write_text(json.dumps({"tools": self.tools}, ensure_ascii=False, indent=1), "utf-8")
        part.replace(self.path)

    # -- what the chips and the model use --------------------------------------------------------------
    def examples(self) -> list[tuple[str, str]]:
        return [(ask, name) for name, t in self.tools.items() for ask in t["asks"]]

    def chips(self, typed: str, limit: int = 3) -> list[dict]:
        """🔌 chips for MCP tools whose phrase starts with what's typed, or that share its words."""
        low = typed.strip().lower()
        if len(low) < 3:
            return []
        words = {w for w in WORDS.findall(low) if w not in SMALL}
        scored = []
        for name, t in self.tools.items():
            phrase = t["phrase"].lower()
            hay = set(WORDS.findall(f"{phrase} {t['server']} {t['about']}".lower()))
            score = 3 if phrase.startswith(low) else len(words & hay) if len(words) >= 2 and len(words & hay) >= 2 else 0
            if score:
                scored.append((score, name, t))
        scored.sort(key=lambda s: -s[0])
        return [self.chip(name) for _, name, _ in scored[:limit]]

    def chip(self, name: str) -> dict:
        t = self.tools[name]
        return {"label": f"{t['phrase']} ({t['server']})", "text": f"Use {t['server']} to {t['phrase'].lower()}: ", "mcp": True,
                "about": t["about"]}
