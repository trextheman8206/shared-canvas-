"""Tool registry: single-file HTML/JS/CSS tools, stored on disk and served with the bridge SDK
and a restrictive Content-Security-Policy injected."""
from __future__ import annotations

import json
import re
import uuid
from functools import lru_cache
from pathlib import Path

MAX_TOOL_BYTES = 2 * 1024 * 1024
MAX_TOOLS_PER_USER = 50
SDK_PATH = Path(__file__).parent / "sdk" / "cw-sdk.js"
CDNS = "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://unpkg.com"


def _csp(allow_cdns: bool) -> str:
    cdn = f" {CDNS}" if allow_cdns else ""
    # connect-src 'none' stops a tool from exfiltrating workspace state over the network.
    return (
        "default-src 'none'; "
        f"script-src 'unsafe-inline'{cdn}; "
        f"style-src 'unsafe-inline'{cdn} https://fonts.googleapis.com; "
        f"font-src data: https://fonts.gstatic.com{cdn}; "
        "img-src data: blob:; media-src data: blob:; "
        # Forms are allowed to fire their submit handler (allow-forms) but never to send anything anywhere.
        "connect-src 'none'; form-action 'none'"
    )


@lru_cache(maxsize=1)
def _icons() -> str:
    """The app's own icons, so tools show them instead of emoji."""
    try:
        return (Path(__file__).parent / "icons_font.css").read_text("utf-8")
    except OSError:
        return ""


@lru_cache(maxsize=1)
def _sdk() -> str:
    return SDK_PATH.read_text("utf-8")


from .chats import PHONE_HOST  # noqa: E402

HOST_ONLY_TOOLS = {"sample-blender", "sample-godot", "sample-obsidian", "sample-pen"}  # they reach the host's own computer and notes: only with the host's say-so
NEVER_SHARED = {"sample-voice_notes", "sample-media_studio"}  # what people said to the host stays the host's, and the laptop's media models are the host's
APP_VIEW_PATH = Path(__file__).resolve().parent.parent / "sample_tools" / "app_view.js"


