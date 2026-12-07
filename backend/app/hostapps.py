"""Blender, Godot and Obsidian inside their tools: the real app hidden on this computer, its picture on your screen, and
your hands on it. The laptop has its own, and so does each person: the host's phone, and any user the host has let in.
Each person's work stays in their own folder, and the AI can use their copy through MCP.
"""
from __future__ import annotations

import asyncio
import base64
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import psutil

from .appstream import BLENDER_PORT, CHROMIUM_PORT, FRAME_WIDTH, WINDOWS, BlenderApp, ChromiumApp, HiddenApp, family_of, window_pid, windows_of
from .blender import BlenderLink, PROMPT as BLENDER_PROMPT, WANTED as BLENDER_WANTED, find_blender
from .chats import PHONE_HOST, owner_key
from .code_routing import NO_BLENDER, blender_requested, is_web_3d_work
from .mcp_client import MCPManager, MCPServer

GODOT_MCP = Path.home() / "godot-mcp" / "build" / "index.js"
LAPTOP = ""
IDLE_SECONDS = 600
APP_IDLE_SECONDS = 300  # someone's copy nobody has looked at for this long is saved and closed, to give the memory back
LEAVE_SECONDS = 15  # this long after you leave its tool (and the AI stops using it), an app is paused and its memory compressed
CLOSE_SECONDS = 60  # and this long after, it's closed completely, so it uses nothing at all (anything unsaved asks first)
ASKING_SECONDS = 20  # still open this long after being asked to close: it's asking about unsaved work
MAX_RUNNING_FOR_PEOPLE = 4
SMALL_PICTURE = 1100
MOVING_PICTURE = 760  # while your hand is moving, on a phone: a smaller picture gets there sooner
MOVING_QUALITY, RESTING_QUALITY = 42, 72
MAX_EVENTS = 60
MIN_WIDE, MIN_TALL = 640, 760
WATCH_SECONDS = 1.5
MAX_PACKAGE_BYTES = 2 * 1024 ** 3
HANDS_ACTIONS = ("look", "click", "double_click", "right_click", "drag", "type", "key", "scroll")
GODOT_WANTED = re.compile(r"\b(godot|gdscript|\.gd|\.tscn)\b", re.I)
GODOT_WRITES = {"create_scene", "add_node", "load_sprite", "export_mesh_library", "save_scene", "update_project_uids"}
OBSIDIAN_WANTED = re.compile(r"\b(obsidian|my vault|second brain)\b", re.I)
GODOT_PROMPT = ("\n\nGodot is connected, so use the mcp__Godot__ tools to make scenes, add nodes, and run the project and read its output. "
                "Shared Canvas opens the editor in the Godot tool. Use app_hands to see the editor or click in it.")
OBSIDIAN_PROMPT = ("\n\nObsidian is connected, so use the mcp__Obsidian__ tools to find, read, write and add to notes in the vaults. Obsidian shows "
                   "changes by itself. Use [[Note name]] to link notes. Use app_hands only if the person wants something done in Obsidian's own window.")
HANDS_TOOL = {
    "name": "app_hands",
    "description": "See and use the window of an app open in Shared Canvas (blender, godot or obsidian), even though it's hidden from the screen. "
                   "action: look; click, double_click or right_click at x,y; drag from x,y to to_x,to_y; type text; key (one key, like Enter or Ctrl+S); "
                   "scroll at x,y (amount: positive for up). x and y are pixels in the latest picture. It answers with a new picture.",
    "input_schema": {"type": "object", "required": ["app", "action"], "properties": {
        "app": {"type": "string", "enum": ["blender", "godot", "obsidian", "pen"]}, "action": {"type": "string", "enum": list(HANDS_ACTIONS)},
        "x": {"type": "number"}, "y": {"type": "number"}, "to_x": {"type": "number"}, "to_y": {"type": "number"}, "text": {"type": "string"}, "amount": {"type": "number"}}},
}
BLENDER_CODE_TOOL = {
    "name": "blender_code",
    "description": "Run Blender Python (bpy) in this person's own Blender to build or change their scene. Set `result` to a dict to get an answer back.",
    "parameters": {"type": "object", "required": ["code"], "properties": {"code": {"type": "string"}}},
}
PERSON_BLENDER_PROMPT = "\n\nUse blender_code to change this person's Blender scene, and app_hands to see it. Shared Canvas starts the editor as needed. Look at the result after you change something."
GODOT_PROJECT = '''config_version=5

[application]

config/name="{name}"
config/features=PackedStringArray("4.7")
'''
WEB_PRESET = '''
[preset.{index}]

name="Web"
platform="Web"
runnable=true
export_filter="all_resources"
include_filter=""
exclude_filter=""
export_path="web/index.html"

[preset.{index}.options]

variant/extensions_support=false
variant/thread_support=false
vram_texture_compression/for_desktop=true
vram_texture_compression/for_mobile=false
'''


