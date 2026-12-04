"""Practice runs that make training data for the computer-use model, on the laptop's real screen, with safety rules in code.

The small vision model works through browsing tasks (search YouTube, open a channel's newest video, pick a Netflix profile
and search, open a Wikipedia article). Each step's screenshot, prompt and action is kept, and only runs that really
finished (checked from the browser's address bar) go into the dataset, plus a last example of saying it's done.

Rules, checked before every action, not left to the model: only click, scroll, type, a few safe keys and wait; only
YouTube, Netflix and Wikipedia (leaving them ends the run); never a button like sign in/out, delete, buy, rent, subscribe,
like, share, download, account, settings or profiles management; never typing into a password box or the browser's address
bar. Any real mouse or keyboard use by a person stops everything at once, and so does the mouse in the top-left corner.

On the real screen it uses ONE browser window for the whole run (closed at the end) and shows the app's AI cursor and
glowing border. With --private it practises in a hidden browser instead and never touches the mouse, keyboard or screen
(that browser isn't signed in to anything, so Netflix tasks are left out).

Run with the backend's Python: python -m app.cu_practice --minutes 60 [--private]
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, unquote_plus, urlparse

import httpx

from .agent import COMPUTER_TOOL

DATA = Path(os.environ.get("CW_BIG_DATA") or Path.home() / "SharedCanvasData") / "training"
RUNTIME = Path(os.environ.get("LOCALAPPDATA", "")) / "SharedCanvas" / "runtime" / "b12081" / "cuda" / "llama-server.exe"
PORT = 8188
ALLOWED = ("youtube.com", "netflix.com", "wikipedia.org")
SAFE_KEYS = {"enter", "tab", "escape", "esc", "backspace", "up", "down", "left", "right", "pagedown", "pageup", "space", "home", "end"}
ACTIONS_OK = {"click", "double_click", "scroll", "type", "key", "wait"}
BLOCKED = re.compile(r"sign ?(in|out|up)|log ?(in|out)|delete|remove|\bbuy\b|purchase|\brent\b|\bpay\b|\bsubscribe\b|unsubscribe|\bjoin\b|\blike\b|dislike|"
                     r"\bshare\b|download|account|setting|manage profile|edit profile|add profile|transfer profile|report|cancel|password|"
                     r"\bsave\b|thanks|membership|create|upload|\bpost\b|comment", re.I)
MAX_STEPS = 14
REPEATS = 3  # the same action this many times in a row means it's stuck
SYSTEM = ("You use the computer for the person. Each turn you get their task, the steps already taken, the newest screenshot, and "
          "a list of the numbered boxes drawn on it. Answer with exactly one computer action that moves the task forward: click a "
          "numbered box with element, or point with x and y on a 0-1000 grid over the screenshot (0,0 top left, 1000,1000 bottom right). "
          "To search, click the search box, type the words, then press enter. When the task is finished, don't call a tool: say "
          "in one short sentence what's on screen now.")
TOOL = {**COMPUTER_TOOL, "description": COMPUTER_TOOL["description"] + " x and y are on a 0-1000 grid over the screenshot."}
TOOLS = [{"type": "function", "function": TOOL}]
# Pointing only (no element): for targets the box scan doesn't list, where the model would otherwise name a box anyway.
POINT_TOOLS = [{"type": "function", "function": {**TOOL, "parameters": {
    "type": "object", "required": ["action", "x", "y"],
    "properties": {"action": {"type": "string", "enum": ["click"]}, "x": TOOL["parameters"]["properties"]["x"],
                   "y": TOOL["parameters"]["properties"]["y"]}}}}]

YOUTUBE_SEARCHES = ["max blade", "lofi hip hop", "how to make pancakes", "minecraft speedrun", "blender donut tutorial", "godot beginner tutorial",
                    "cyberpunk 2077 trailer", "funny cat videos", "python tutorial", "piano cover", "space documentary", "guitar lesson",
                    "mr beast", "markiplier", "helluva boss", "hazbin hotel", "nature sounds", "chess openings", "drawing tutorial", "rubiks cube"]
YOUTUBE_CHANNELS = ["Max Blade", "MrBeast", "Markiplier", "Vivziepop", "Kurzgesagt", "Mark Rober", "Blender Guru", "Brackeys"]
NETFLIX_SEARCHES = ["cyberpunk", "stranger things", "arcane", "one piece", "wednesday", "the witcher", "squid game", "castlevania"]
WIKI_TOPICS = ["Honey bee", "Blender (software)", "Godot (game engine)", "Netflix", "Cyberpunk 2077", "Moon", "Python (programming language)", "Volcano"]


def say(**fields) -> None:
    print(json.dumps(fields), flush=True)


def tasks(profile: str, only: str = "", signed_in: bool = True):
    """An endless, shuffled mix of tasks, each with where it starts and how to tell it's done."""
    # A plan is the order of steps for guided practice: ("find", what) has the model find it on the screen and click it,
    # ("point", what) has it point with x and y (for things the box scan misses), ("type", words), ("key", key) and
    # ("scroll", direction) are done as they are, and an ("if", test, step) step only runs when test(url, boxes) holds.
    pool = []
    search_yt = lambda q: [("find", "the Search box at the top of YouTube"), ("type", q), ("key", "enter")]
    for q in YOUTUBE_SEARCHES:
        pool.append({"task": f"Search YouTube for {q}", "start": "https://www.youtube.com/", "plan": search_yt(q),
                     "done": lambda u, h, q=q: "youtube.com/results" in u and _query(u, "search_query") == q})
    for c in YOUTUBE_CHANNELS:
        pool.append({"task": f"On YouTube, find {c}'s channel and open their latest video", "start": "https://www.youtube.com/",
                     "plan": [*search_yt(c), ("find", f"the name of the channel {c} in the results (the channel itself, not a video)"),
                              ("find", "the Videos tab on the channel page"), ("scroll", "down"),
                              ("point", "the middle of the thumbnail picture of the first video in the grid of videos (the top left one, the newest)")],
                     "done": lambda u, h: "youtube.com/watch" in u and any("/@" in x or "/channel/" in x for x in h)})
    # The "Who's watching?" heading isn't always a box of its own; the profile buttons are.
    who = lambda u, boxes: any(re.search(rf"who.?s watching|manage profiles|^\[\d+\] Button \"{re.escape(profile)}\"", b, re.I) for b in boxes)
    for q in NETFLIX_SEARCHES:
        pool.append({"task": f"On Netflix, choose {profile}'s profile if it asks who's watching, then search for {q}",
                     "start": "https://www.netflix.com/browse",
                     "plan": [("if", who, ("find", f"the profile named {profile}, or the first profile if none has that name")),
                              ("point", "the Search button (magnifying glass) at the top right of Netflix"), ("type", q)],
                     "done": lambda u, h, q=q: "netflix.com/search" in u and _query(u, "q") == q})
    for t in WIKI_TOPICS:
        slug = t.replace(" ", "_").lower()
        pool.append({"task": f"On Wikipedia, search for {t} and open its article", "start": "https://en.wikipedia.org/wiki/Main_Page",
                     "plan": [("find", "the Search Wikipedia box at the top"), ("type", t), ("key", "enter"),
                              ("if", lambda u, boxes: "/wiki/" not in u or "search" in u.lower(), ("find", f"the link to the article titled {t}"))],
                     "done": lambda u, h, slug=slug: unquote_plus(urlparse(u).path).lower() == f"/wiki/{slug}"})
    if not signed_in:  # the private browser isn't signed in to Netflix
        pool = [t for t in pool if "netflix.com" not in t["start"]]
    if only:
        pool = [t for t in pool if re.search(only, t["task"], re.I)] or pool
    while True:
        random.shuffle(pool)
        yield from pool