class ToolRegistry:
    def __init__(self, data_dir: Path, sample_dir: Path, allow_cdns: bool = True, ai_dir: Path | None = None) -> None:
        self.dir = data_dir
        self.ai_dir = ai_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.dir / "index.json"
        self.allow_cdns = allow_cdns
        self.tools: dict[str, dict] = {}
        self.granted: set[str] = set()  # of HOST_ONLY_TOOLS, the ones the host has let users have
        self.team_shared = None  # (actor) -> ids of teammates' tools shared with them (people.People.shared_with)
        if self.index_path.exists():
            self.tools = json.loads(self.index_path.read_text("utf-8"))
            for t in self.tools.values():  # tools saved before icons/descriptions existed
                if "icon" not in t and Path(t["file"]).exists():
                    t.update(_meta(Path(t["file"]).read_text("utf-8")))
        for path in sorted(sample_dir.glob("*.html")):
            tid = f"sample-{path.stem}"
            text = path.read_text("utf-8")
            self.tools[tid] = {"id": tid, "name": _title(text) or path.stem, **_meta(text),
                               "file": str(path), "builtin": True}
        self.reload_ai_tools()

    def reload_ai_tools(self) -> None:
        """Tools the local AI made (ai_space/tools/*.html), marked so the app can show them apart."""
        for tid in [t for t, v in self.tools.items() if v.get("ai")]:
            del self.tools[tid]
        if self.ai_dir and self.ai_dir.exists():
            for path in sorted(self.ai_dir.glob("*.html")):
                text = path.read_text("utf-8")
                tid = f"ai-{path.stem}"
                self.tools[tid] = {"id": tid, "name": _title(text) or path.stem, **_meta(text), "file": str(path),
                                   "builtin": False, "ai": True}

    def list(self, actor: str | None = None) -> list[dict]:
        """A user's own uploads never reach the host's agent: a tool's text goes into the model's prompt,
        and that agent can use the computer. Users get every shared tool plus their own."""
        team = self.team_shared(actor) if self.team_shared and actor and actor != PHONE_HOST else set()
        return [{k: v for k, v in t.items() if k != "file"} | ({"from_team": True} if t["id"] in team and t.get("owner") != actor else {})
                for t in self.tools.values()
                if t.get("owner") == actor or (actor and not t.get("owner") and t.get("shared", True) and (actor == PHONE_HOST or t["id"] not in NEVER_SHARED and (t["id"] not in HOST_ONLY_TOOLS or t["id"] in self.granted)))
                or (t["id"] in team and t.get("owner"))]  # a teammate's own tool, shared with their team on purpose

    def source(self, tool_id: str) -> str | None:
        """The tool as its maker wrote it, to pass on to someone else."""
        t = self.tools.get(tool_id)
        return Path(t["file"]).read_text("utf-8") if t and tool_id not in HOST_ONLY_TOOLS | NEVER_SHARED else None

    def everything(self) -> list[dict]:
        return [{k: v for k, v in t.items() if k != "file"} for t in self.tools.values()]

    def set_shared(self, tool_id: str, shared: bool) -> None:
        tool = self.tools.get(tool_id)
        if not tool or tool.get("owner"):
            raise KeyError(tool_id)
        tool["shared"] = bool(shared)
        self._save()

    def remove(self, tool_id: str, actor: str | None) -> None:
        tool = self.tools.get(tool_id)
        if not tool or tool.get("builtin") or tool.get("ai"):
            raise KeyError(tool_id)
        if actor and tool.get("owner") != actor:
            raise PermissionError("that isn't your tool")
        Path(tool["file"]).unlink(missing_ok=True)
        del self.tools[tool_id]
        self._save()

    def get(self, tool_id: str) -> dict | None:
        t = self.tools.get(tool_id)
        return {k: v for k, v in t.items() if k != "file"} if t else None

    def add(self, filename: str, content: bytes, owner: str | None = None) -> dict:
        if len(content) > MAX_TOOL_BYTES:
            raise ValueError("tool is larger than 2 MB")
        if owner and sum(t.get("owner") == owner for t in self.tools.values()) >= MAX_TOOLS_PER_USER:
            raise ValueError(f"you can add up to {MAX_TOOLS_PER_USER} tools")
        text = content.decode("utf-8")  # raises UnicodeDecodeError for binaries
        stem = re.sub(r"[^a-z0-9]+", "-", Path(filename).stem.lower()).strip("-") or "tool"
        tid = f"{stem}-{uuid.uuid4().hex[:6]}"
        path = self.dir / f"{tid}.html"
        path.write_text(text, "utf-8")
        self.tools[tid] = {"id": tid, "name": _title(text) or Path(filename).stem, **_meta(text),
                           "file": str(path), "builtin": False, **({"owner": owner} if owner else {})}
        self._save()
        return self.get(tid)

    def html(self, tool_id: str) -> str | None:
        t = self.tools.get(tool_id)
        if not t:
            return None
        src = Path(t["file"]).read_text("utf-8").replace("/*CW_APP_VIEW*/", APP_VIEW_PATH.read_text("utf-8") if t.get("builtin") else "/*CW_APP_VIEW*/")
        inject = (f'<meta http-equiv="Content-Security-Policy" content="{_csp(self.allow_cdns)}">'
                  f"<style>{_icons()}</style><script>{_sdk()}</script>")
        # The SDK must run before the tool's own scripts, so put it first in <head>.
        m = re.search(r"<head[^>]*>", src, re.I)
        if m:
            return src[: m.end()] + inject + src[m.end():]
        return f"<!doctype html><head>{inject}</head>{src}"

    def _save(self) -> None:
        user_tools = {k: v for k, v in self.tools.items() if not v.get("builtin") and not v.get("ai")}
        self.index_path.write_text(json.dumps(user_tools, indent=2), "utf-8")


def _title(html: str) -> str | None:
    m = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
    return m.group(1).strip() if m else None


def _meta(html: str) -> dict:
    """Gallery card info: <meta name="cw-icon"> and <meta name="description">, falling back to the
    first sentence of the manifest description."""
    def tag(name: str) -> str | None:
        m = re.search(rf'<meta\s+name=["\']{name}["\']\s+content=["\']([^"\']*)["\']', html, re.I)
        return m.group(1).strip() if m else None

    desc = tag("description")
    if not desc and (m := re.search(r'description:\s*"([^"]+)', html)):
        desc = re.split(r"(?<=[.!?])\s", m.group(1).replace('\\"', '"'), maxsplit=1)[0]
    return {"icon": (tag("cw-icon") or "🧩")[:4], "description": (desc or "")[:200], "kind": "mcp" if tag("cw-kind") == "mcp" else "html"}
