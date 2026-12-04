"""Host computer control for the agent: screenshots (mss) and mouse/keyboard input (pyautogui)
on the primary monitor. Only reachable when the human turns computer control on; in "ask" mode
every action waits for their approval first.

Emergency stop: slam the mouse into the top-left corner of the screen (pyautogui failsafe).
"""
from __future__ import annotations

import asyncio
import base64
import io
import sys
import time

MAX_WIDTH = 1280  # screenshots are downscaled to this; model coordinates are in that space
ACTIONS = ["screenshot", "open_app", "open_url", "click", "double_click", "right_click", "move", "type", "key",
           "scroll", "wait"]


def scroll_clicks(args: dict) -> tuple[int, str]:
    """Signed wheel clicks (positive = up) and a word for the log, from {direction, amount}.
    Small models send pixel-ish amounts like 200, so the size is capped to 1-10 clicks; a bare
    amount keeps the old meaning (negative = down)."""
    raw = args.get("amount")
    try:
        amount = int(float(raw)) if raw is not None else -5
    except (TypeError, ValueError):
        amount = -5
    direction = str(args.get("direction") or "").lower()
    if direction not in ("up", "down"):
        direction = "up" if amount > 0 else "down"
    size = max(1, min(10, abs(amount) or 5))
    return (size if direction == "up" else -size), direction


def travel_path(sx: float, sy: float, x: float, y: float, bend: float = 0.1) -> tuple[list[tuple[int, int]], float]:
    """A human-looking pointer path from (sx, sy) to (x, y): a gentle arc (bend = sideways offset as a
    fraction of the distance) with ease-in/out timing. Returns (points, seconds); longer trips take longer
    so the human can follow where it's going."""
    import math
    dist = math.hypot(x - sx, y - sy)
    if dist < 3:
        return [(round(x), round(y))], 0.0
    seconds = max(0.45, min(1.2, 0.35 + dist / 1400))
    nx, ny = -(y - sy) / dist, (x - sx) / dist
    cx, cy = (sx + x) / 2 + nx * bend * dist, (sy + y) / 2 + ny * bend * dist
    steps = max(12, int(seconds * 90))
    points = []
    for i in range(1, steps + 1):
        t = i / steps
        f = 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2  # ease in/out
        points.append((round((1 - f) ** 2 * sx + 2 * (1 - f) * f * cx + f * f * x),
                       round((1 - f) ** 2 * sy + 2 * (1 - f) * f * cy + f * f * y)))
    return points, seconds


class ComputerAborted(Exception):
    """The human triggered the failsafe."""


def _make_dpi_aware() -> None:
    # Without this, Windows display scaling makes screenshot pixels and mouse coordinates disagree.
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


GRID_STEP = 100


def _draw_grid(img):
    """Overlay a labelled pixel grid. Small vision models point far better when they can read
    coordinates off the image instead of estimating them."""
    from PIL import Image, ImageDraw
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    w, h = img.size
    for x in range(GRID_STEP, w, GRID_STEP):
        d.line([(x, 0), (x, h)], fill=(255, 0, 255, 90), width=1)
    for y in range(GRID_STEP, h, GRID_STEP):
        d.line([(0, y), (w, y)], fill=(255, 0, 255, 90), width=1)

    def label(xy, text):
        x, y = xy
        d.rectangle([x, y, x + 6 * len(text) + 3, y + 11], fill=(0, 0, 0, 170))
        d.text((x + 2, y), text, fill=(255, 255, 0, 255))

    for x in range(GRID_STEP, w, GRID_STEP):  # x labels along the top and bottom edges
        label((x + 2, 1), str(x))
        label((x + 2, h - 13), str(x))
    for y in range(GRID_STEP, h, GRID_STEP):  # y labels along the left and right edges
        label((1, y + 1), str(y))
        label((w - 30, y + 1), str(y))
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


