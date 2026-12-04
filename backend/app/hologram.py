"""A small holographic humanoid that rides along while the agent uses the computer.

It treats the top edges of open windows (and the taskbar) as ledges: when the AI cursor heads for
a target it walks along its current ledge, climbs up or down the side of the target app's window,
steps onto it and points at what is being clicked. Route planning and drawing are plain Python
(testable anywhere); `scan_platforms` reads real window positions on Windows.
"""
from __future__ import annotations

import math
import sys
import time
from dataclasses import dataclass, field

from PIL import Image

BOX_W, BOX_H = 182, 196          # layer window size
FOOT_X, FOOT_Y = BOX_W // 2, 171  # where the feet sit inside the box
HEIGHT = 100                      # figure height in pixels (head to feet)
SPEED = {"walk": 340.0, "climb": 260.0, "jump": 520.0, "fall": 900.0}
TOP_MARGIN = HEIGHT + 64          # never stand so high that the aurora/status pill hides it
CYAN, CORE = (60, 230, 255), (200, 250, 255)


@dataclass
class Platform:
    x1: float
    x2: float
    y: float
    name: str = ""

    def contains_x(self, x: float) -> bool:
        return self.x1 <= x <= self.x2


@dataclass
class Waypoint:
    x: float
    y: float
    mode: str  # walk | climb | jump


# --------------------------------------------------------------------------------------------
# Route planning
# --------------------------------------------------------------------------------------------
def platform_for(target: tuple[float, float], windows: list[tuple[float, float, float, float, str]],
                 floor: Platform) -> Platform:
    """The ledge to stand on for a target point: the top edge of the front-most window under it
    (windows are in z-order, front first), else the taskbar/floor."""
    tx, ty = target
    if ty >= floor.y:
        return floor
    for l, t, r, b, name in windows:
        if l <= tx <= r and t <= ty <= b:
            return Platform(l, r, max(t, TOP_MARGIN), name)
    return floor


def ledge_below(x: float, y: float, windows: list[tuple[float, float, float, float, str]],
                floor: Platform) -> Platform:
    """Where a dropped hologram lands: the nearest window top at or below (x, y), else the floor."""
    best = floor
    for l, t, r, b, name in windows:
        top = max(t, TOP_MARGIN)
        if l <= x <= r and y - 6 <= top < best.y:
            best = Platform(l, r, top, name)
    return best


def can_reach(ledge: Platform, target: tuple[float, float], height: float) -> bool:
    """Standing on this ledge, could it touch that with its hands, or a foot just below?"""
    x, y = target
    above, below = max(30.0, height * 1.25), max(40.0, height * 0.5)
    return ledge.x1 - height <= x <= ledge.x2 + height and ledge.y - above <= y <= ledge.y + below


def lands_sooner(falling_y: float, heading_for: Platform, found: Platform | None) -> bool:
    """Something was found to stand on while it's in the air. Only worth it if that's still below it, and before where it's headed."""
    return found is not None and falling_y <= found.y < heading_for.y


def element_ledge(x: float, y: float, screen_w: float, skip_class: str = "SharedCanvasOverlay", stop_y: float | None = None, seconds: float = 0.5) -> Platform | None:
    """The first thing below a point with a top edge to stand on: a text box, a button, a row in a list. In the apps that
    tell Windows what's in them; in the ones that don't, this finds nothing and it lands on the window or the taskbar.
    Some apps are slow to answer, so it gives up after a moment rather than keep looking."""
    if sys.platform != "win32":
        return None
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        give_up = time.monotonic() + seconds
        for down in range(0, max(0, round((stop_y if stop_y is not None else y + 600) - y)), 10):
            if time.monotonic() > give_up:
                return None
            found = auto.ControlFromPoint(round(x), round(y) + down)
            if found is None or found.ClassName == skip_class:
                continue
            rect = found.BoundingRectangle
            wide, tall = rect.right - rect.left, rect.bottom - rect.top
            if rect.top >= y - 4 and 30 <= wide < screen_w * 0.98 and tall >= 10:
                return Platform(max(0, rect.left), rect.right, rect.top, found.Name or "")
    return None