EDGE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
APP_ROOTS = (Path(__file__).resolve().parent.parent, Path.home() / "Shared Canvas" / "backend")  # this copy, then the installed app


def _query(url: str, key: str) -> str:
    return " ".join(parse_qs(urlparse(url).query).get(key, [""])[0].lower().split())


def _apart(fn, missing=""):
    """Screen-reader calls on a thread of their own: finishing one on the main thread breaks the next box scan there."""
    def run(*args):
        box = {}
        worker = threading.Thread(target=lambda: box.update(value=fn(*args)), daemon=True)
        worker.start()
        worker.join(15)
        return box.get("value", missing)  # a check that hangs counts as nothing found
    return run


@_apart
def browser_url() -> str:
    """The address in the browser window in front, read the way a screen reader would. "" if it isn't a browser."""
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        top = auto.GetForegroundControl()  # the window in front is already a top-level one
        if not top or not re.search(r"Edge|Chrome|Firefox", top.Name or "") and top.ClassName not in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
            return ""
        bar = top.EditControl(searchDepth=12, RegexName=r"(?i)address|search or enter")
        try:
            value = bar.GetValuePattern().Value if bar.Exists(0.5, 0.1) else ""
        except Exception:
            value = ""
    if value and not value.startswith("http"):
        value = "https://" + value
    return value


def allowed(url: str) -> bool:
    host = urlparse(url).hostname or ""
    return any(host == d or host.endswith("." + d) for d in ALLOWED)


@_apart
def name_at(x: int, y: int) -> str:
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        control = auto.ControlFromPoint(x, y)
        return f"{control.Name or ''} {control.ControlTypeName or ''}" if control else ""


def _typing_refusal() -> str:
    """Why typing now would go somewhere it shouldn't: a password box, or the browser's own address bar (where a search
    for "Max Blade" turns into a Bing search). "" if it's fine."""
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        control = auto.GetFocusedControl()
        try:
            if not control or control.IsPassword:
                return "won't type into a password box"
            if control.ControlTypeName == "EditControl" and re.search(r"address and search bar|search or enter|address bar", control.Name or "", re.I):
                return "won't type into the browser's address bar (click the site's own search box first)"
        except Exception:
            return "can't tell where the typing would go"
    return ""


typing_refusal = _apart(_typing_refusal, missing="can't tell where the typing would go")


def inside(point, rect) -> bool:
    return bool(rect) and rect[0] <= point[0] < rect[2] and rect[1] <= point[1] < rect[3]


def _app_json(name: str) -> dict:
    for root in APP_ROOTS:
        try:
            return json.loads((root / name).read_text("utf-8"))
        except (OSError, ValueError):
            continue
    return {}


class Stop(Exception):
    pass


