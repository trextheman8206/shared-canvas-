"""Windows desktop helpers for the agent:

- launch installed apps by name (Windows' own Start-menu app list, so Store apps like Netflix work
  too) — no aiming required;
- read the UI Automation tree of the foreground window and the taskbar, so screenshots can carry
  numbered boxes on real buttons and the agent can click "[12]" instead of guessing pixels.

Apps that draw their own UI (Blender, Godot, games) expose few or no elements; there the agent
falls back to pixel clicks and keyboard shortcuts.
"""
from __future__ import annotations

import difflib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
CLICKABLE = {"Button", "MenuItem", "ListItem", "TabItem", "Hyperlink", "CheckBox", "RadioButton", "ComboBox",
             "Edit", "TreeItem", "SplitButton", "DataItem", "Document"}
MAX_ELEMENTS = 90


def find_on_taskbar(name: str) -> tuple[int, int] | None:
    """Where an app's button is on the taskbar, pinned or running, for the character to walk to."""
    wanted = str(name).strip().lower()
    if sys.platform != "win32" or len(wanted) < 2:
        return None
    import ctypes
    import uiautomation as auto
    tray = ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None)
    if not tray:
        return None
    with auto.UIAutomationInitializerInThread():
        for control, _ in auto.WalkControl(auto.ControlFromHandle(tray), maxDepth=10):
            label = (control.Name or "").lower()
            if control.ControlTypeName in ("ButtonControl", "ListItemControl") and (label == wanted or label.startswith(f"{wanted} ") or f" {wanted} " in f" {label} "):
                rect = control.BoundingRectangle
                if rect.right > rect.left and rect.bottom > rect.top:
                    return (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
    return None


def desktop_facts(action: str, args: dict, computer, target: tuple | None) -> tuple[str, str, bool]:
    """What's really there: the window in front, the name of what's under the point, and whether the box
    with the cursor hides what's typed in it. Anything Windows won't say comes back empty."""
    if sys.platform != "win32":
        return "", "", False
    import ctypes
    import uiautomation as auto
    user32 = ctypes.windll.user32
    buffer = ctypes.create_unicode_buffer(300)
    user32.GetWindowTextW(user32.GetForegroundWindow(), buffer, 300)
    window, under, secret = buffer.value, "", False
    with auto.UIAutomationInitializerInThread():
        if action in ("click", "double_click", "right_click"):
            x, y = (target[0], target[1]) if target else (args.get("x"), args.get("y"))
            if x is not None and y is not None:
                found = auto.ControlFromPoint(computer._origin[0] + round(float(x) / computer._scale), computer._origin[1] + round(float(y) / computer._scale))
                under = (found.Name or "") if found else ""
        if action == "type":
            focused = auto.GetFocusedControl()
            secret = bool(focused and focused.IsPassword)
            under = (focused.Name or "") if focused else ""
    return window, under, secret


@dataclass
class Element:
    id: int
    role: str
    name: str
    rect: tuple[int, int, int, int]  # screen pixels: left, top, right, bottom

    @property
    def center(self) -> tuple[int, int]:
        l, t, r, b = self.rect
        return (l + r) // 2, (t + b) // 2


# -- apps --------------------------------------------------------------------------------------
_apps_cache: tuple[float, list[dict]] = (0.0, [])


def _desktop_dirs() -> list[Path]:
    import ctypes
    dirs = []
    for csidl in (0x10, 0x19):  # this user's Desktop (follows OneDrive), Public Desktop
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0:
            dirs.append(Path(buf.value))
    return dirs


def _shortcut_dirs() -> list[Path]:
    appdata, progdata = Path(os.environ.get("APPDATA", "")), Path(os.environ.get("PROGRAMDATA", ""))
    return [*_desktop_dirs(),
            appdata / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar",
            appdata / "Microsoft/Windows/Start Menu/Programs",
            progdata / "Microsoft/Windows/Start Menu/Programs"]


def list_apps() -> list[dict]:
    """Launchable apps: Windows' Start-menu list (incl. Store apps) plus .lnk/.url shortcuts on the
    Desktop, taskbar and Start menu folders. Entries have 'Name' and either 'AppID' or 'Path'."""
    global _apps_cache
    if sys.platform != "win32":
        return []
    if time.time() - _apps_cache[0] < 300:
        return _apps_cache[1]
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
        capture_output=True, text=True, timeout=30, creationflags=CREATE_NO_WINDOW)
    apps = json.loads(out.stdout or "[]")
    apps = [apps] if isinstance(apps, dict) else apps
    known = {a["Name"].lower() for a in apps}
    for folder in _shortcut_dirs():
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if path.suffix.lower() in (".lnk", ".url") and path.stem.lower() not in known \
                    and "uninstall" not in path.stem.lower():
                apps.append({"Name": path.stem, "Path": str(path)})
                known.add(path.stem.lower())
    _apps_cache = (time.time(), apps)
    return apps