def plan_route(pos: tuple[float, float], here: Platform, there: Platform, target_x: float) -> list[Waypoint]:
    """Walk → (jump) → climb → walk from `pos` on ledge `here` to near `target_x` on ledge `there`."""
    x, y = pos
    pad = 14.0
    goal_x = min(max(target_x, there.x1 + pad), there.x2 - pad) if there.x2 - there.x1 > 2 * pad else (there.x1 + there.x2) / 2
    if abs(here.y - there.y) < 2 and (here.contains_x(goal_x) or here is there):
        return [Waypoint(goal_x, there.y, "walk")]
    route: list[Waypoint] = []
    # climb up/down the side of the destination window nearest to us
    if x < there.x1:
        ladder = there.x1
    elif x > there.x2:
        ladder = there.x2
    else:
        ladder = there.x1 if x - there.x1 <= there.x2 - x else there.x2
    on_here = min(max(ladder, here.x1), here.x2)
    if abs(on_here - x) > 1:
        route.append(Waypoint(on_here, here.y, "walk"))
    if abs(on_here - ladder) > 1:
        route.append(Waypoint(ladder, here.y, "jump"))  # gap between ledges: hop across
    route.append(Waypoint(ladder, there.y, "climb"))
    route.append(Waypoint(goal_x, there.y, "walk"))
    return route


# --------------------------------------------------------------------------------------------
# The actor (state machine advanced once per frame)
# --------------------------------------------------------------------------------------------
@dataclass
class Actor:
    x: float = 0.0
    y: float = 0.0
    ledge: Platform | None = None
    route: list[Waypoint] = field(default_factory=list)
    mode: str = "idle"          # idle | walk | climb | jump | beam_in | beam_out
    facing: int = 1             # 1 = right, -1 = left
    phase: float = 0.0          # animation clock for the current gait
    point_at: tuple[float, float] | None = None
    point_until: float = 0.0
    beam: float = 0.0           # 0..1 materialise amount
    jump_from: tuple[float, float] | None = None
    home: tuple[float, Platform] | None = None  # where you last put it; it goes back there after tasks

    def hold(self, x: float, y: float) -> None:
        """You're carrying it: feet follow (x, y), it dangles."""
        self.x, self.y, self.route, self.mode = x, y, [], "held"

    def drop(self, ledge: Platform) -> None:
        """Let go: it falls straight down onto `ledge`, which becomes its home."""
        x = min(max(self.x, ledge.x1 + 10), ledge.x2 - 10)
        self.ledge, self.route, self.mode, self.phase = ledge, [Waypoint(x, ledge.y, "fall")], "fall", 0.0
        self.home = (x, ledge)

    def go_home(self, floor: Platform) -> None:
        if self.home:
            self.go(self.home[1], (self.home[0], self.home[1].y))
        else:
            self.go(floor, (self.x, floor.y))
        self.point_at = None

    def spawn(self, x: float, ledge: Platform) -> None:
        self.x, self.y, self.ledge, self.route = x, ledge.y, ledge, []
        self.mode, self.beam = "beam_in", 0.0

    def leave(self) -> None:
        self.mode, self.route = "beam_out", []

    def go(self, there: Platform, target: tuple[float, float]) -> None:
        if self.ledge is None:
            self.spawn(target[0], there)
            return
        self.route = plan_route((self.x, self.y), self.ledge, there, target[0])
        self.ledge = there
        self.point_at = target

    def tap(self, target: tuple[float, float], now: float) -> None:
        self.point_at, self.point_until = target, now + 0.9

    @property
    def visible(self) -> bool:
        return self.beam > 0.01

    def update(self, dt: float, now: float) -> None:
        if self.mode == "beam_out":
            self.beam = max(0.0, self.beam - dt / 0.5)
            return
        self.beam = min(1.0, self.beam + dt / 0.6)  # keeps materialising even if it starts moving early
        if self.mode == "held":
            self.phase += dt
            return
        if self.mode == "beam_in" and self.beam < 0.6:
            return
        if not self.route:
            if self.mode != "beam_in" or self.beam >= 1.0:
                self.mode = "idle"
            self.phase += dt
            return
        wp = self.route[0]
        if self.mode != wp.mode:
            self.mode, self.phase = wp.mode, 0.0
            self.jump_from = (self.x, self.y) if wp.mode == "jump" else None
        dx, dy = wp.x - self.x, wp.y - self.y
        dist = math.hypot(dx, dy)
        step = SPEED[wp.mode] * dt
        if abs(dx) > 0.5 and wp.mode != "climb":
            self.facing = 1 if dx > 0 else -1
        if dist <= step:
            self.x, self.y = wp.x, wp.y
            self.route.pop(0)
        else:
            self.x += dx / dist * step
            self.y += dy / dist * step
        self.phase += dt

    def pose(self, now: float) -> dict:
        lift = 0.0
        if self.mode == "jump" and self.jump_from is not None and self.route:
            wp = self.route[0]
            total = max(1.0, abs(wp.x - self.jump_from[0]))
            f = min(1.0, abs(self.x - self.jump_from[0]) / total)
            lift = math.sin(f * math.pi) * min(60.0, 0.35 * total)
        pointing = self.point_at if (now < self.point_until or (self.mode == "idle" and self.point_at)) else None
        return {"mode": self.mode, "phase": self.phase, "facing": self.facing, "lift": lift, "beam": self.beam,
                "point": None if pointing is None else (pointing[0] - self.x, pointing[1] - (self.y - HEIGHT * 0.62)),
                "tapping": now < self.point_until}