class Computer:
    def __init__(self, grid: bool = False, overlay=None, marks: bool = True) -> None:
        from .overlay import NullOverlay
        self.grid = grid
        self.marks = marks  # number the clickable UI elements on each screenshot
        self.overlay = overlay or NullOverlay()  # aurora border + AI cursor shown while acting
        self.elements: dict = {}  # id -> desktop.Element from the latest screenshot
        self.inject_until = 0.0  # input before this moment came from the AI, not the human (for the recorder)
        self.settings = None     # Settings (speed)
        self._ready = False
        self._scale = 1.0
        self._origin = (0, 0)

    def check(self) -> None:
        """Raise ImportError early if the dependencies are missing."""
        import mss  # noqa: F401
        import pyautogui  # noqa: F401
        from PIL import Image  # noqa: F401

    def _init(self) -> None:
        if not self._ready:
            _make_dpi_aware()
            import pyautogui
            pyautogui.FAILSAFE = True
            pyautogui.FAILSAFE_POINTS = [(0, 0)]  # only the top-left corner stops it, as the overlay says
            pyautogui.PAUSE = 0.05
            self._ready = True

    def _screenshot(self) -> dict:
        self._init()
        import mss
        from PIL import Image
        with self.overlay.capture_guard(), mss.mss() as sct:  # the agent must never see its own overlay
            monitor = sct.monitors[1]  # primary
            raw = sct.grab(monitor)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        scale = min(1.0, MAX_WIDTH / img.width)
        if scale < 1:
            img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
        self._scale, self._origin = scale, (monitor["left"], monitor["top"])
        self.elements = {}
        self.scan_error = None
        if self.marks:
            from .desktop import draw_marks, list_elements
            try:
                screen = (monitor["left"], monitor["top"], monitor["left"] + monitor["width"],
                          monitor["top"] + monitor["height"])
                self.elements = {e.id: e for e in list_elements(screen)}
                img = draw_marks(img, list(self.elements.values()), scale, self._origin)
            except Exception as e:  # accessibility data is a bonus; never fail the screenshot
                self.scan_error = f"{type(e).__name__}: {e}"
        if self.grid:
            img = _draw_grid(img)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        return {"media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode(),
                "width": img.width, "height": img.height,
                "elements": [f"[{e.id}] {e.role} \"{e.name}\"" if e.name else f"[{e.id}] {e.role}"
                             for e in self.elements.values()]}

    def element(self, element_id):
        """Look up a numbered element; accepts 19, "19", "[19]" or "#19" (models vary)."""
        import re
        m = re.search(r"\d+", str(element_id))
        return self.elements.get(int(m.group())) if m else None

    def element_point(self, element_id) -> tuple[float, float, str] | None:
        """Screenshot-space centre and name of a numbered element (for approval previews)."""
        e = self.element(element_id)
        if e is None:
            return None
        cx, cy = e.center
        return (cx - self._origin[0]) * self._scale, (cy - self._origin[1]) * self._scale, e.name or e.role

    def _to_screen(self, args: dict) -> tuple[int, int]:
        if args.get("element") is not None:  # numbered element: click its exact centre
            e = self.element(args["element"])
            if e is None:
                raise ValueError(f"no element [{args['element']}] in the latest screenshot")
            return e.center
        x, y = float(args["x"]), float(args["y"])
        return self._origin[0] + round(x / self._scale), self._origin[1] + round(y / self._scale)

    def _act(self, action: str, args: dict) -> None:
        self._init()
        import pyautogui
        ov = self.overlay
        try:
            if action == "open_app":
                from .desktop import find_app, find_on_taskbar, launch_app
                spot = None
                try:
                    spot = find_on_taskbar(str(args.get("name", "")))
                except Exception:
                    pass  # Windows wouldn't say, so it opens the other way
                if spot and self._character_taps(*spot):
                    time.sleep(2.0)
                    return f"the character walked to {args.get('name')} and tapped it"
                app, suggestions = find_app(str(args.get("name", "")))
                if app is None:
                    hint = f" Close matches: {', '.join(suggestions)}." if suggestions else ""
                    raise ValueError(f"no installed app matches {args.get('name')!r}.{hint}")
                ov.set_status(f"Opening {app['Name']}")
                launch_app(app)
                time.sleep(2.0)  # give the window time to appear before the next screenshot
                return f"launched {app['Name']}"
            if action == "open_url":
                url = str(args.get("url", "")).strip()
                if not url.startswith(("http://", "https://")):
                    url = "https://" + url
                ov.set_status(f"Opening {url[:50]}")
                import webbrowser
                webbrowser.open(url)
                time.sleep(2.0)
                return f"opened {url}"
            if action in ("click", "double_click", "right_click", "move"):
                x, y = self._to_screen(args)
                ov.set_status({"move": "Moving the mouse", "click": "Clicking", "double_click": "Double-clicking",
                               "right_click": "Right-clicking"}[action])
                if action != "move" and self._character_taps(x, y, action):
                    return None
                self._travel(x, y)  # the real pointer travels there visibly before anything happens
                if action != "move":
                    {"click": pyautogui.click, "double_click": pyautogui.doubleClick,
                     "right_click": pyautogui.rightClick}[action](x, y)
                    ov.click(x, y)
            elif action == "type":
                text = str(args.get("text", ""))
                ov.set_status(f"Typing “{text[:40]}{'…' if len(text) > 40 else ''}”")
                if any(ord(c) > 127 for c in text):
                    try:
                        import pyperclip
                        pyperclip.copy(text)
                        pyautogui.hotkey("ctrl", "v")
                    except Exception:
                        pyautogui.write(text, interval=0.01)
                else:
                    pyautogui.write(text, interval=0.01)
            elif action == "key":
                keys = [k.strip().lower() for k in str(args.get("keys", "")).split("+") if k.strip()]
                if not keys:
                    raise ValueError("key needs `keys`, e.g. 'ctrl+l' or 'enter'")
                ov.set_status(f"Pressing {'+'.join(keys)}")
                pyautogui.hotkey(*keys)
            elif action == "scroll":
                ov.set_status("Scrolling")
                if args.get("element") is not None or ("x" in args and "y" in args):
                    x, y = self._to_screen(args)
                    self._travel(x, y)
                clicks, _ = scroll_clicks(args)
                pyautogui.scroll(clicks * (120 if sys.platform == "win32" else 1))
            elif action == "wait":
                ov.set_status("Waiting for the screen to update")
                time.sleep(min(float(args.get("seconds", 1)), 10))
            else:
                raise ValueError(f"unknown action {action!r}; use one of {', '.join(ACTIONS)}")
        except pyautogui.FailSafeException as e:
            raise ComputerAborted("the human hit the failsafe (mouse in the screen corner)") from e

    async def screenshot(self) -> dict:
        self.overlay.set_status("Looking at your screen")
        return await asyncio.to_thread(self._screenshot)

    def _character_taps(self, x: int, y: int, action: str = "click") -> bool:
        """If the character can get there, it does the tapping, and your pointer goes back where it was. If not, False,
        and the AI's cursor does it."""
        import pyautogui
        if not self.overlay.walk_and_tap(x, y):
            return False
        back = pyautogui.position()
        {"click": pyautogui.click, "double_click": pyautogui.doubleClick, "right_click": pyautogui.rightClick}[action](x, y)
        self.overlay.click(x, y)
        pyautogui.moveTo(back.x, back.y)
        return True

    def _travel(self, x: int, y: int) -> None:
        """Move the real pointer along a visible, human-like path (the AI cursor and its trail follow it,
        and the hologram heads for the same spot). The failsafe corner still works mid-trip."""
        import random

        import pyautogui
        self.overlay.aim(x, y)
        sx, sy = pyautogui.position()
        points, seconds = travel_path(sx, sy, x, y, bend=random.uniform(-0.14, 0.14))
        fast = bool(self.settings and self.settings.get("speed") == "fast")
        if fast:  # Settings → Speed → Fast: same visible path, under half the time
            seconds *= 0.45
            points = points[::2] or points
        t0 = time.perf_counter()
        for i, (px, py) in enumerate(points, 1):
            pyautogui.moveTo(px, py, _pause=False)
            delay = t0 + seconds * i / len(points) - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
        time.sleep(0.05 if fast else 0.12)  # a beat on the target so the human sees where it landed

    def ai_is_injecting(self) -> bool:
        return time.monotonic() < self.inject_until

    def _act_marked(self, action: str, args: dict) -> str | None:
        self.inject_until = float("inf")
        self.overlay.set_acting(True)
        try:
            return self._act(action, args)
        finally:
            self.inject_until = time.monotonic() + 0.4  # trailing synthetic events still arriving
            self.overlay.set_acting(False)

    async def act(self, action: str, args: dict) -> str | None:
        return await asyncio.to_thread(self._act_marked, action, args)
