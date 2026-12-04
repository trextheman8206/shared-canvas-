"""The local AI's own corner of the app: buttons and canvas tools it makes for you.

Everything the agent creates lives in ai_space/ at the project root — never in the app's own code:
  ai_space/buttons.json   quick buttons shown in the app ("Find my show", "Open Blender" …)
  ai_space/tools/*.html   single-file canvas tools it wrote (sandboxed like every other tool)
The app shows them alongside its own (marked "made by your AI"); you can delete them in Settings.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path

MAX_BUTTONS = 24
MAX_TOOL_BYTES = 400_000


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40]


class AISpace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.tools_dir = root / "tools"
        self.tools_dir.mkdir(parents=True, exist_ok=True)
        self.buttons_path = root / "buttons.json"
        self._lock = threading.Lock()
        readme = root / "README.txt"
        if not readme.exists():
            readme.write_text("This folder belongs to your local AI agents. Buttons (buttons.json) and canvas tools\n"
                              "(tools/*.html) they create for you live here, separate from the app's own code.\n"
                              "Delete anything here (or in the app's Settings) to remove it.\n", "utf-8")

    # -- buttons ----------------------------------------------------------------------------------
    def buttons(self) -> list[dict]:
        try:
            return json.loads(self.buttons_path.read_text("utf-8")) if self.buttons_path.exists() else []
        except (OSError, json.JSONDecodeError):
            return []

    def add_button(self, label: str, prompt: str = "", icon: str = "✨", tool: str = "", agent: str = "") -> dict:
        """A button that sends `prompt` to the agent (or opens canvas tool `tool`) when clicked."""
        label = " ".join(str(label).split())[:32]
        prompt = " ".join(str(prompt).split())[:400]
        if not label:
            raise ValueError("a button needs a label")
        if not prompt and not tool:
            raise ValueError("a button needs a prompt (what to ask the agent) or a tool to open")
        button = {"id": _slug(label) or "button", "label": label, "icon": (str(icon or "✨"))[:4], "prompt": prompt,
                  "tool": str(tool or ""), "agent": str(agent or ""), "created": datetime.now().strftime("%Y-%m-%d %H:%M")}
        with self._lock:
            buttons = [b for b in self.buttons() if b["id"] != button["id"]]
            if len(buttons) >= MAX_BUTTONS:
                raise ValueError(f"there are already {MAX_BUTTONS} AI buttons — remove one first")
            buttons.append(button)
            self.buttons_path.write_text(json.dumps(buttons, indent=2), "utf-8")
        return button

    def remove_button(self, label_or_id: str) -> bool:
        key = _slug(label_or_id)
        with self._lock:
            buttons = self.buttons()
            kept = [b for b in buttons if b["id"] != key and _slug(b["label"]) != key]
            self.buttons_path.write_text(json.dumps(kept, indent=2), "utf-8")
        return len(kept) < len(buttons)

    # -- canvas tools ---------------------------------------------------------------------------
    def create_tool(self, name: str, html: str, description: str = "", icon: str = "🛠") -> Path:
        """Save a single-file HTML tool the agent wrote; it appears in the tool gallery."""
        name = " ".join(str(name).split())[:40]
        slug = _slug(name)
        if not slug:
            raise ValueError("the tool needs a name")
        html = str(html or "")
        if len(html.encode("utf-8")) > MAX_TOOL_BYTES:
            raise ValueError("the tool is too big (max 400 KB)")
        if "<" not in html:
            raise ValueError("the tool must be HTML")
        head = (f'<meta charset="utf-8"><title>{_esc(name)}</title>'
                f'<meta name="cw-icon" content="{_esc(icon or "🛠")[:4]}">'
                f'<meta name="description" content="{_esc(description or "Made by your AI")[:200]}">')
        if re.search(r"<head[^>]*>", html, re.I):
            html = re.sub(r"<title>.*?</title>", "", html, flags=re.I | re.S)
            html = re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + head, html, count=1, flags=re.I)
        else:
            html = f"<!doctype html><html><head>{head}</head><body>{html}</body></html>"
        path = self.tools_dir / f"{slug}.html"
        path.write_text(html, "utf-8")
        return path

    def remove_tool(self, slug: str) -> bool:
        path = self.tools_dir / f"{_slug(slug)}.html"
        if path.exists():
            from send2trash import send2trash
            send2trash(str(path))
            return True
        return False


def _esc(text: str) -> str:
    return str(text).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