def find_godot() -> Path | None:
    roots = [Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages", Path(os.environ.get("PROGRAMFILES", "")) / "Godot"]
    found = [p for root in roots for p in glob.glob(str(root / "**" / "Godot_v*_win64.exe"), recursive=True)]
    return Path(sorted(found)[-1]) if found else None


def godot_console() -> Path | None:
    exe = find_godot()
    if not exe:
        return None
    console = exe.with_name(exe.name.replace(".exe", "_console.exe"))
    return console if console.exists() else exe


def godot_projects() -> list[dict]:
    """From Godot's own list."""
    try:
        text = (Path(os.environ.get("APPDATA", "")) / "Godot" / "projects.cfg").read_text("utf-8")
    except OSError:
        return []
    paths = re.findall(r"^\[(.+)\]\s*$", text, re.M)
    return [{"name": Path(p).name.replace("-", " "), "path": p} for p in paths if Path(p).is_dir()]


def first_scene(project: Path) -> str:
    """The scene to open a project on: its main one, or else its first."""
    try:
        found = re.search(r'^run/main_scene="(res://[^"]+)"', (project / "project.godot").read_text("utf-8"), re.M)
    except OSError:
        return ""
    if found:
        return found.group(1)
    scenes = sorted((p for p in project.rglob("*.tscn") if not {".godot", "addons"} & set(p.relative_to(project).parts)), key=lambda p: (len(p.relative_to(project).parts), p.name))
    return f"res://{scenes[0].relative_to(project).as_posix()}" if scenes else ""


def find_obsidian() -> Path | None:
    path = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Obsidian" / "Obsidian.exe"
    return path if path.exists() else None


def find_pen() -> Path | None:
    path = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Pen" / "Pen.exe"
    return path if path.exists() else None


PEN_PROMPT = ("\n\nPen, the design app, is open in the person's canvas. Design with the mcp__Pen__ tools (read its skill first if it has one), "
              "and use app_hands only if they ask you to use the mouse in it.")


def obsidian_vaults() -> list[dict]:
    from .obsidian_mcp import vaults
    return vaults()


@dataclass
class AppSpec:
    slug: str
    name: str
    tool_id: str
    wanted: re.Pattern
    prompt: str
    process_names: set[str]


SPECS = {
    "blender": AppSpec("blender", "Blender", "sample-blender", BLENDER_WANTED, BLENDER_PROMPT.replace("Only click around Blender's window with the computer tool if the person asks you to use the mouse.", "Use app_hands if the person asks you to use the mouse."), {"blender.exe"}),
    "godot": AppSpec("godot", "Godot", "sample-godot", GODOT_WANTED, GODOT_PROMPT, set()),
    "obsidian": AppSpec("obsidian", "Obsidian", "sample-obsidian", OBSIDIAN_WANTED, OBSIDIAN_PROMPT, {"obsidian.exe"}),
    # Its AI connector is the Pen MCP server in Settings, so asking about designs doesn't open it: only its tool does.
    "pen": AppSpec("pen", "Pen", "sample-pen", re.compile(r"(?!)"), PEN_PROMPT, {"pen.exe"}),
}
TOOL_IDS = {spec.tool_id: spec.slug for spec in SPECS.values()}


def fit_window(width: float, height: float) -> tuple[int, int]:
    """A window the shape of the screen showing it, so the picture fills it instead of sitting between black bars."""
    aspect = max(0.3, min(3.0, width / max(1.0, height)))
    if aspect >= 1:
        return FRAME_WIDTH, max(MIN_WIDE, round(FRAME_WIDTH / aspect))
    return max(MIN_TALL, round(FRAME_WIDTH * aspect)), FRAME_WIDTH


def zip_folder(folder: Path, skip: set[str] | None = None) -> Path:
    """A zip of a folder, outside it, without what the app can make again."""
    skip = skip or set()
    out = Path(tempfile.mkdtemp(prefix="cw-pack-")) / f"{folder.name}.zip"
    total = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as pack:
        for path in folder.rglob("*"):
            parts = path.relative_to(folder).parts
            if path.is_file() and not any(part in skip for part in parts):
                total += path.stat().st_size
                if total > MAX_PACKAGE_BYTES:
                    raise ValueError("That's too big to download (2 GB at most).")
                pack.write(path, Path(folder.name, *parts))
    return out


def user_window_exists(app: HiddenApp) -> bool:
    return bool(app.all_windows())


class HostApps:
    def __init__(self, mcp, blender: BlenderLink, root: Path | None = None) -> None:
        self.mcp = mcp
        self.blender = blender
        self.root = root or Path(tempfile.gettempdir()) / "cw-apps"
        self.apps: dict[tuple[str, str], HiddenApp] = {}
        self.problem: dict[tuple[str, str], str] = {}
        self.opening: set[tuple[str, str]] = set()
        self._open_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._warming: dict[tuple[str, str], asyncio.Task] = {}
        self._in_use: Counter[tuple[str, str]] = Counter()
        self.seen: dict[tuple[str, str, str], str] = {}  # (who, app, screen): the last picture that screen has
        self.queues: dict[tuple[str, str], list[dict]] = {}
        self.pumps: dict[tuple[str, str], asyncio.Task] = {}
        self.last_seen: dict[tuple[str, str], float] = {}
        self.closing: dict[tuple[str, str], float] = {}
        self.frozen: dict[tuple[str, str], float] = {}  # paused, with its memory handed to Windows to compress: key -> since when
        self.sizes: dict[tuple[str, str], tuple[int, int]] = {}
        self.last_used: dict[str, float] = {}
        self.person_mcp: dict[str, MCPManager] = {}
        self.exporting: set[str] = set()
        self._mcp_lock = asyncio.Lock()
        self._watcher: asyncio.Task | None = None
        self.granted = lambda: set()
        self.turned_off = lambda: set()  # the ones you switched off under MCP servers in Settings
        blender.opener = self._open_blender_hidden
        self._wake_left_paused()

    def _wake_left_paused(self) -> None:
        """If Shared Canvas stopped while an app was paused, that app would stay frozen. Waking a running app does nothing to it."""
        for record in self._records().values():
            pid = record.get("pid")
            if pid and psutil.pid_exists(pid):
                for member in family_of(set(), pid):
                    try:
                        psutil.Process(member).resume()
                    except psutil.Error:
                        pass

    # -- who and where --------------------------------------------------------------------------
    @staticmethod
    def owner_of(actor: str | None) -> str:
        return actor or LAPTOP

    def allowed_for(self, actor: str | None) -> set[str]:
        """Everything for the host, on either device. For a user, only what the host has let them into."""
        if not actor or actor == PHONE_HOST:
            return set(SPECS)
        return set()  # Native desktop editors are never shared with guest accounts.

    def folder(self, owner: str, slug: str) -> Path:
        path = self.root / owner_key(owner or None) / slug
        path.mkdir(parents=True, exist_ok=True)
        return path

    def games_folder(self, owner: str) -> Path:
        return self.folder(owner, "games")

    @property
    def _record_path(self) -> Path:
        return self.root / "running.json"

    def _records(self) -> dict:
        try:
            return json.loads(self._record_path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def _remember(self, key: tuple[str, str], app: HiddenApp) -> None:
        records = self._records()
        records["/".join(key)] = {"pid": app.pid, "port": getattr(app, "port", 0)}
        self.root.mkdir(parents=True, exist_ok=True)
        self._record_path.write_text(json.dumps(records), "utf-8")

    def _free_port(self, base: int) -> int:
        used = {r.get("port") for r in self._records().values()} | {getattr(a, "port", 0) for a in self.apps.values()}
        port = base + 1
        while port in used or self._port_busy(port):
            port += 1
        return port

    @staticmethod
    def _port_busy(port: int) -> bool:
        with socket.socket() as probe:
            probe.settimeout(0.2)
            return probe.connect_ex(("127.0.0.1", port)) == 0

    # -- what can be opened ---------------------------------------------------------------------
    def choices(self, owner: str, slug: str) -> list[dict]:
        if slug == "godot":
            own = [{"name": p.name.replace("-", " "), "path": str(p)} for p in sorted(self.folder(owner, "godot").iterdir()) if (p / "project.godot").exists()] if owner else []
            shared = godot_projects() if owner in (LAPTOP, PHONE_HOST) else []
            return [*own, *shared, *([{"name": "＋ New game", "path": "new"}] if owner else [])]
        if slug == "obsidian" and owner in (LAPTOP, PHONE_HOST):
            return [{"name": v["name"], "path": v["path"]} for v in obsidian_vaults()]
        return []

    def _new_game(self, owner: str) -> Path:
        games = self.folder(owner, "godot")
        count = len(list(games.iterdir())) + 1
        while (games / f"my-game-{count}").exists():
            count += 1
        project = games / f"my-game-{count}"
        project.mkdir()
        (project / "project.godot").write_text(GODOT_PROJECT.format(name=f"My game {count}"), "utf-8")
        return project

    @staticmethod
    def _own_notes(owner: str) -> bool:
        """Everyone has their own box of notes. The laptop uses Obsidian's own vaults, if any of them still exist."""
        return bool(owner) or not obsidian_vaults()

    def _notes_of(self, owner: str) -> Path:
        notes = self.folder(owner, "obsidian") / "My notes"
        notes.mkdir(parents=True, exist_ok=True)
        return notes

    def _reopen_managed_vault(self, owner: str, app: HiddenApp) -> None:
        profile = self.folder(owner, "obsidian") / "profile"
        if f"--user-data-dir={profile}" not in app.command:
            return
        listing = profile / "obsidian.json"
        try:
            config = json.loads(listing.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            config = {}
        if not isinstance(config, dict):
            config = {}
        before = json.dumps(config)
        vaults = config.get("vaults")
        if not isinstance(vaults, dict):
            vaults = config["vaults"] = {}
        path = str(self._notes_of(owner))
        selected = next((key for key, entry in vaults.items()
                         if isinstance(entry, dict) and str(entry.get("path", "")).casefold() == path.casefold()), None)
        if selected is None:
            selected = uuid.uuid4().hex[:16]
            vaults[selected] = {"path": path, "ts": int(time.time() * 1000)}
        for key, entry in vaults.items():
            if isinstance(entry, dict):
                entry["open"] = key == selected
        if json.dumps(config) != before:
            temporary = listing.with_suffix(".tmp")
            temporary.write_text(json.dumps(config), "utf-8")
            temporary.replace(listing)

    def _make(self, owner: str, slug: str, choice: str = "") -> HiddenApp | None:
        if slug == "blender":
            exe = find_blender()
            if not exe:
                return None
            starter = str(Path(__file__).with_name("blender_start.py"))
            if not owner:
                return BlenderApp("blender", [str(exe), "--enable-event-simulate", "--online-mode", "--python", starter], set())
            scene = self.folder(owner, "blender") / "scene.blend"
            app = BlenderApp("blender", [str(exe), *([str(scene)] if scene.exists() else []), "--enable-event-simulate", "--online-mode", "--python", starter], set())
            app.port = self._free_port(BLENDER_PORT + 100)
            app.env = {"CW_BLENDER_PORT": str(app.port)}
            return app
        if slug == "godot":
            exe = find_godot()
            if not exe:
                return None
            if choice == "new" and owner:
                project = str(self._new_game(owner))
            else:
                listed = self.choices(owner, slug)
                project = choice or next((c["path"] for c in listed if c["path"] != "new"), "")
                if not project and owner:
                    project = str(self._new_game(owner))
            # One window: it'd otherwise open its dialogs as separate windows, and those can't be hidden and used well.
            scene = first_scene(Path(project)) if project else ""  # or it opens on an empty new scene, and the game looks gone
            return HiddenApp("godot", [str(exe), "--single-window", *(["--editor", "--path", project, *([scene] if scene else [])] if project else ["--project-manager"])], set())
        if slug == "obsidian":
            exe = find_obsidian()
            if not exe:
                return None
            flags = [str(exe), "--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding"]
            if self._own_notes(owner):
                port = self._free_port(CHROMIUM_PORT)
                profile = self.folder(owner, "obsidian") / "profile"  # its own copy of the app's settings, so it can run alongside the others
                profile.mkdir(exist_ok=True)
                flags.append(f"--user-data-dir={profile}")
            else:
                port = CHROMIUM_PORT  # the laptop's own Obsidian, with the vaults it knows
            # A link makes Obsidian ask "run action from external link?", so it's only for when someone picked another vault.
            app = ChromiumApp("obsidian", [*flags, f"--remote-debugging-port={port}", *([f"obsidian://open?path={quote(choice, safe='')}"] if choice else [])], set())
            app.port = port
            return app
        if slug == "pen" and owner in (LAPTOP, PHONE_HOST):  # your own Pen, signed in, with your designs: only for you
            exe = find_pen()
            if not exe:
                return None
            port = CHROMIUM_PORT + 40
            app = ChromiumApp("pen", [str(exe), "--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows",
                                      "--disable-renderer-backgrounding", f"--remote-debugging-port={port}"], set())
            app.port = port
            return app
        return None

    def _shows(self, app: HiddenApp, choice: str) -> bool:
        return not choice or choice in app.command or any(quote(choice, safe="") in part for part in app.command)

    async def _switch_away(self, key: tuple[str, str], choice: str) -> bool:
        """Picking another project in a copy that's open: this one closes first. False if it has something unsaved to ask about."""
        app = self.apps.get(key)
        if not app or not choice or not app.running() or (choice != "new" and self._shows(app, choice)):
            return True
        await asyncio.to_thread(app.close)
        for _ in range(16):
            await asyncio.sleep(0.5)
            if not await asyncio.to_thread(lambda: app.running() and user_window_exists(app)):
                self.apps.pop(key, None)
                return True
        return False

    def app(self, owner: str, slug: str, choice: str = "") -> HiddenApp | None:
        key = (owner, slug)
        current = self.apps.get(key)
        if current and current.running():
            return current
        if not current or choice:
            made = self._make(owner, slug, choice)
            if not made:
                return None
            record = self._records().get("/".join(key)) if not choice else None
            if record and record.get("pid") and psutil.pid_exists(record["pid"]):
                made.pid = record["pid"]  # still there from before Shared Canvas restarted
                if record.get("port"):
                    made.port = record["port"]
                    if isinstance(made, BlenderApp) and owner:
                        made.env = {"CW_BLENDER_PORT": str(record["port"])}
            elif not owner and not choice:
                made.pid = self._left_hidden(Path(made.command[0]).name) or made.pid
            self.apps[key] = made
        return self.apps[key]

    def _left_hidden(self, exe: str) -> int | None:
        """A hidden window nobody's keeping track of, left from an older version: it may hold someone's work, so the laptop takes it back."""
        recorded = {r.get("pid") for r in self._records().values()}
        claimed = self._their_pids() | {p for pid in recorded if pid for p in family_of(set(), pid)}
        for hwnd in windows_of(family_of({exe.lower()}) - claimed):
            if HiddenApp._is_off_screen(hwnd):
                return window_pid(hwnd)
        return None

    def _their_pids(self) -> set[int]:
        pids: set[int] = set()
        for app in self.apps.values():
            pids |= app.family()
        return pids

    def _elsewhere(self, owner: str, slug: str) -> bool:
        """Open on the laptop's screen by the person themself. Their windows are left alone. Only the laptop's own copy can get in their way."""
        names = SPECS[slug].process_names
        if owner or not names or (slug == "obsidian" and self._own_notes(owner)):
            return False
        return any(not HiddenApp._is_off_screen(hwnd) for hwnd in windows_of(family_of(names) - self._their_pids()))

    def status(self, owner: str, slug: str) -> dict:
        spec, key = SPECS[slug], (owner, slug)
        app = self.app(owner, slug) if WINDOWS else None
        open_here = bool(app and app.recover())
        return {"app": slug, "name": spec.name, "installed": bool(app), "open": open_here, "opening": key in self.opening, "problem": self.problem.get(key, ""), "laptop": not owner,
                "elsewhere": bool(app and not open_here and key not in self.opening and self._elsewhere(owner, slug)),
                "exports": slug == "godot", "exporting": owner in self.exporting, "choices": self.choices(owner, slug)}

    # -- opening and closing --------------------------------------------------------------------
    async def open(self, owner: str, slug: str, choice: str = "") -> bool:
        key = (owner, slug)
        async with self._open_locks.setdefault(key, asyncio.Lock()):
            return await self._open(owner, slug, choice)

    async def _open(self, owner: str, slug: str, choice: str) -> bool:
        if os.environ.get("CW_NO_BLENDER") or not WINDOWS:
            return False
        key = (owner, slug)
        await asyncio.to_thread(self.thaw, key)
        self.problem.pop(key, None)
        running = sum(1 for k, a in self.apps.items() if k[0] and a.running())
        if owner and running >= MAX_RUNNING_FOR_PEOPLE and not (self.apps.get(key) and self.apps[key].running()):
            self.problem[key] = "The laptop is already running as many of these as it can. Try again in a little while."
            return False
        if not await self._switch_away(key, choice):
            self.problem[key] = "Save or discard what's open first: it's asking about that on the screen now."
            return True
        app = await asyncio.to_thread(self.app, owner, slug, choice)
        if not app:
            self.problem[key] = f"{SPECS[slug].name} isn't installed on this computer."
            return False
        if await asyncio.to_thread(app.recover):
            self.last_seen[key] = time.monotonic()
            self._watch()
            return True
        if await asyncio.to_thread(self._elsewhere, owner, slug):
            self.problem[key] = f"{SPECS[slug].name} is already open on your screen. Save and close it there, then open it here."
            return False
        self.opening.add(key)
        try:
            if slug == "obsidian":
                await asyncio.to_thread(self._reopen_managed_vault, owner, app)
            app.keep_open_after_canvas = not owner
            await asyncio.to_thread(app.start)
            self._remember(key, app)
            found = await asyncio.to_thread(app.find_window, 90)
            if not found:
                self.problem[key] = f"{SPECS[slug].name} didn't open."
                return False
            self.last_seen[key] = time.monotonic()
            self._watch()
            return True
        finally:
            self.opening.discard(key)

    async def _open_blender_hidden(self) -> None:
        await self.open(LAPTOP, "blender")

    def warm_editor(self, owner: str, slug: str) -> None:
        """Start the preview while the model reads and plans its first action."""
        key = (owner, slug)
        if key in self._warming:
            return

        async def warm() -> None:
            try:
                if await self.open(owner, slug):
                    manager = self.person_mcp.get(owner) if owner else self.mcp
                    if manager and (server := manager.servers.get(SPECS[slug].name)):
                        self._follow(owner, slug, server)
            except Exception as error:
                self.problem[key] = str(error)
            finally:
                self._warming.pop(key, None)

        self._warming[key] = asyncio.create_task(warm())

    def hold_editors(self, owner: str, slugs: list[str]):
        """Prevent idle suspension during the model's tool loop, including its first response."""
        keys = [(owner, slug) for slug in slugs]
        self._in_use.update(keys)

        def release():
            for key in keys:
                self._in_use[key] -= 1
                if not self._in_use[key]:
                    del self._in_use[key]
                    self.last_seen[key] = time.monotonic()

        return release

    def _watch(self) -> None:
        if not self._watcher or self._watcher.done():
            self._watcher = asyncio.create_task(self._keep_hidden())

    async def _keep_hidden(self) -> None:
        """Whatever else they open stays out of the taskbar too, even if nobody's watching, and a copy nobody has come back to closes."""
        while any(a.hidden for a in self.apps.values()):
            for key, app in list(self.apps.items()):
                if app.hidden and key not in self.frozen:
                    await asyncio.to_thread(app.keep_hidden)
                if app.hidden:
                    await self._maybe_close_idle(key, app)
            await asyncio.sleep(WATCH_SECONDS)

    async def _maybe_close_idle(self, key: tuple[str, str], app: HiddenApp) -> None:
        if key in self._in_use or key in self.opening or not app.running():
            return
        if not key[0]:
            await self._close_when_left(key, app)
            return
        now = time.monotonic()
        idle = now - self.last_seen.setdefault(key, now)
        if LEAVE_SECONDS < idle < APP_IDLE_SECONDS and key not in self.frozen and key not in self.closing:
            await asyncio.to_thread(self._freeze, key, app)
            return
        if idle > APP_IDLE_SECONDS and key in self.frozen:
            await asyncio.to_thread(self.thaw, key)  # it has to be awake to save and close
        if key in self.closing and idle > 60 and now - self.closing[key] > 60:
            self.closing.pop(key)
            await asyncio.to_thread(app.end)
        elif idle > APP_IDLE_SECONDS and key not in self.closing:
            self.closing[key] = now
            await asyncio.to_thread(self._save_first, key, app)
            await asyncio.to_thread(app.close)
        elif idle < 60:
            self.closing.pop(key, None)

    async def _close_when_left(self, key: tuple[str, str], app: HiddenApp) -> None:
        """The laptop's copy: nobody's looking at it and the AI isn't using it, so it closes, and its memory comes back. Nothing
        unsaved is thrown away: if it asks about saving, it comes onto the screen so you can answer."""
        now = time.monotonic()
        name = SPECS[key[1]].name
        used = max(self.last_seen.setdefault(key, now), self.last_used.get(name, 0), getattr(self.mcp, "used", {}).get(name, 0))
        if key in self.opening or now - used < LEAVE_SECONDS:
            self.closing.pop(key, None)
            return
        if key not in self.closing and key not in self.frozen and now - used < CLOSE_SECONDS:
            await asyncio.to_thread(self._freeze, key, app)  # back instantly when you return
            return
        if key not in self.closing and now - used < CLOSE_SECONDS:
            return
        if key not in self.closing:
            await asyncio.to_thread(self.thaw, key)
            self.closing[key] = now
            await asyncio.to_thread(app.close)
        elif now - self.closing[key] > ASKING_SECONDS:
            self.closing.pop(key)
            self.last_seen[key] = now + 3600  # it's yours on the screen now: left alone
            await asyncio.to_thread(app.show_on_screen)

    def _freeze(self, key: tuple[str, str], app: HiddenApp) -> None:
        """Paused, and its memory handed to Windows, which compresses it or moves it out. Nothing is lost: it carries on
        exactly where it was the moment it's needed again, without the wait of starting up."""
        import ctypes
        done = False
        for pid in app.family():
            try:
                psutil.Process(pid).suspend()
                done = True
                handle = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x0100, False, pid)  # query, set quota
                if handle:
                    ctypes.windll.psapi.EmptyWorkingSet(handle)
                    ctypes.windll.kernel32.CloseHandle(handle)
            except (psutil.Error, OSError, AttributeError):
                pass
        if done:
            self.frozen[key] = time.monotonic()

    def thaw(self, key: tuple[str, str]) -> None:
        if self.frozen.pop(key, None) is None:
            return
        app = self.apps.get(key)
        for pid in (app.family() if app else set()):
            try:
                psutil.Process(pid).resume()
            except psutil.Error:
                pass

    def thaw_all(self) -> None:
        for key in list(self.frozen):
            self.thaw(key)

    def _save_first(self, key: tuple[str, str], app: HiddenApp) -> None:
        if key[1] == "blender":
            try:
                self._blender_run(app, f"import bpy\nbpy.ops.wm.save_as_mainfile(filepath={str(self.folder(key[0], 'blender') / 'scene.blend')!r})\nresult = {{}}")
            except (OSError, ValueError):
                pass

    def show_on_screen(self, owner: str, slug: str) -> None:
        app = self.apps.get((owner, slug))
        if app and not owner:  # only the laptop's own: someone else's copy doesn't belong on this screen
            app.show_on_screen()

    def close(self, owner: str, slug: str) -> None:
        app = self.apps.get((owner, slug))
        if app:
            app.close()

    def restore_all(self) -> None:
        """Shared Canvas is closing. The laptop's might hold unsaved work, so they come back as normal windows.
        Other people's stay hidden, and are picked up again next time."""
        self.thaw_all()  # nothing is left paused when Shared Canvas closes
        for (owner, _), app in self.apps.items():
            if not owner:
                try:
                    app.show_on_screen()
                except OSError:
                    pass

    def end_person(self, owner: str) -> None:
        """Their account is gone."""
        for key, task in list(self._warming.items()):
            if key[0] == owner:
                task.cancel()
        for key, app in list(self.apps.items()):
            if key[0] == owner:
                app.end()
                self.apps.pop(key, None)
        manager = self.person_mcp.pop(owner, None)
        if manager:
            manager.shutdown()

    # -- the picture ----------------------------------------------------------------------------
    async def frame(self, owner: str, slug: str, screen: str, small: bool, moving: bool = False, *, fresh: bool = False) -> dict:
        """A new picture for this screen, if there is one."""
        key = (owner, slug)
        app = self.apps.get(key)
        if key in self.frozen:
            await asyncio.to_thread(self.thaw, key)
        if not app or not await asyncio.to_thread(app.recover):
            return {"closed": True}
        self._watch()
        self.last_seen[key] = time.monotonic()
        longest = (MOVING_PICTURE if moving else SMALL_PICTURE) if small else 0
        quality = MOVING_QUALITY if moving else RESTING_QUALITY
        grabbed = await asyncio.to_thread(app.frame, longest, quality)
        if not grabbed:
            return {}
        data, width, height, stamp = grabbed
        if len(self.seen) > 200:
            self.seen.clear()
        # The same scene is still worth sending again sharp, once your hand has stopped.
        version = f"{app.pid}:{app.hwnd}:{stamp}:{longest}:{quality}"
        if not fresh and self.seen.get((owner, slug, screen)) == version:
            return {}
        self.seen[(owner, slug, screen)] = version
        return {"data": base64.b64encode(data).decode(), "width": width, "height": height}

    def resize(self, owner: str, slug: str, width: float, height: float) -> None:
        key = (owner, slug)
        app = self.apps.get(key)
        if not app or not app.running() or width < 50 or height < 50:
            return
        self.thaw(key)
        wanted = fit_window(float(width), float(height))
        if self.sizes.get(key) != wanted:
            self.sizes[key] = wanted
            app.fit(*wanted)

    # -- your hands -----------------------------------------------------------------------------
    def input(self, owner: str, slug: str, events: list) -> None:
        """Clicks in order, and only the latest of a run of mouse moves: a slow app shouldn't fall behind your hand."""
        key = (owner, slug)
        app = self.apps.get(key)
        if not app or not app.running():
            return
        self.thaw(key)
        self.last_seen[key] = time.monotonic()
        queue = self.queues.setdefault(key, [])
        for event in events[:MAX_EVENTS]:
            if not isinstance(event, dict):
                continue
            if event.get("t") == "move" and queue and queue[-1].get("t") == "move":
                queue[-1] = event
            else:
                queue.append(event)
        if key not in self.pumps or self.pumps[key].done():
            self.pumps[key] = asyncio.create_task(self._pump(key, app))

    async def _pump(self, key: tuple[str, str], app: HiddenApp) -> None:
        queue = self.queues[key]
        while queue:
            event = queue.pop(0)
            try:
                await asyncio.to_thread(self._apply, app, event)
            except (OSError, ValueError, KeyError, TypeError):
                pass

    @staticmethod
    def _apply(app: HiddenApp, event: dict) -> None:
        kind = event.get("t")
        if kind in ("move", "down", "up", "wheel"):
            button = event.get("b") if event.get("b") in ("left", "right", "middle") else "left"
            app.mouse(kind, min(1.0, max(0.0, float(event.get("x", 0)))), min(1.0, max(0.0, float(event.get("y", 0)))), button, int(event.get("a", 0)))
        elif kind in ("keydown", "keyup"):
            app.key("down" if kind == "keydown" else "up", str(event.get("k", ""))[:12])

    # -- the AI's hands -------------------------------------------------------------------------
    async def hands(self, slug: str, args: dict, owner: str = LAPTOP) -> tuple[dict, list[dict] | None]:
        if slug not in SPECS:
            return {"ok": False, "error": "app must be blender, godot or obsidian"}, None
        key = (owner, slug)
        self.last_seen[key] = time.monotonic()
        await asyncio.to_thread(self.thaw, key)
        app = self.apps.get(key)
        if (not app or not await asyncio.to_thread(app.recover)) and not await self.open(owner, slug):
            return {"ok": False, "error": self.problem.get(key) or f"{SPECS[slug].name} isn't open"}, None
        app = self.apps[key]
        if args.get("action", "look") != "look":
            await asyncio.to_thread(self._hands, app, args)
            await asyncio.sleep(0.8)
        app.cached.clear()
        grabbed = await asyncio.to_thread(app.frame, 1280)
        if not grabbed:
            return {"ok": True}, None
        data, width, height, _ = grabbed
        scale = 1280 / max(width, height) if max(width, height) > 1280 else 1
        app.picture_size = (round(width * scale), round(height * scale))
        return {"ok": True, "picture": f"{app.picture_size[0]}x{app.picture_size[1]}"}, [{"media_type": "image/jpeg", "data": base64.b64encode(data).decode(), "width": app.picture_size[0], "height": app.picture_size[1]}]

    @staticmethod
    def _hands(app: HiddenApp, args: dict) -> None:
        action = str(args.get("action", "look"))
        if action == "look":
            return
        shown = getattr(app, "picture_size", None) or app.size()

        def at(x: str, y: str) -> tuple[float, float]:
            return float(args.get(x, 0)) / max(1, shown[0]), float(args.get(y, 0)) / max(1, shown[1])

        def click(fx: float, fy: float, button: str = "left") -> None:
            app.mouse("move", fx, fy)
            time.sleep(0.1)
            app.mouse("down", fx, fy, button)
            time.sleep(0.05)
            app.mouse("up", fx, fy, button)
        if action in ("click", "double_click", "right_click"):
            fx, fy = at("x", "y")
            click(fx, fy, "right" if action == "right_click" else "left")
            if action == "double_click":
                time.sleep(0.05)
                click(fx, fy)
        elif action == "drag":
            fx, fy, tx, ty = (*at("x", "y"), *at("to_x", "to_y"))
            app.mouse("move", fx, fy)
            app.mouse("down", fx, fy)
            for step in range(1, 9):
                app.mouse("move", fx + (tx - fx) * step / 8, fy + (ty - fy) * step / 8)
                time.sleep(0.03)
            app.mouse("up", tx, ty)
        elif action == "scroll":
            fx, fy = at("x", "y")
            app.mouse("wheel", fx, fy, amount=int(120 * float(args.get("amount", 1))))
        elif action == "type":
            for letter in str(args.get("text", ""))[:2000]:
                key = "Enter" if letter == "\n" else letter
                app.key("down", key)
                app.key("up", key)
                time.sleep(0.02)
        elif action == "key":
            parts = [{"ctrl": "Control", "control": "Control", "shift": "Shift", "alt": "Alt", "enter": "Enter", "esc": "Escape", "escape": "Escape", "tab": "Tab", "delete": "Delete", "backspace": "Backspace", "space": " "}.get(p.strip().lower(), p.strip()) for p in str(args.get("text", "")).split("+")]
            for part in parts:
                app.key("down", part)
            for part in reversed(parts):
                app.key("up", part)

    @staticmethod
    def _blender_run(app: HiddenApp, code: str) -> dict:
        with socket.create_connection(("127.0.0.1", app.port), timeout=10) as link:
            link.sendall(json.dumps({"type": "execute", "code": code, "strict_json": False}).encode() + b"\0")
            link.settimeout(120)
            answer = b""
            while not answer.endswith(b"\0"):
                part = link.recv(1 << 16)
                if not part:
                    break
                answer += part
        return json.loads(answer.rstrip(b"\0").decode("utf-8", "replace") or "{}")

    async def blender_ready(self, owner: str) -> bool:
        """Only Blender actions wait for its bridge. The preview can show as soon as the window exists."""
        key = (owner, "blender")
        self.last_seen[key] = time.monotonic()
        await asyncio.to_thread(self.thaw, key)
        if not owner and await asyncio.to_thread(self._port_busy, BLENDER_PORT):
            return True  # Blender may already be open on the host's screen.
        if not await self.open(owner, "blender"):
            return False
        port = self.apps[key].port
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if await asyncio.to_thread(self._port_busy, port):
                return True
            await asyncio.sleep(0.15)
        self.problem[key] = "Blender opened, but its connector did not answer."
        return False

    async def blender_code(self, owner: str, code: str) -> dict:
        key = (owner, "blender")
        if not await self.blender_ready(owner):
            return {"ok": False, "error": self.problem.get(key) or "Blender isn't open"}
        app = self.apps.get(key)
        if not app:
            return {"ok": False, "error": "Blender isn't open in Shared Canvas"}
        try:
            answer = await asyncio.to_thread(self._blender_run, app, code)
        except (OSError, ValueError) as e:
            return {"ok": False, "error": f"Blender didn't answer: {e}"}
        return {"ok": answer.get("status") == "ok", "result": str(answer.get("result") or answer.get("message") or answer)[:6000]}

    # -- the AI's MCP servers -------------------------------------------------------------------
    def wanted_by(self, text: str, tool_id: str | None) -> list[str]:
        text = text or ""
        return [slug for slug, spec in SPECS.items()
                if ((not NO_BLENDER.search(text) and not is_web_3d_work(text)
                     and (spec.tool_id == tool_id or blender_requested(text))) if slug == "blender"
                    else (spec.tool_id == tool_id or spec.wanted.search(text)))]

    def _server_config(self, slug: str, owner: str = LAPTOP) -> dict:
        if slug == "godot":
            if not GODOT_MCP.exists():
                raise RuntimeError(f"The Godot connector isn't at {GODOT_MCP}.")
            console = godot_console()
            if not console:
                raise RuntimeError("Godot isn't installed.")
            return {"name": "Godot", "command": "node", "args": [str(GODOT_MCP)], "env": {"GODOT_PATH": str(console)},
                    "when": GODOT_WANTED.pattern, "timeout": 180, "short": True, "compact_godot_log": True}
        env = {"CW_VAULT": str(self._notes_of(owner))} if self._own_notes(owner) else {}
        return {"name": "Obsidian", "command": sys.executable, "args": [str(Path(__file__).with_name("obsidian_mcp.py"))], "env": env, "when": OBSIDIAN_WANTED.pattern, "timeout": 60, "short": True}

    async def connect(self, slug: str) -> MCPServer:
        """The laptop's MCP server. It stops again after a while unused, because it takes memory."""
        await asyncio.to_thread(self.thaw, (LAPTOP, slug))
        if slug == "blender":
            return await self.blender.connect()
        name = SPECS[slug].name
        self.last_used[name] = time.monotonic()
        async with self._mcp_lock:
            server = self.mcp.servers.get(name)
            if server and not server.error and server.proc and server.proc.poll() is None:
                return server
            server = MCPServer(self._server_config(slug))
            await asyncio.to_thread(server.start)
            # The editor is already open in its tool: its own "open the editor" would put a second one on the screen.
            server.tools = [t for t in server.tools if t.get("name") != "launch_editor"]
            self.mcp.servers[name] = server
            asyncio.create_task(self._stop_when_idle(name))
            self._follow(LAPTOP, slug, server)
            return server

    def _follow(self, owner: str, slug: str, server: MCPServer) -> None:
        """A game it runs is a window of its own: it stays hidden and shows in the tool too."""
        app = self.apps.get((owner, slug))
        if app and server.proc:
            app.extra_pids.add(server.proc.pid)

    async def _stop_when_idle(self, name: str) -> None:
        while name in self.mcp.servers:
            await asyncio.sleep(60)
            if time.monotonic() - self.last_used.get(name, 0) > IDLE_SECONDS:
                async with self._mcp_lock:
                    server = self.mcp.servers.pop(name, None)
                    if server:
                        server.stop()
                return

    async def prepare_turn(self, slugs: list[str]) -> str:
        """Everything a request about these apps needs, on the laptop. Returns what the AI should be told."""
        if os.environ.get("CW_NO_BLENDER"):
            return ""
        notes = ""
        for slug in slugs:
            spec = SPECS[slug]
            if slug == "pen":  # its connector runs on its own, from Settings
                self.warm_editor(LAPTOP, slug)
                notes += spec.prompt
                continue
            if spec.name in self.turned_off():
                notes += f"\n\nThe person turned {spec.name}'s connector off in Settings, so you can't use it. Tell them, if it matters."
                continue
            self.last_used[spec.name] = time.monotonic()
            try:
                if slug != "obsidian":
                    self.warm_editor(LAPTOP, slug)
                server = await self.connect(slug)
                self._follow(LAPTOP, slug, server)
                notes += spec.prompt
            except Exception as e:
                notes += f"\n\n{spec.name} couldn't be connected: {e}"
        return notes

    async def prepare_person(self, owner: str, slugs: list[str]) -> str:
        """The same for someone's own copies. Their AI works in their folder, and nowhere else."""
        if os.environ.get("CW_NO_BLENDER"):
            return ""
        notes = ""
        manager = self.person_mcp.setdefault(owner, MCPManager())
        for slug in slugs:
            spec = SPECS[slug]
            if slug == "pen":
                continue  # the host's own Pen isn't shared
            try:
                if slug == "godot":
                    # Resolve the project before the connector can act on it.
                    await asyncio.to_thread(self.app, owner, slug)
                if slug != "obsidian":
                    self.warm_editor(owner, slug)
                if slug == "blender":
                    notes += PERSON_BLENDER_PROMPT
                    continue
                server = manager.servers.get(spec.name)
                if not (server and not server.error and server.proc and server.proc.poll() is None):
                    server = MCPServer({**self._server_config(slug, owner), "guest": True})
                    await asyncio.to_thread(server.start)
                    server.tools = [t for t in server.tools if t.get("name") != "launch_editor"]
                    manager.servers[spec.name] = server
                self._follow(owner, slug, server)
                notes += spec.prompt
                if slug == "godot":
                    notes += f" The project is at {self._project_of(owner)}. Only work inside that folder."
            except Exception as e:
                notes += f"\n\n{spec.name} couldn't be connected: {e}"
        return notes

    def path_problem(self, owner: str, args: dict) -> str:
        """Paths an AI hands to someone's own connector have to be in their own folder."""
        home = self.root.joinpath(owner_key(owner or None)).resolve()
        project = None
        for name, value in (args or {}).items():
            if isinstance(value, str) and re.search(r"path|directory|dir$", name, re.I):
                if name.lower() == "projectpath":
                    project = Path(value)
                candidate = Path(value) if Path(value).is_absolute() else (project or home) / value
                try:
                    resolved = candidate.resolve()
                except OSError:
                    return f"{value} isn't allowed"
                if resolved != home and home not in resolved.parents:
                    return "That's outside your own folder."
        return ""

    @asynccontextmanager
    async def refresh_godot_after(self, owner: str, name: str, args: dict):
        """Let the hidden editor rescan when its connector changes the open project."""
        key = (owner, "godot")
        app = self.apps.get(key)
        project = args.get("projectPath")
        should_refresh = (name.startswith("mcp__Godot__") and name.split("__", 2)[-1] in GODOT_WRITES
                          and app and key not in self.opening and "--path" in app.command
                          and isinstance(project, str) and Path(project) == self._project_of(owner))
        if should_refresh and not await asyncio.to_thread(app.application_focus, False):
            raise RuntimeError("Godot is busy. Try the edit again when the editor responds.")
        try:
            yield
        finally:
            if should_refresh:
                await asyncio.to_thread(app.application_focus, True)

    # -- taking your work with you --------------------------------------------------------------
    def _project_of(self, owner: str) -> Path:
        app = self.apps.get((owner, "godot"))
        if app and "--path" in app.command:
            return Path(app.command[app.command.index("--path") + 1])
        for choice in self.choices(owner, "godot"):
            if choice["path"] != "new":
                return Path(choice["path"])
        raise ValueError("Open a game first.")

    def package(self, owner: str, slug: str) -> Path:
        """A file of what they made, to keep or share."""
        if slug == "godot":
            return zip_folder(self._project_of(owner), {".godot", "web"})
        if slug == "obsidian":
            if self._own_notes(owner):
                return zip_folder(self._notes_of(owner))
            return zip_folder(Path(obsidian_vaults()[0]["path"]), {".trash"})
        if slug == "blender":
            app = self.apps.get((owner, slug))
            if not app or not app.running():
                raise ValueError("Open Blender first, so it can save what you've made.")
            scene = self.folder(owner, "blender") / "scene.blend"
            self._blender_run(app, f"import bpy\nbpy.ops.wm.save_as_mainfile(filepath={str(scene)!r}, copy={not owner})\nresult = {{}}")
            if not scene.exists():
                raise ValueError("Blender didn't save the file.")
            out = Path(tempfile.mkdtemp(prefix="cw-pack-")) / "scene.blend"
            shutil.copy2(scene, out)
            return out
        raise ValueError("That can't be downloaded.")

    @staticmethod
    def _godot_version(console: Path) -> tuple[str, str]:
        found = subprocess.run([str(console), "--version"], capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0).stdout.strip().splitlines()[-1]
        parts = found.split(".")  # 4.7.2.stable.official.xyz
        return ".".join(parts[:4]), "-".join((".".join(parts[:3]), parts[3]))

    def _get_templates(self, say) -> None:
        """Godot's web parts, once. They only come as a large bundle, and only a little of it is kept."""
        import httpx
        short, tag = self._godot_version(godot_console())
        target = Path(os.environ.get("APPDATA", "")) / "Godot" / "export_templates" / short
        if (target / "web_nothreads_release.zip").exists():
            return
        target.mkdir(parents=True, exist_ok=True)
        url = f"https://github.com/godotengine/godot/releases/download/{tag}/Godot_v{tag}_export_templates.tpz"
        bundle = Path(tempfile.mkdtemp(prefix="cw-templates-")) / "templates.tpz"
        say("Getting Godot's web parts, about 1 GB, this once…")
        try:
            with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(120, connect=20)) as reply:
                reply.raise_for_status()
                total, done, told = int(reply.headers.get("content-length") or 0), 0, 0
                with bundle.open("wb") as out:
                    for chunk in reply.iter_bytes(1 << 20):
                        out.write(chunk)
                        done += len(chunk)
                        if total and done * 100 // total >= told + 20:
                            told = done * 100 // total
                            say(f"Getting Godot's web parts: {told}%")
            with zipfile.ZipFile(bundle) as pack:
                for name in pack.namelist():
                    if Path(name).name.startswith(("web_nothreads", "version.txt")):
                        (target / Path(name).name).write_bytes(pack.read(name))
        finally:
            shutil.rmtree(bundle.parent, ignore_errors=True)

    def export_web(self, owner: str, say) -> tuple[str, Path]:
        """Builds their game so it plays in a phone's browser. Returns its name and a zip of it."""
        project = self._project_of(owner)
        console = godot_console()
        if not console:
            raise ValueError("Godot isn't installed.")
        self._get_templates(say)
        say("Building your game…")
        presets = project / "export_presets.cfg"
        existing = presets.read_text("utf-8") if presets.exists() else ""
        if 'platform="Web"' not in existing:
            index = len(re.findall(r"^\[preset\.\d+\]", existing, re.M))
            presets.write_text(existing + WEB_PRESET.format(index=index), "utf-8")
        name = re.sub(r"[^\w-]+", "-", project.name).strip("-") or "game"
        out = self.games_folder(owner) / name
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        flags = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
        # A first build has to import the project's files, which an editor that's never opened it hasn't done.
        subprocess.run([str(console), "--headless", "--path", str(project), "--import"], capture_output=True, timeout=600, creationflags=flags)
        done = subprocess.run([str(console), "--headless", "--path", str(project), "--export-release", "Web", str(out / "index.html")], capture_output=True, text=True, timeout=900, creationflags=flags)
        if not (out / "index.html").exists():
            tail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
            raise ValueError("Godot couldn't build it: " + " ".join(tail)[:300])
        return name, zip_folder(out)