class PersonWatch:
    """Stops everything the moment a person uses the mouse or keyboard. Windows keeps the time of the last input; any change
    to it while the model isn't clicking or typing (and a moment after, for its last events) is a person."""

    def __init__(self, computer, on_person) -> None:
        self.computer, self.on_person = computer, on_person
        self._off = threading.Event()

    @staticmethod
    def _last_input() -> int:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        ctypes.WinDLL("user32").GetLastInputInfo(ctypes.byref(info))
        return info.dwTime

    def arm(self) -> None:
        def watch():
            seen = self._last_input()
            while not self._off.wait(0.1):
                now = self._last_input()
                if now != seen:
                    seen = now
                    if not self.computer.ai_is_injecting():
                        self.on_person()
                        return
        threading.Thread(target=watch, daemon=True).start()

    def disarm(self) -> None:
        self._off.set()


# -- where practice happens --------------------------------------------------------------------------------------------
# Both screens give the same thing: a screenshot (JPEG, width, height), the numbered boxes listed and drawn on it, the
# page address, and a way to do one checked action. Training rows look the same either way.

class DesktopScreen:
    """The laptop's real screen, in ONE Edge window that the run opens, reuses for every task, and closes at the end. The
    app's AI cursor and glowing border show while it practises, and any mouse or keyboard use by a person stops it."""
    private = False

    def __init__(self, on_person) -> None:
        from .computer import Computer
        from .overlay import create_overlay
        cfg, settings = _app_json("config.json"), _app_json("data/settings.json")
        self.overlay = create_overlay(cfg.get("computer_overlay", True), exclude_from_capture=cfg.get("overlay_exclude_from_capture", False),
                                      hide_cursor=cfg.get("overlay_replaces_cursor", True), hologram=False)  # no walking figure: it would slow every click
        self.overlay.set_border(settings.get("border"))
        self.computer = Computer(marks=True, overlay=self.overlay)
        self.watch = PersonWatch(self.computer, on_person)
        self.hwnd = 0

    # the one window
    @staticmethod
    def _user32():
        import ctypes
        return ctypes.WinDLL("user32")

    def _edge_windows(self) -> list[int]:
        import ctypes
        from ctypes import wintypes
        user32, found = self._user32(), []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            title, cls = ctypes.create_unicode_buffer(300), ctypes.create_unicode_buffer(80)
            user32.GetWindowTextW(hwnd, title, 300)
            user32.GetClassNameW(hwnd, cls, 80)
            if user32.IsWindowVisible(hwnd) and cls.value == "Chrome_WidgetWin_1" and "Edge" in title.value:
                found.append(hwnd)
            return True

        user32.EnumWindows(each, 0)
        return found

    def alive(self) -> bool:
        return bool(self.hwnd) and bool(self._user32().IsWindow(self.hwnd))

    def focus(self) -> None:
        """Windows won't let a window jump in front of the app that has focus (often Shared Canvas itself), so it's brought
        forward the way a program it belongs to would; maximized, the way the training screenshots look."""
        import ctypes
        user32 = self._user32()
        if not self.alive():
            return
        front = user32.GetForegroundWindow()
        if front != self.hwnd:
            mine = ctypes.WinDLL("kernel32").GetCurrentThreadId()
            theirs = user32.GetWindowThreadProcessId(front, None)
            user32.AttachThreadInput(mine, theirs, True)
            user32.ShowWindow(self.hwnd, 3)
            user32.BringWindowToTop(self.hwnd)
            user32.SetForegroundWindow(self.hwnd)
            user32.AttachThreadInput(mine, theirs, False)
            time.sleep(0.5)
        elif not user32.IsZoomed(self.hwnd):
            user32.ShowWindow(self.hwnd, 3)
            time.sleep(0.5)

    def in_front(self) -> bool:
        if self.alive() and self._user32().GetForegroundWindow() != self.hwnd:
            self.focus()  # a notification can take focus for a moment
        return self.alive() and self._user32().GetForegroundWindow() == self.hwnd

    def rect(self) -> tuple[int, int, int, int] | None:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        if not self.alive() or not self._user32().GetWindowRect(self.hwnd, ctypes.byref(r)):
            return None
        return r.left, r.top, r.right, r.bottom

    def start(self) -> None:
        self.watch.arm()
        self.overlay.activate("AI is practising")

    def open(self, url: str) -> None:
        if self.alive():  # same window, same tab: go there through the address bar
            self.focus()
            for action, args in (("key", {"keys": "ctrl+l"}), ("type", {"text": url}), ("key", {"keys": "delete"}), ("key", {"keys": "enter"})):
                self.computer._act_marked(action, {"action": action, **args})  # delete drops any address the bar fills in by itself
                time.sleep(0.2)
            time.sleep(4)
            return
        before = set(self._edge_windows())
        if EDGE.is_file():
            subprocess.Popen([str(EDGE), "--new-window", url], creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            webbrowser.open(url)
        for _ in range(40):
            time.sleep(0.25)
            new = [h for h in self._edge_windows() if h not in before]
            if new:
                self.hwnd = new[0]
                break
        self.focus()
        time.sleep(5)

    def close(self) -> None:
        """Close the window the run opened (with every tab in it), and put the overlay away."""
        self.watch.disarm()
        self.overlay.deactivate()
        if self.alive():
            self._user32().PostMessageW(self.hwnd, 0x0010, 0, 0)  # WM_CLOSE
            time.sleep(2)
            if self.alive():
                say(stage="note", text="the practice browser window didn't close by itself")
        self.hwnd = 0

    # seeing and acting
    def url(self) -> str:
        return browser_url() if self.in_front() else ""

    def look(self, marks: bool = True) -> dict:
        self.computer.marks = marks
        try:
            shot = self.computer._screenshot()
        finally:
            self.computer.marks = True
        if self.computer.scan_error:
            raise RuntimeError(f"couldn't find the boxes: {self.computer.scan_error}")
        window = self.rect()
        kept = [(line, e) for line, e in zip(shot["elements"], self.computer.elements.values()) if inside(e.center, window)]
        return {"jpeg": base64.b64decode(shot["data"]), "width": shot["width"], "height": shot["height"],
                "boxes": [line for line, _ in kept][:100], "elements": {e.id: e for _, e in kept}}

    def point(self, shot: dict, x: float, y: float) -> tuple[dict, str, bool]:
        """Grid 0-1000 → (the action's x, y in screenshot pixels, what's there, whether it's inside the browser)."""
        px, py = x / 1000 * shot["width"], y / 1000 * shot["height"]
        sx, sy = self.computer._to_screen({"x": px, "y": py})
        return {"x": px, "y": py}, name_at(sx, sy), inside((sx, sy), self.rect())

    def typing_refusal(self) -> str:
        return typing_refusal()

    def act(self, real: dict) -> None:
        self.computer._act_marked(real["action"], real)

    def ai_is_injecting(self) -> bool:
        return self.computer.ai_is_injecting()


CLICKABLE_JS = r"""
() => {
  const sel = 'a[href],button,input:not([type=hidden]),textarea,select,[role=button],[role=link],[role=tab],[role=menuitem],' +
              '[role=option],[role=checkbox],[role=combobox],[role=searchbox],[contenteditable=true]';
  const roleOf = el => {
    const r = (el.getAttribute('role') || '').toLowerCase(), t = el.tagName.toLowerCase();
    if (r === 'tab') return 'TabItem';
    if (r === 'combobox') return 'ComboBox';
    if (r === 'searchbox' || t === 'textarea' || el.isContentEditable || (t === 'input' && !/^(button|submit|checkbox|radio|image|reset)$/.test(el.type))) return 'Edit';
    if (r === 'checkbox' || (t === 'input' && el.type === 'checkbox')) return 'CheckBox';
    if (r === 'menuitem') return 'MenuItem';
    if (r === 'option') return 'ListItem';
    if (r === 'link' || t === 'a') return 'Hyperlink';
    return 'Button';
  };
  const out = [], seen = new Set(), W = innerWidth, H = innerHeight;
  for (const el of document.querySelectorAll(sel)) {
    const b = el.getBoundingClientRect();
    if (b.width < 6 || b.height < 6 || b.right <= 0 || b.bottom <= 0 || b.left >= W || b.top >= H) continue;
    const cx = Math.min(W - 1, Math.max(0, b.left + b.width / 2)), cy = Math.min(H - 1, Math.max(0, b.top + b.height / 2));
    const hit = document.elementFromPoint(cx, cy);
    if (!hit || !(el === hit || el.contains(hit) || hit.contains(el))) continue;  // covered by something else
    const name = (el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('alt') || el.getAttribute('placeholder')
                  || el.innerText || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 70);
    const role = roleOf(el);
    if (!name && role !== 'Edit') continue;
    const key = [b.left, b.top, b.right, b.bottom].map(Math.round).join(',');
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({role, name, rect: [Math.max(0, b.left), Math.max(0, b.top), Math.min(W, b.right), Math.min(H, b.bottom)].map(Math.round)});
    if (out.length >= 90) break;
  }
  return out;
}
"""

NAME_AT_JS = r"""
([x, y]) => {
  let el = document.elementFromPoint(x, y);
  if (!el) return '';
  const c = el.closest('a,button,[role=button],[role=link],[role=tab],input,textarea') || el;
  return ((c.getAttribute('aria-label') || c.getAttribute('title') || c.innerText || '') + ' ' + c.tagName).replace(/\s+/g, ' ').trim().slice(0, 120);
}
"""

FOCUS_JS = r"""
() => {
  const a = document.activeElement;
  if (!a || a === document.body || a === document.documentElement) return 'none';
  if (a.type === 'password') return 'password';
  return 'ok';
}
"""

PLAYWRIGHT_KEYS = {"enter": "Enter", "tab": "Tab", "escape": "Escape", "esc": "Escape", "backspace": "Backspace", "up": "ArrowUp",
                   "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight", "pagedown": "PageDown", "pageup": "PageUp",
                   "space": "Space", "home": "Home", "end": "End"}


class PrivateScreen:
    """Private practice: a hidden (headless) Edge that never touches the real mouse, keyboard or screen, so the laptop
    stays free to use while it learns. It has its own blank profile, signed in to nothing (so no Netflix)."""
    private = True
    # Pages are laid out like a full-HD screen and the screenshot scaled down to 1280 wide, the same way the real screen's
    # are, so a page looks the same (and things sit in the same places) in both kinds of practice.
    WIDTH, HEIGHT = 1920, 1080
    SCALE = 1280 / 1920

    def __init__(self) -> None:
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(channel="msedge", headless=True)
        probe = self.browser.new_page()
        agent = probe.evaluate("navigator.userAgent").replace("HeadlessEdg", "Edg").replace("HeadlessChrome", "Chrome")
        probe.close()
        self.context = self.browser.new_context(viewport={"width": self.WIDTH, "height": self.HEIGHT}, user_agent=agent, locale="en-US")
        self.page = self.context.new_page()
        self.elements: dict = {}
        self.pointer: tuple[float, float] | None = None  # where the AI last clicked, in page pixels (for the live view)
        self._cursor = None

    def start(self) -> None:
        pass

    def open(self, url: str) -> None:
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception:
            pass  # a slow page still shows what it has; the address check says whether it got there
        time.sleep(3)

    def in_front(self) -> bool:
        return True

    def close(self) -> None:
        try:
            self.browser.close()
        finally:
            self._pw.stop()

    def url(self) -> str:
        try:  # page.url can lag behind YouTube's in-page navigation; the page's own address doesn't
            return self.page.evaluate("location.href")
        except Exception:
            return self.page.url

    def look(self, marks: bool = True) -> dict:
        from PIL import Image

        from .desktop import Element, draw_marks
        img = Image.open(io.BytesIO(self.page.screenshot(type="jpeg", quality=90))).convert("RGB")
        img = img.resize((round(img.width * self.SCALE), round(img.height * self.SCALE)), Image.LANCZOS)
        found = self.page.evaluate(CLICKABLE_JS)
        self.elements = {i + 1: Element(i + 1, f["role"], f["name"], tuple(f["rect"])) for i, f in enumerate(found)}  # page pixels
        if marks:
            img = draw_marks(img, list(self.elements.values()), self.SCALE, (0, 0))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        return {"jpeg": buf.getvalue(), "width": img.width, "height": img.height, "elements": dict(self.elements),
                "boxes": [f'[{e.id}] {e.role} "{e.name}"' if e.name else f"[{e.id}] {e.role}" for e in self.elements.values()]}

    def point(self, shot: dict, x: float, y: float) -> tuple[dict, str, bool]:
        """Grid 0-1000 → (x, y in screenshot pixels, what's there, whether it's on the page)."""
        px, py = x / 1000 * shot["width"], y / 1000 * shot["height"]
        gx, gy = px / self.SCALE, py / self.SCALE
        ok = 0 <= gx < self.WIDTH and 0 <= gy < self.HEIGHT
        return {"x": px, "y": py}, (self.page.evaluate(NAME_AT_JS, [gx, gy]) if ok else ""), ok

    def typing_refusal(self) -> str:
        state = self.page.evaluate(FOCUS_JS)
        return {"password": "won't type into a password box", "none": "nothing is selected to type into"}.get(state, "")

    def act(self, real: dict) -> None:
        from .computer import scroll_clicks
        action, mouse = real["action"], self.page.mouse
        if action in ("click", "double_click") or (action == "scroll" and ("x" in real or "element" in real)):
            if real.get("element") is not None:
                x, y = self.elements[int(real["element"])].center  # already page pixels
            else:
                x, y = float(real["x"]) / self.SCALE, float(real["y"]) / self.SCALE  # screenshot → page pixels
            self.pointer = (x, y)
            if action == "click":
                mouse.click(x, y)
            elif action == "double_click":
                mouse.dblclick(x, y)
            else:
                mouse.move(x, y)
        if action == "type":
            self.page.keyboard.type(str(real.get("text", "")), delay=15)
        elif action == "key":
            self.page.keyboard.press(PLAYWRIGHT_KEYS[str(real.get("keys", "")).lower().replace(" ", "")])
        elif action == "scroll":
            clicks, _ = scroll_clicks(real)
            mouse.wheel(0, -clicks * 120)
        elif action == "wait":
            time.sleep(min(float(real.get("seconds", 1) or 1), 10))

    def ai_is_injecting(self) -> bool:
        return False

    def save_live(self, path: Path, status: str = "") -> None:
        """For the person watching (never shown to the model): the hidden page as it is now, with the app's AI cursor
        drawn where it last clicked, saved over `path` after every step."""
        from PIL import Image, ImageDraw

        from .overlay import CURSOR_BOX, TIP, _render_cursor
        try:
            img = Image.open(io.BytesIO(self.page.screenshot(type="jpeg", quality=80))).convert("RGB")
            img = img.resize((round(img.width * self.SCALE), round(img.height * self.SCALE)), Image.LANCZOS)
            if self.pointer:
                if self._cursor is None:
                    cur = _render_cursor()
                    self._cursor = cur.resize((round(cur.width * 0.6), round(cur.height * 0.6)), Image.LANCZOS)
                tip = TIP * self._cursor.width / CURSOR_BOX
                x, y = self.pointer[0] * self.SCALE, self.pointer[1] * self.SCALE
                img.paste(self._cursor, (round(x - tip), round(y - tip)), self._cursor)
            if status:
                d = ImageDraw.Draw(img)
                d.rounded_rectangle([8, img.height - 34, 16 + 7 * len(status), img.height - 8], 8, fill=(20, 20, 30))
                d.text((14, img.height - 28), status, fill=(255, 255, 255))
            tmp = path.with_suffix(".tmp.jpg")
            img.save(tmp, "JPEG", quality=80)
            os.replace(tmp, path)
        except Exception:
            pass  # a picture for watching; never worth stopping practice over


class Practice:
    def __init__(self, out: Path, model: Path, mmproj: Path, profile: str, private: bool = False) -> None:
        self.out, self.model, self.mmproj, self.profile = out, model, mmproj, profile
        (out / "img").mkdir(parents=True, exist_ok=True)
        self.stopped = threading.Event()
        self.screen = PrivateScreen() if private else DesktopScreen(
            lambda: (self.stopped.set(), say(stage="stopped", why="a person used the mouse or keyboard")))
        self.server: subprocess.Popen | None = None
        self.mode = "guided"
        self.only = ""
        self.client = httpx.Client(timeout=120)

    # -- the model -------------------------------------------------------------------------------------------------
    def start_model(self) -> None:
        self.server = subprocess.Popen([str(RUNTIME), "-m", str(self.model), "--mmproj", str(self.mmproj), "--port", str(PORT),
                                        "--host", "127.0.0.1", "-ngl", "99", "-c", "16384", "--jinja"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(90):
            try:
                if self.client.get(f"http://127.0.0.1:{PORT}/health", timeout=2).json().get("status") == "ok":
                    return
            except Exception:
                pass
            time.sleep(1)
        raise SystemExit("The model didn't start")

    def ask(self, prompt: str, jpeg: bytes, warmth: float, tools: list | None = None) -> tuple[dict | None, str]:
        reply = self.client.post(f"http://127.0.0.1:{PORT}/v1/chat/completions", json={
            "temperature": warmth, "max_tokens": 160, "tools": tools or TOOLS, "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}]}]}).json()
        message = reply["choices"][0]["message"]
        calls = message.get("tool_calls") or []
        if not calls:
            return None, (message.get("content") or "").strip()
        try:
            return json.loads(calls[0]["function"]["arguments"]), ""
        except (ValueError, KeyError):
            return {}, ""

    # -- one run ---------------------------------------------------------------------------------------------------
    def check(self, args: dict, shot: dict) -> tuple[dict, str]:
        """The action in the screen's own terms (x, y in screenshot pixels), or a reason it isn't allowed."""
        action = str(args.get("action", ""))
        if action not in ACTIONS_OK:
            return {}, f"{action or 'nothing'} isn't allowed in practice"
        real = {k: v for k, v in args.items() if k in ("action", "element", "text", "keys", "direction", "amount", "seconds")}
        if action in ("click", "double_click") or (action == "scroll" and ("x" in args or "element" in args)):
            if args.get("element") is not None:
                try:
                    element = shot["elements"].get(int(re.sub(r"\D", "", str(args["element"])) or -1))
                except ValueError:
                    element = None
                if element is None:
                    return {}, f"there's no box {args['element']} in the browser"
                real["element"] = element.id
                target = f"{element.name or ''} {element.role or ''}"
            elif "x" in args and "y" in args:
                xy, target, ok = self.screen.point(shot, float(args["x"]), float(args["y"]))
                if not ok:
                    return {}, "that's outside the browser"
                real.update(xy)
            elif action == "scroll":
                target = ""
            else:
                return {}, "a click needs a box or a point"
            if BLOCKED.search(target):
                return {}, f"won't press “{target.strip()[:60]}”"
        if action == "type":
            text = str(args.get("text", ""))
            if not text or len(text) > 80:
                return {}, "won't type that here"
            refusal = self.screen.typing_refusal()
            if refusal:
                return {}, refusal
        if action == "key":
            keys = str(args.get("keys", "")).lower().replace(" ", "")
            if keys not in SAFE_KEYS:
                return {}, f"won't press {keys}"
        return real, ""

    @staticmethod
    def prompt(task: dict, steps: list, shot: dict) -> str:
        history = "\n".join(f"{i + 1}. {s['said']}" for i, s in enumerate(steps)) or "none"
        return (f"Task: {task['task']}\nSteps so far:\n{history}\nNewest screenshot ({shot['width']}x{shot['height']}) "
                f"with numbered boxes:\n" + "\n".join(shot["boxes"]))

    def arrive(self, task: dict) -> str | None:
        """Open the task's start page in the run's browser. The address, or None if it isn't there."""
        self.screen.open(task["start"])
        url = self.screen.url()
        return url if allowed(url) else None

    def log(self, **fields) -> None:
        with (self.out / "steps.log").open("a", encoding="utf-8") as log:  # what it did, to see where runs get stuck
            log.write(json.dumps(fields) + "\n")

    def finish_record(self, task: dict, steps: list) -> None:
        """One more look once it's done, so it learns to stop and say so."""
        shot = self.screen.look()
        steps.append({"prompt": self.prompt(task, steps, shot), "jpeg": shot["jpeg"],
                      "answer": {"content": "Done: " + task["task"][0].lower() + task["task"][1:] + "."}, "said": "done"})

    def episode(self, task: dict, warmth: float) -> dict:
        url = self.arrive(task)
        if url is None:
            return {"ok": False, "why": "the browser didn't open the page"}
        steps, visited = [], [url]
        for number in range(MAX_STEPS):
            if self.stopped.is_set():
                raise Stop()
            if not self.screen.in_front():
                return {"ok": False, "why": "the browser isn't in front any more", "steps": len(steps)}
            shot = self.screen.look()
            prompt = self.prompt(task, steps, shot)
            args, text = self.ask(prompt, shot["jpeg"], warmth)
            if args is None:  # it thinks it's finished
                if task["done"](self.screen.url(), visited):
                    steps.append({"prompt": prompt, "jpeg": shot["jpeg"], "answer": {"content": text or "Done."}, "said": "said it's done"})
                    return {"ok": True, "steps": len(steps), "records": steps}
                return {"ok": False, "why": "said it was done too soon", "steps": len(steps)}
            real, refused = self.check(args, shot)
            if refused:
                return {"ok": False, "why": refused, "steps": len(steps)}
            answer = {k: v for k, v in args.items() if k in TOOL["parameters"]["properties"]}
            recent = [s["answer"].get("tool") for s in steps[-(REPEATS - 1):]]
            if len(recent) == REPEATS - 1 and all(r == answer for r in recent):
                return {"ok": False, "why": f"stuck: the same {real['action']} {REPEATS} times", "steps": len(steps)}
            self.screen.act(real)
            steps.append({"prompt": prompt, "jpeg": shot["jpeg"], "answer": {"tool": answer}, "said": self.describe(args)})
            time.sleep(2.0)
            self.live(task, args)
            url = self.screen.url()
            self.log(task=task["task"], step=number + 1, args=args, url=url)
            if url and not allowed(url):
                return {"ok": False, "why": f"left the allowed sites ({urlparse(url).hostname})", "steps": len(steps)}
            if url and url != visited[-1]:
                visited.append(url)
            if task["done"](url, visited):
                self.finish_record(task, steps)
                return {"ok": True, "steps": len(steps), "records": steps}
        return {"ok": False, "why": "didn't finish", "steps": len(steps)}

    def find(self, what: str, shot: dict) -> dict | None:
        """The model's own answer to "click <what>" on this screenshot: a listed box, else a point."""
        prompt = (f"Task: click {what}\nSteps so far: none\nNewest screenshot ({shot['width']}x{shot['height']}) with numbered boxes:\n"
                  + "\n".join(shot["boxes"]))
        args, _ = self.ask(prompt, shot["jpeg"], 0.0)
        if args and args.get("element") is not None and int(re.sub(r"\D", "", str(args["element"])) or -1) not in shot["elements"]:
            return self.pointed(what)  # it named a box that isn't in the browser
        return args if args and args.get("action") in ("click", "double_click") else None

    def pointed(self, what: str) -> dict | None:
        """For targets the box scan doesn't list (a channel's video grid): asked on a clean screenshot (numbered marks pull
        it toward naming a box anyway), worded exactly like the pointing examples it learned from, and with a tool that
        only takes x and y."""
        clean = self.screen.look(marks=False)
        args, _ = self.ask(f"Task: click {what}\nSteps so far: none\nNewest screenshot ({clean['width']}x{clean['height']}):",
                           clean["jpeg"], 0.0, POINT_TOOLS)
        args = {k: v for k, v in (args or {}).items() if k != "element"}
        return args if args.get("action") in ("click", "double_click") and "x" in args and "y" in args else None

    def guided(self, task: dict) -> dict:
        url = self.arrive(task)
        if url is None:
            return {"ok": False, "why": "the browser didn't open the page"}
        steps, visited = [], [url]
        for item in task["plan"]:
            if self.stopped.is_set():
                raise Stop()
            if not self.screen.in_front():
                return {"ok": False, "why": "the browser isn't in front any more", "steps": len(steps)}
            shot = self.screen.look()
            if item[0] == "if":
                if not item[1](url, shot["boxes"]):
                    continue
                item = item[2]
            if item[0] == "point":
                time.sleep(1)
                args = self.pointed(item[1])
                if not args:
                    return {"ok": False, "why": f"couldn't point at {item[1]}", "steps": len(steps)}
            elif item[0] == "find":
                args = self.find(item[1], shot)
                if not args:  # often the page hadn't finished loading: one more look
                    time.sleep(3)
                    shot = self.screen.look()
                    args = self.find(item[1], shot)
                if not args:
                    return {"ok": False, "why": f"couldn't find {item[1]}", "steps": len(steps)}
            elif item[0] == "type":
                args = {"action": "type", "text": item[1]}
            elif item[0] == "scroll":  # a channel's banner pushes its videos to the bottom edge: bring them into view
                args = {"action": "scroll", "direction": item[1], "amount": 3}
            else:
                args = {"action": "key", "keys": item[1]}
            real, refused = self.check(args, shot)  # the kept example is the marked screenshot with its boxes, as free runs see it
            if refused:
                return {"ok": False, "why": refused, "steps": len(steps)}
            prompt = self.prompt(task, steps, shot)
            self.screen.act(real)
            steps.append({"prompt": prompt, "jpeg": shot["jpeg"],
                          "answer": {"tool": {k: v for k, v in args.items() if k in TOOL["parameters"]["properties"]}}, "said": self.describe(args)})
            time.sleep(2.5)
            self.live(task, args)
            url = self.screen.url()
            self.log(mode="guided", task=task["task"], step=len(steps), args=args, url=url)
            if url and not allowed(url):
                return {"ok": False, "why": f"left the allowed sites ({urlparse(url).hostname})", "steps": len(steps)}
            if url and url != visited[-1]:
                visited.append(url)
            if task["done"](url, visited):
                break
        if not task["done"](url, visited):  # a video page can take a few seconds to open: one more look
            time.sleep(3)
            url = self.screen.url()
            if url and url != visited[-1]:
                visited.append(url)
        if not task["done"](url, visited):
            return {"ok": False, "why": "the plan ran out before it was done", "steps": len(steps)}
        self.finish_record(task, steps)
        return {"ok": True, "steps": len(steps), "records": steps}

    def live(self, task: dict, args: dict) -> None:
        """Private practice: refresh `live.jpg` in the output folder, a picture for the person with the AI cursor on it."""
        if self.screen.private:
            status = f"{task['task']} - {self.describe(args)}".replace("“", '"').replace("”", '"')
            self.screen.save_live(self.out / "live.jpg", status.encode("ascii", "replace").decode()[:110])

    @staticmethod
    def describe(args: dict) -> str:
        action = args.get("action")
        if action in ("click", "double_click"):
            where = f"box {args['element']}" if args.get("element") is not None else f"{args.get('x')},{args.get('y')}"
            return f"{'clicked' if action == 'click' else 'double-clicked'} {where}"
        return {"scroll": f"scrolled {args.get('direction', 'down')}", "type": f"typed “{args.get('text')}”",
                "key": f"pressed {args.get('keys')}", "wait": "waited"}.get(action, action or "")

    def keep(self, task: dict, records: list[dict]) -> int:
        run = uuid.uuid4().hex[:8]
        lines = []
        for i, step in enumerate(records):
            name = f"img/{run}-{i:02}.jpg"
            (self.out / name).write_bytes(step["jpeg"])
            answer = step["answer"]
            assistant = ({"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": {"name": "computer", "arguments": answer["tool"]}}]}
                         if "tool" in answer else {"role": "assistant", "content": answer["content"]})
            lines.append(json.dumps({"source": "practice", "screen": "private" if self.screen.private else "desktop", "task": task["task"],
                                     "tools": TOOLS, "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": [{"type": "text", "text": step["prompt"]}, {"type": "image", "path": name}]}, assistant]}))
        with (self.out / "train.jsonl").open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return len(lines)

    def progress(self, **fields) -> None:
        """progress.json in the output folder, for the Training section of the app's dashboard. Counts are for the whole
        folder, so a run added to an earlier one shows everything kept there."""
        try:
            with (self.out / "train.jsonl").open("rb") as f:
                fields["examples"] = sum(1 for _ in f)
        except OSError:
            pass
        try:
            tmp = self.out / "progress.tmp"
            tmp.write_text(json.dumps(fields), "utf-8")
            os.replace(tmp, self.out / "progress.json")
        except OSError:
            pass

    def task_list(self):
        return tasks(self.profile, self.only, signed_in=not self.screen.private)

    def run(self, minutes: float) -> None:
        self.start_model()
        self.screen.start()
        ends, tries, wins, kept = time.time() + minutes * 60, 0, 0, 0
        say(stage="started", minutes=minutes, private=self.screen.private)
        self.progress(tries=0, wins=0, examples=0, task="")
        try:
            for task in self.task_list():
                if time.time() > ends or self.stopped.is_set():
                    break
                tries += 1
                warmth = 0.0 if tries % 3 == 1 else 0.5  # mostly a little variety, so the same task can go differently
                try:
                    result = self.guided(task) if self.mode == "guided" else self.episode(task, warmth)
                except Stop:
                    break
                except Exception as e:
                    result = {"ok": False, "why": f"{type(e).__name__}: {e}"[:200]}
                if result.get("ok"):
                    wins += 1
                    kept += self.keep(task, result["records"])
                say(stage="episode", n=tries, task=task["task"], ok=result.get("ok"), why=result.get("why", ""), steps=result.get("steps", 0),
                    wins=wins, examples=kept)
                self.progress(tries=tries, wins=wins, examples=kept, task=task["task"])
                if self.stopped.is_set():
                    break
        finally:
            self.screen.close()
            if self.server:
                self.server.kill()
            say(stage="finished", tries=tries, wins=wins, examples=kept, stopped=self.stopped.is_set())


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--minutes", type=float, default=60)
    p.add_argument("--out", default=str(DATA / "datasets" / "cu-practice"))
    p.add_argument("--model", default=str(DATA / "runs" / "teacher" / "qwen35-2b-q8_0.gguf"))
    p.add_argument("--mmproj", default=str(DATA / "runs" / "teacher" / "mmproj-qwen35-2b-f16.gguf"))
    p.add_argument("--profile", default=os.environ.get("USERNAME", "my"))
    p.add_argument("--mode", choices=("guided", "free"), default="guided")
    p.add_argument("--only", default="", help="practise only tasks whose wording matches this (e.g. 'Netflix|channel')")
    p.add_argument("--private", action="store_true", help="practise in a hidden browser that never touches your mouse, keyboard or screen")
    a = p.parse_args()
    practice = Practice(Path(a.out), Path(a.model), Path(a.mmproj), a.profile, private=a.private)
    practice.mode, practice.only = a.mode, a.only
    practice.run(a.minutes)


if __name__ == "__main__":
    main()