def find_app(query: str) -> tuple[dict | None, list[str]]:
    """Best match for `query`, plus suggestions when there is no confident match."""
    apps = list_apps()
    q = query.lower().strip()
    for test in (lambda n: n == q, lambda n: n.startswith(q), lambda n: q in n):
        hits = [a for a in apps if test(a["Name"].lower())]
        if hits:
            return min(hits, key=lambda a: len(a["Name"])), []
    names = [a["Name"] for a in apps]
    close = difflib.get_close_matches(query, names, n=5, cutoff=0.35)
    if close and difflib.SequenceMatcher(None, q, close[0].lower()).ratio() >= 0.75:
        return next(a for a in apps if a["Name"] == close[0]), []
    return None, close


def launch_app(app: dict) -> None:
    if "Path" in app:
        os.startfile(app["Path"])  # a shortcut: let Windows resolve and run it
    else:
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app['AppID']}"], creationflags=CREATE_NO_WINDOW)


# -- UI elements -------------------------------------------------------------------------------
def list_elements(screen: tuple[int, int, int, int]) -> list[Element]:
    """Visible, named, clickable elements on the taskbar and in the foreground window."""
    if sys.platform != "win32":
        return []
    import uiautomation as auto
    sl, st, sr, sb = screen
    found: list[Element] = []
    seen: set[tuple] = set()
    with auto.UIAutomationInitializerInThread(debug=False):
        # Taskbar first: it is small and always useful. Big apps (browsers, Electron) can have
        # thousands of accessibility nodes, so each root gets its own time budget.
        roots: list[tuple[object, float]] = []
        tray = auto.PaneControl(searchDepth=1, ClassName="Shell_TrayWnd")
        if tray.Exists(0, 0):
            roots.append((tray, 1.5))
        fg = auto.GetForegroundControl()
        if fg:
            top = fg.GetTopLevelControl() or fg
            if "Shared Canvas" not in (top.Name or ""):  # the chat window itself is not the target
                # Browsers (Edge, Chrome, web apps like Netflix) bury the page under a toolbar with
                # 100+ mostly hidden buttons: scan the page's Document first, the window chrome last.
                roots += [(doc, 3.0) for doc in _web_documents(auto, top)]
                roots.append((top, 1.5))
        for root, budget in roots:
            t0 = time.monotonic()
            depth = 40 if root.ControlTypeName == "DocumentControl" else 14  # web pages nest deeply
            for ctrl, _depth in auto.WalkControl(root, includeTop=False, maxDepth=depth):
                if time.monotonic() - t0 > budget or len(found) >= MAX_ELEMENTS:
                    break
                try:
                    role = ctrl.ControlTypeName.removesuffix("Control")
                    if role not in CLICKABLE or ctrl.IsOffscreen:
                        continue
                    r = ctrl.BoundingRectangle
                    name = (ctrl.Name or "").strip().replace("\n", " ")
                except Exception:
                    continue
                rect = (r.left, r.top, r.right, r.bottom)
                if r.width() < 6 or r.height() < 6 or rect in seen:
                    continue
                if not (sl <= r.left and r.right <= sr and st <= r.top and r.bottom <= sb):
                    continue  # off the primary monitor
                if not name and role != "Edit":
                    continue  # unnamed icons are noise for the model
                seen.add(rect)
                found.append(Element(len(found) + 1, role, name[:70], rect))
    return found


def _web_documents(auto, top, budget: float = 1.0) -> list:
    """Visible, named Document controls (rendered web pages) inside a window."""
    docs, t0 = [], time.monotonic()
    for ctrl, _depth in auto.WalkControl(top, includeTop=False, maxDepth=12):
        if time.monotonic() - t0 > budget:
            break
        try:
            if ctrl.ControlTypeName == "DocumentControl" and ctrl.Name and ctrl.BoundingRectangle.width() > 0:
                docs.append(ctrl)
        except Exception:
            continue
    return docs


MARK_COLORS = [(255, 64, 129), (0, 200, 255), (255, 170, 0), (120, 220, 60), (180, 110, 255)]


def draw_marks(img, elements: list[Element], scale: float, origin: tuple[int, int]):
    """Set-of-marks: outline every element and tag it with its number."""
    from PIL import ImageDraw, ImageFont
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("segoeuib.ttf", 12)
    except OSError:
        font = ImageFont.load_default()
    ox, oy = origin
    for e in elements:
        l, t, r, b = ((e.rect[0] - ox) * scale, (e.rect[1] - oy) * scale,
                      (e.rect[2] - ox) * scale, (e.rect[3] - oy) * scale)
        color = MARK_COLORS[e.id % len(MARK_COLORS)]
        d.rectangle([l, t, r, b], outline=color, width=2)
        label = str(e.id)
        w = d.textlength(label, font=font) + 6
        ty = t - 15 if t >= 15 else t
        d.rectangle([l, ty, l + w, ty + 14], fill=color)
        d.text((l + 3, ty), label, fill=(0, 0, 0), font=font)
    return img