# --------------------------------------------------------------------------------------------
# Drawing (a 3D figure, see holo3d.py)
# --------------------------------------------------------------------------------------------
def render(pose: dict, now: float, look: dict | None = None) -> Image.Image:
    """Draw the character for one frame: BOX_W x BOX_H RGBA times its size, with the feet at (FOOT_X, FOOT_Y) times its size."""
    from .holo3d import render as render_3d
    return render_3d(pose, now, look)


# --------------------------------------------------------------------------------------------
# Real window positions (Windows)
# --------------------------------------------------------------------------------------------
def scan_platforms(screen_w: int, screen_h: int, skip_class: str = "SharedCanvasOverlay"):
    """Visible top-level windows in z-order (front first) as (l, t, r, b, title), plus the floor ledge
    (the taskbar's top edge, or the bottom of the screen)."""
    floor = Platform(0, screen_w, screen_h - 4, "floor")
    if sys.platform != "win32":
        return [], floor
    import ctypes
    from ctypes import wintypes as wt
    user32, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
    windows: list[tuple[float, float, float, float, str]] = []
    rect, cls, title = wt.RECT(), ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(128)

    tray = user32.FindWindowW("Shell_TrayWnd", None)
    if tray and user32.GetWindowRect(tray, ctypes.byref(rect)) and rect.top > screen_h / 2:
        floor = Platform(rect.left, rect.right, rect.top, "taskbar")

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value in (skip_class, "Shell_TrayWnd", "Progman", "WorkerW", "Windows.UI.Core.CoreWindow"):
            return True
        cloaked = ctypes.c_int(0)
        dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))  # DWMWA_CLOAKED
        if cloaked.value or user32.GetWindowTextW(hwnd, title, 128) == 0:
            return True
        if user32.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
            return True
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        l, t, r, b = max(0, rect.left), max(0, rect.top), min(screen_w, rect.right), min(screen_h, rect.bottom)
        if r - l > 120 and b - t > 80:
            windows.append((l, t, r, b, title.value))
        return True

    user32.EnumWindows(visit, 0)
    return windows, floor
