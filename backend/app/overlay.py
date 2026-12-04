"""Desktop overlay shown while the agent controls the computer (Windows only):

- an animated aurora glow flowing around the screen edges,
- a status pill at the top ("AI is using your computer" + the current action + how to stop),
- an "AI cursor" that spawns at the mouse, glides to each target before the real input happens,
  and ripples on clicks,
- a small hologram humanoid (see hologram.py) that climbs from app to app after the cursor.

Every window is a per-pixel-alpha layered window that is always on top, never takes focus, lets
clicks straight through, and appears in screen recordings. The capture guard hides it only while
the agent takes its own screenshots. Everything runs on one background thread with its own Win32 message loop;
the public methods are thread-safe and cheap to call.
"""
from __future__ import annotations

import functools
import math
import queue
import random
import sys
import threading
import time
from contextlib import contextmanager

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

import numpy as np

from . import hologram

EDGE = 70                 # aurora thickness in physical pixels
FPS = 30
AURORA = [(0, 255, 200), (40, 170, 255), (140, 90, 255), (255, 90, 210), (60, 255, 150)]
# Border glow styles (Settings → Border): colours, flow speed (px/s), shimmer drift, how far the glow
# reaches in (falloff exponent: higher = thinner), breathing speed/depth, and flicker.
BORDER_STYLES = {
    "aurora": {"colors": AURORA, "flow": 140, "shimmer": -90, "falloff": 2.3, "breathe": (1.6, 0.18), "flicker": 0.0},
    "neon": {"colors": [(255, 40, 200), (255, 90, 235), (190, 40, 255), (255, 60, 210)], "flow": 60, "shimmer": -40,
             "falloff": 3.2, "breathe": (3.0, 0.42), "flicker": 0.0},
    "ocean": {"colors": [(0, 190, 210), (0, 90, 210), (40, 230, 200), (0, 60, 170), (60, 160, 255)], "flow": 45,
              "shimmer": 30, "falloff": 1.8, "breathe": (0.7, 0.15), "flicker": 0.0},
    "ember": {"colors": [(255, 100, 0), (255, 40, 20), (255, 175, 40), (210, 30, 0), (255, 130, 20)], "flow": 110,
              "shimmer": -150, "falloff": 2.6, "breathe": (2.2, 0.12), "flicker": 0.22},
    "matrix": {"colors": [(0, 255, 90), (0, 160, 55), (130, 255, 150), (0, 210, 70)], "flow": 260, "shimmer": -420,
               "falloff": 3.4, "breathe": (4.0, 0.08), "flicker": 0.05, "pattern": "digits"},
    "techno": {"colors": [(0, 240, 255), (112, 0, 255), (255, 0, 200), (0, 170, 255)], "flow": 320, "shimmer": -520,
               "falloff": 3.0, "breathe": (5.0, 0.14), "flicker": 0.0, "pattern": "circuit"},
}
CURSOR_BOX, TIP = 170, 50  # cursor window size and where the pointer tip sits inside it


def restore_system_cursor() -> None:  # replaced by the real implementation on Windows
    pass


def hide_system_cursor() -> None:
    pass


class NullOverlay:
    """Used off Windows or when the overlay is disabled."""
    active = False
    on_stop = None

    def activate(self, status: str = "") -> None: ...
    def deactivate(self) -> None: ...
    def set_presence(self, on: bool) -> None: ...
    def set_look(self, look: dict) -> None: ...
    def walk_and_tap(self, x: int, y: int, seconds: float = 7.0) -> bool:
        return False
    def say(self, text: str, seconds: float = 8) -> None: ...
    def aim(self, x: int, y: int) -> None: ...
    def set_acting(self, on: bool) -> None: ...
    def set_border(self, name: str) -> None: ...
    def preview_border(self) -> None: ...
    def set_recording(self, text: str | None) -> None: ...
    def set_status(self, text: str) -> None: ...
    def glide_to(self, x: int, y: int) -> None: ...
    def click(self, x: int, y: int) -> None: ...

    @contextmanager
    def capture_guard(self):
        yield


@functools.lru_cache(maxsize=8)
def border_picture(name: str, width: int = 1280, height: int = 720) -> bytes:
    """A still of a border style, drawn without touching the screen, for its card in Settings. Made once per style."""
    import io
    canvas = Image.new("RGBA", (width, height), (14, 16, 22, 255))

    class Layer:
        def draw(self, img, x, y, fade=1.0):
            canvas.alpha_composite(img.convert("RGBA"), (x, y))
    me = Overlay.__new__(Overlay)
    me.sw, me.sh, me.perim, me.fade = width, height, 2 * width + 2 * height, 1.0
    me.edges = {k: Layer() for k in ("top", "right", "bottom", "left")}
    me._apply_border(name if name in BORDER_STYLES else "aurora")
    me._draw_aurora(3.1)
    out = io.BytesIO()
    canvas.convert("RGB").resize((width // 4, height // 4), Image.LANCZOS).save(out, "WEBP", quality=80)
    return out.getvalue()


def create_overlay(enabled: bool = True, exclude_from_capture: bool = False, hide_cursor: bool = True,
                   hologram: bool = True):
    if not enabled or sys.platform != "win32":
        return NullOverlay()
    restore_system_cursor()  # in case a previous run was killed while the pointer was hidden
    return Overlay(exclude_from_capture, hide_cursor, hologram)


# --------------------------------------------------------------------------------------------
# Win32 plumbing
# --------------------------------------------------------------------------------------------
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE),
                    ("hIcon", wt.HICON), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                    ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                    ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]

    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wt.ATOM
    user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.CreateWindowExW.restype = wt.HWND
    user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
                                           wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF,
                                           ctypes.POINTER(BLENDFUNCTION), wt.DWORD]
    user32.UpdateLayeredWindow.restype = wt.BOOL
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
    user32.SetWindowDisplayAffinity.restype = wt.BOOL
    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wt.LONG
    user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, wt.LONG]
    user32.SetWindowLongW.restype = wt.LONG
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT,
                                       ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
    gdi32.CreateDIBSection.restype = wt.HBITMAP
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    gdi32.SelectObject.restype = wt.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    user32.CreateCursor.argtypes = [wt.HINSTANCE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_void_p, ctypes.c_void_p]
    user32.CreateCursor.restype = wt.HANDLE
    user32.SetSystemCursor.argtypes = [wt.HANDLE, wt.DWORD]
    user32.SetSystemCursor.restype = wt.BOOL
    user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
    user32.SystemParametersInfoW.restype = wt.BOOL
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE

    WS_POPUP = 0x80000000
    EX_STYLE = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000  # layered|transparent|topmost|toolwindow|noactivate
    WDA_EXCLUDEFROMCAPTURE = 0x11
    HWND_TOPMOST = wt.HWND(-1)
    SWP_FLAGS = 0x0001 | 0x0002 | 0x0010  # no size, no move, no activate

    def _wndproc(hwnd, msg, wparam, lparam):
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    _WNDPROC_REF = WNDPROC(_wndproc)  # keep alive for the process lifetime

    # Every standard pointer shape (arrow, I-beam, wait, hand, resize, ...).
    _CURSOR_IDS = (32512, 32513, 32514, 32515, 32516, 32642, 32643, 32644, 32645, 32646, 32648, 32649,
                   32650, 32651)

    def hide_system_cursor() -> None:
        """Swap every system pointer for a fully transparent one (the AI cursor takes its place)."""
        w, h = user32.GetSystemMetrics(13) or 32, user32.GetSystemMetrics(14) or 32
        n = w * h // 8
        and_mask = (ctypes.c_ubyte * n)(*([0xFF] * n))  # AND=1, XOR=0 -> screen shows through
        xor_mask = (ctypes.c_ubyte * n)()
        for cid in _CURSOR_IDS:  # SetSystemCursor takes ownership, so each shape gets its own copy
            user32.SetSystemCursor(user32.CreateCursor(None, 0, 0, w, h, and_mask, xor_mask), cid)

    def restore_system_cursor() -> None:
        """Reload the user's own pointer scheme from the registry."""
        user32.SystemParametersInfoW(0x0057, 0, None, 0)  # SPI_SETCURSORS


def _bgra_premultiplied(img: Image.Image) -> bytes:
    r, g, b, a = img.split()
    rgb = ImageChops.multiply(Image.merge("RGB", (r, g, b)), Image.merge("RGB", (a, a, a)))
    return Image.merge("RGBA", (*rgb.split(), a)).tobytes("raw", "BGRA")


class _Layer:
    """One click-through, always-on-top, per-pixel-alpha window."""

    def __init__(self, ov: "Overlay", clickable: bool = False) -> None:
        style = EX_STYLE & ~0x00000020 if clickable else EX_STYLE  # clickable layers drop WS_EX_TRANSPARENT
        self.hwnd = user32.CreateWindowExW(style, ov.class_name, "Shared Canvas overlay", WS_POPUP,
                                           0, 0, 1, 1, None, None, ov.hinst, None)
        self.excluded = bool(ov.exclude and user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE))
        self.visible = False
        self.size = (0, 0)
        self.memdc = self.bits = None

    def _ensure(self, w: int, h: int) -> None:
        if self.size == (w, h):
            return
        screen = user32.GetDC(None)
        if self.memdc is None:
            self.memdc = gdi32.CreateCompatibleDC(screen)
        user32.ReleaseDC(None, screen)
        bmi = BITMAPINFO()
        hdr = bmi.bmiHeader
        hdr.biSize, hdr.biWidth, hdr.biHeight = ctypes.sizeof(BITMAPINFOHEADER), w, -h  # top-down
        hdr.biPlanes, hdr.biBitCount, hdr.biCompression = 1, 32, 0
        self.bits = ctypes.c_void_p()
        bmp = gdi32.CreateDIBSection(self.memdc, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
        old = gdi32.SelectObject(self.memdc, bmp)
        if self.size != (0, 0):
            gdi32.DeleteObject(old)  # previous DIB for an old size
        self.size = (w, h)

    def draw(self, img: Image.Image, x: int, y: int, opacity: float = 1.0) -> None:
        w, h = img.size
        self._ensure(w, h)
        data = _bgra_premultiplied(img)
        ctypes.memmove(self.bits, data, len(data))
        screen = user32.GetDC(None)
        blend = BLENDFUNCTION(0, 0, max(0, min(255, int(opacity * 255))), 1)
        user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wt.POINT(int(x), int(y))),
                                   ctypes.byref(wt.SIZE(w, h)), self.memdc, ctypes.byref(wt.POINT(0, 0)),
                                   0, ctypes.byref(blend), 2)
        user32.ReleaseDC(None, screen)
        if not self.visible:
            user32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
            self.visible = True

    def hide(self) -> None:
        if self.visible:
            user32.ShowWindow(self.hwnd, 0)
            self.visible = False

    def set_clickable(self, on: bool) -> None:
        """Toggle whether this layer catches clicks (WS_EX_TRANSPARENT off) or lets them through."""
        if getattr(self, "clickable", None) == on:
            return
        style = user32.GetWindowLongW(self.hwnd, -20)
        style = (style & ~0x20) if on else (style | 0x20)
        user32.SetWindowLongW(self.hwnd, -20, style)
        self.clickable = on

    def raise_top(self) -> None:
        if self.visible:
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS)


# --------------------------------------------------------------------------------------------
# Artwork
# --------------------------------------------------------------------------------------------
def _font(size: int, bold: bool = False):
    for name in (("segoeuib.ttf" if bold else "segoeui.ttf"), "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _cyclic_strip(colors, length: int) -> Image.Image:
    """A 1-px-tall RGB strip that blends smoothly through `colors` and wraps around."""
    row = Image.new("RGB", (length, 1))
    px = row.load()
    n = len(colors)
    for i in range(length):
        t = i / length * n
        a, b = colors[int(t) % n], colors[(int(t) + 1) % n]
        f = t - int(t)
        f = f * f * (3 - 2 * f)  # smoothstep
        px[i, 0] = tuple(int(a[c] + (b[c] - a[c]) * f) for c in range(3))
    return row


def _shimmer_strip(length: int) -> Image.Image:
    """A 1-px-tall brightness strip (sum of slow waves) that makes the glow ripple."""
    row = Image.new("L", (length, 1))
    px = row.load()
    for i in range(length):
        x = i / length * 2 * math.pi
        v = 0.62 + 0.22 * math.sin(3 * x) + 0.12 * math.sin(7 * x + 1.3) + 0.06 * math.sin(13 * x + 0.4)
        px[i, 0] = int(255 * max(0.0, min(1.0, v)))
    return row


def _edge_mask(length: int, falloff: float = 2.3) -> Image.Image:
    """Alpha falling off from the screen edge (top row) inward. Each end is cut on the diagonal, like a picture frame, so
    the four edges meet at the corners instead of one stopping short or two piling up."""
    fade = 235 * (1 - np.arange(EDGE) / EDGE) ** falloff
    alpha = np.tile(fade[:, None], (1, length))
    columns = np.arange(length)
    distance = np.minimum(columns + 0.5, length - 0.5 - columns)[None, :]
    rows = np.arange(EDGE)[:, None]
    alpha *= np.clip(distance - rows + 1.0, 0.0, 1.0)  # the two edges just overlap on the diagonal, so no dark seam shows
    return Image.fromarray(alpha.astype(np.uint8), "L")


def _digits_tile(width: int, height: int, color: tuple, seed: int) -> Image.Image:
    """Columns of 1s and 0s, big and small, bright at the front of each falling trail."""
    rng = random.Random(seed)
    tile = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tile)
    x = 2
    while x < width:
        size = rng.choice((10, 12, 14, 18, 22))
        font = _font(size, bold=rng.random() < 0.4)
        y = rng.randrange(0, height)
        for _ in range(max(2, height // (size * 2))):
            trail = rng.randint(4, 14)
            for i in range(trail):
                bright = 1 - i / trail
                shade = (225, 255, 225) if i == 0 else color
                draw.text((x, (y - i * (size + 1)) % height), rng.choice("01"), font=font, fill=(*shade, int(255 * bright ** 1.4)))
            y = (y + rng.randint(trail * size + size, trail * size + size * 6)) % height
        x += size + rng.randint(2, 10)
    return tile


def _circuit_tile(width: int, height: int, color: tuple, seed: int) -> Image.Image:
    """Circuit-board traces and nodes, for the pulses to run along."""
    rng = random.Random(seed)
    tile = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tile)
    for _ in range(max(6, width * height // 5000)):
        x, y = rng.randrange(width), rng.randrange(height)
        points = [(x, y)]
        for _ in range(rng.randint(2, 4)):
            step = rng.randint(14, 70)
            x += rng.choice((-step, step, 0))
            y += rng.choice((-step // 2, step // 2, step // 2)) if rng.random() < 0.7 else 0
            points.append((x, y))
        draw.line(points, fill=(*color, rng.randint(90, 200)), width=rng.choice((1, 1, 2)))
        for px, py in (points[0], points[-1]):
            draw.ellipse([px - 2, py - 2, px + 2, py + 2], fill=(*color, 235))
    return tile


def _render_cursor() -> Image.Image:
    s = 2  # draw at 2x, downsample for smooth edges
    box, tip = CURSOR_BOX * s, TIP * s
    pts = [(0, 0), (0, 30), (8, 23), (14, 36), (20, 33.5), (14, 21), (24, 21)]
    poly = [(tip + x * 1.25 * s, tip + y * 1.25 * s) for x, y in pts]

    mask = Image.new("L", (box, box), 0)
    ImageDraw.Draw(mask).polygon(poly, fill=255)
    grad = Image.new("RGB", (box, box))
    gd = ImageDraw.Draw(grad)
    for y in range(box):  # violet -> cyan diagonal-ish gradient
        f = max(0.0, min(1.0, (y - tip) / (45 * s)))
        gd.line([(0, y), (box, y)], fill=(int(150 - 110 * f), int(90 + 150 * f), 255))

    out = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    glow = Image.new("RGBA", (box, box), (140, 90, 255, 0))
    glow.putalpha(mask.filter(ImageFilter.GaussianBlur(9 * s)).point(lambda v: min(255, int(v * 1.6))))
    out = Image.alpha_composite(out, glow)
    body = Image.new("RGBA", (box, box))
    body.paste(grad, (0, 0))
    body.putalpha(mask)
    d = ImageDraw.Draw(out)
    d.polygon(poly, fill=(255, 255, 255, 255))  # white rim
    inner = mask.filter(ImageFilter.MinFilter(5))
    body.putalpha(inner)
    out = Image.alpha_composite(out, body)

    # "AI" badge
    d = ImageDraw.Draw(out)
    bx, by = tip + 30 * s, tip + 36 * s
    font = _font(13 * s, bold=True)
    d.rounded_rectangle([bx, by, bx + 30 * s, by + 19 * s], radius=9 * s, fill=(120, 80, 255, 240),
                        outline=(255, 255, 255, 230), width=s)
    d.text((bx + 15 * s, by + 9.5 * s), "AI", fill="white", font=font, anchor="mm")
    return out.resize((CURSOR_BOX, CURSOR_BOX), Image.LANCZOS)


def _render_pill(status: str, dot_on: bool, recording: bool = False) -> Image.Image:
    title = status or "AI is using your computer"
    hint = ("You are demonstrating — the agent is watching and learning" if recording
            else "Stop: move your mouse to the top-left corner")
    accent, dot = ((255, 70, 90, 220), (255, 50, 70)) if recording else ((150, 110, 255, 200), (0, 255, 200))
    f1, f2 = _font(15, bold=True), _font(12)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    w = int(max(probe.textlength(title, font=f1), probe.textlength(hint, font=f2))) + 64
    h = 50
    img = Image.new("RGBA", (w + 24, h + 24), (0, 0, 0, 0))
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([12, 14, w + 12, h + 14], radius=25, fill=(0, 0, 0, 120))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(6)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([12, 12, w + 12, h + 12], radius=25, fill=(18, 16, 30, 225), outline=accent, width=2)
    cx, cy = 36, 12 + h // 2
    d.ellipse([cx - 7, cy - 7, cx + 7, cy + 7], fill=(*dot, 255 if dot_on else 110))
    d.text((54, 12 + 8), title, fill=(255, 255, 255, 255), font=f1)
    d.text((54, 12 + 28), hint, fill=(190, 185, 215, 255), font=f2)
    return img


BUBBLE_MAX_W = 300  # speech bubble width limit (px)


def _wrap(text: str, font, width: int, max_lines: int = 4) -> list[str]:
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lines, line = [], ""
    for word in " ".join(str(text).split()).split(" "):
        test = f"{line} {word}".strip()
        if probe.textlength(test, font=font) <= width or not line:
            line = test
        else:
            lines.append(line)
            line = word
        if len(lines) == max_lines:
            break
    if line and len(lines) < max_lines:
        lines.append(line)
    if len(lines) == max_lines and " ".join(lines) != " ".join(str(text).split()):
        lines[-1] = lines[-1].rstrip(".,;: ") + "…"
    return lines


def _render_bubble(text: str) -> Image.Image:
    """A speech bubble whose tail points down at the hologram's head (tail tip = bottom centre)."""
    font = _font(13)
    lines = _wrap(text, font, BUBBLE_MAX_W - 28)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    w = int(max(probe.textlength(l, font=font) for l in lines)) + 28
    line_h, tail = 18, 10
    h = len(lines) * line_h + 16
    img = Image.new("RGBA", (w + 16, h + tail + 16), (0, 0, 0, 0))
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([8, 10, w + 8, h + 10], radius=12, fill=(0, 0, 0, 110))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(5)))
    d = ImageDraw.Draw(img)
    cx = img.width // 2
    d.rounded_rectangle([8, 8, w + 8, h + 8], radius=12, fill=(14, 26, 38, 235), outline=(60, 230, 255, 230), width=2)
    d.polygon([(cx - 8, h + 6), (cx + 8, h + 6), (cx, h + 8 + tail)], fill=(14, 26, 38, 235))
    d.line([(cx - 8, h + 8), (cx, h + 8 + tail), (cx + 8, h + 8)], fill=(60, 230, 255, 230), width=2)
    for i, line in enumerate(lines):
        d.text((22, 16 + i * line_h), line, fill=(225, 250, 255, 255), font=font)
    return img


STOP_W, STOP_H = 74, 30


def _render_stop(hover: bool) -> Image.Image:
    img = Image.new("RGBA", (STOP_W, STOP_H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, STOP_W - 2, STOP_H - 2], radius=14,
                        fill=(235, 55, 75, 255) if hover else (200, 40, 60, 235), outline=(255, 255, 255, 230), width=2)
    d.rectangle([13, 10, 23, 20], fill="white")
    d.text((30, STOP_H // 2), "Stop", fill="white", font=_font(13, bold=True), anchor="lm")
    return img


def _ease(t: float) -> float:
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


# --------------------------------------------------------------------------------------------
# The overlay
# --------------------------------------------------------------------------------------------
class Overlay:
    def __init__(self, exclude_from_capture: bool = True, hide_cursor: bool = True, show_hologram: bool = True) -> None:
        self.exclude = exclude_from_capture
        self.hide_cursor = hide_cursor
        self.show_hologram = show_hologram
        self._cursor_hidden = False
        self.active = False
        self.on_stop = None  # called (from the overlay thread) when the hologram's Stop button is clicked
        self.on_chat = None  # called with (x, y) when the hologram is tapped: open the chat box there
        self.acting = False
        self.look: dict = {}
        self.border = "aurora"
        if hide_cursor:
            import atexit
            atexit.register(restore_system_cursor)  # never leave the user without a pointer
        self._cmds: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._all_excluded = True

    # -- thread-safe API ---------------------------------------------------------------------
    def activate(self, status: str = "AI is using your computer") -> None:
        self.active = True
        self._post("activate", status)

    def deactivate(self) -> None:
        if self.active:
            self.active = False
            self._post("deactivate", None)

    def set_status(self, text: str) -> None:
        if self.active:
            self._post("status", text)

    def set_presence(self, on: bool) -> None:
        """Keep the hologram on screen between tasks (while computer control is on)."""
        self._post("presence", bool(on))

    def set_look(self, look: dict) -> None:
        """Which character it is, and its size, colors and clothes. Takes effect on the next frame."""
        self.look = dict(look)

    def walk_and_tap(self, x: int, y: int, seconds: float = 7.0) -> bool:
        """The character goes there itself, climbing if it has to. True once it's standing within reach. False if there's no
        character, it couldn't reach, or it took too long: then the AI's own cursor does the job instead. Waits for it."""
        if not self.show_hologram or self._thread is None or not self.active:
            return False
        done, result = threading.Event(), []
        self._post("walk", (x, y, done, result, time.perf_counter() + seconds))
        done.wait(seconds + 0.5)
        return bool(result and result[0])

    @property
    def figure_height(self) -> float:
        return hologram.HEIGHT * float(self.look.get("size", 1.0))

    def say(self, text: str, seconds: float = 8) -> None:
        """Show text in the hologram's speech bubble; seconds=0 keeps it until replaced."""
        self._post("say", (str(text or ""), seconds))

    def aim(self, x: int, y: int) -> None:
        """The real pointer is about to travel to (x, y): the AI cursor follows it (with a trail) and
        the hologram heads for that app. Doesn't wait."""
        if self.active:
            self._post("aim", (x, y))

    def set_acting(self, on: bool) -> None:
        """While the AI injects input, the hologram lets clicks pass through it (never blocks the AI)."""
        self.acting = bool(on)

    def set_border(self, name: str) -> None:
        """Pick the border glow style (see BORDER_STYLES)."""
        self.border = name if name in BORDER_STYLES else "aurora"
        if self._thread is not None:
            self._post("border", self.border)

    def preview_border(self) -> None:
        """Show the border for a moment so the human can see the style they picked."""
        self._post("preview", None)

    def set_recording(self, text: str | None) -> None:
        """Red pill while the human demonstrates a task (no aurora, real pointer stays visible)."""
        self._post("recording", text)

    def glide_to(self, x: int, y: int) -> None:
        """Animate the AI cursor to screen point (x, y); returns when it arrives."""
        if not self.active:
            return
        done = threading.Event()
        self._post("glide", (x, y, done))
        done.wait(1.5)

    def click(self, x: int, y: int) -> None:
        if self.active:
            self._post("click", (x, y))

    @contextmanager
    def capture_guard(self):
        """If this Windows build can't exclude the overlay from capture, hide it for the shot."""
        if not self.active or self._all_excluded:
            yield
            return
        done = threading.Event()
        self._post("hide_all", done)
        done.wait(1.0)
        try:
            yield
        finally:
            self._post("show_all", None)

    def _post(self, cmd: str, arg) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._main, name="overlay", daemon=True)
            self._thread.start()
            self._ready.wait(5)
        self._cmds.put((cmd, arg))

    # -- render thread -----------------------------------------------------------------------
    def _main(self) -> None:
        from .computer import _make_dpi_aware
        _make_dpi_aware()
        self.hinst = kernel32.GetModuleHandleW(None)
        self.class_name = "SharedCanvasOverlay"
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=_WNDPROC_REF,
                         hInstance=self.hinst, lpszClassName=self.class_name)
        user32.RegisterClassExW(ctypes.byref(wc))

        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        self.sw, self.sh = sw, sh
        self.edges = {k: _Layer(self) for k in ("top", "right", "bottom", "left")}
        self.pill, self.cursor, self.holo = _Layer(self), _Layer(self), _Layer(self)
        self.bubble, self.stop_btn, self.trail_layer = _Layer(self), _Layer(self, clickable=True), _Layer(self)
        self.holo.set_clickable(True)  # tap to chat, drag to move (passes clicks through while the AI acts)
        self._all_excluded = all(l.excluded for l in (*self.edges.values(), self.pill, self.cursor, self.holo,
                                                       self.bubble, self.stop_btn, self.trail_layer))
        self.follow_until = 0.0  # the AI cursor tracks the real pointer while it travels
        self.trail: list[tuple[float, float, float]] = []
        self.walking = None      # on its way to tap something: (done, result, deadline)
        self._drops = 0          # counts drops, so a late answer about an old one is ignored
        self.grab = None         # hologram mouse state: (start_x, start_y, offset_x, offset_y, dragging)
        self.actor = hologram.Actor()
        self._holo_t = time.perf_counter()
        self.presence = False
        self.say_text, self.say_until = "", 0.0
        self._bubble_key = self._stop_rect = None
        self._mouse_was_down = False
        self._mouse_down_before = False

        self.perim = 2 * sw + 2 * sh
        self._apply_border(self.border)
        self._preview_until = 0.0
        self.cursor_img = _render_cursor()

        self.status = "AI is using your computer"
        self.fade = 0.0        # 0..1 overall visibility
        self.fade_target = 0.0
        self.cur = None        # cursor tip position (x, y) once spawned
        self.spawn_t = None
        self.glide = None      # (start, end, t0, duration, done_event)
        self.ripples: list[tuple[float, float, float]] = []
        self.hidden_for_capture = False
        self.recording_text = None
        self._ready.set()

        msg = wt.MSG()
        t_start = time.perf_counter()
        last_raise = 0.0
        while True:
            frame_t0 = time.perf_counter()
            try:
                self._drain()
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                now = time.perf_counter()
                if self._preview_until and now > self._preview_until:  # border preview over
                    self._preview_until = 0.0
                    if not self.active:
                        self.fade_target = 0.0
                step = 1 / FPS / 0.35  # ~350 ms fades
                self.fade += max(-step, min(step, self.fade_target - self.fade))
                want_hidden = self.hide_cursor and self.fade_target > 0 and not self.hidden_for_capture
                if want_hidden and not self._cursor_hidden:
                    hide_system_cursor()
                    self._cursor_hidden = True
                elif not want_hidden and self._cursor_hidden:
                    restore_system_cursor()
                    self._cursor_hidden = False
                if self.fade <= 0.001 and self.fade_target == 0:
                    for layer in (*self.edges.values(), self.cursor, self.trail_layer):
                        layer.hide()
                    if not self.recording_text:
                        self.pill.hide()
                    self.cur, self.glide, self.ripples = None, None, []
                    if self.recording_text:  # the human is demonstrating: the red pill
                        key = ("rec", self.recording_text, int((now - t_start) * 2) % 2 == 0)
                        if getattr(self, "_rec_key", None) != key:
                            self._rec_key, self._rec_img = key, _render_pill(self.recording_text, key[2], True)
                        self.pill.draw(self._rec_img, (self.sw - self._rec_img.width) // 2, 6, 1.0)
                    if self.show_hologram and self.presence and not self.hidden_for_capture:
                        self._draw_hologram(now, 1.0)  # stays between tasks while computer control is on
                        self._draw_bubble(now, 1.0)
                        self._draw_stop(now)
                    else:
                        for layer in (self.holo, self.bubble, self.stop_btn):
                            layer.hide()
                        self.actor = hologram.Actor()  # next session beams in fresh
                    if now - last_raise > 1.0:
                        for layer in (self.pill, self.holo, self.bubble, self.stop_btn):
                            layer.raise_top()
                        last_raise = now
                elif not self.hidden_for_capture:
                    self._draw_aurora(now - t_start)
                    self._draw_pill(now - t_start)
                    self._draw_hologram(now, max(self.fade, 1.0 if self.presence else 0.0))
                    self._draw_bubble(now, max(self.fade, 1.0 if self.presence else 0.0))
                    self._draw_stop(now)
                    self._draw_cursor(now)
                    if now - last_raise > 1.0:  # stay above windows that grab topmost later
                        for layer in (*self.edges.values(), self.pill, self.holo, self.bubble, self.stop_btn, self.cursor):
                            layer.raise_top()
                        last_raise = now
            except Exception as e:  # never let a drawing glitch kill the overlay thread
                print(f"[overlay] {type(e).__name__}: {e}", file=sys.stderr)
                if self._cursor_hidden and self.fade_target == 0:
                    restore_system_cursor()
                    self._cursor_hidden = False
            idle = self.fade_target == 0 and self.fade <= 0.001 and not self.recording_text
            frame = (1 / 20 if self.presence and self.show_hologram else 0.1) if idle else 1 / FPS
            time.sleep(max(0.0, frame - (time.perf_counter() - frame_t0)))

    def _drain(self) -> None:
        while True:
            try:
                cmd, arg = self._cmds.get_nowait()
            except queue.Empty:
                return
            if cmd == "activate":
                self.status = arg
                self.fade_target = 1.0
                if self.cur is None:  # spawn at the real mouse position
                    p = wt.POINT()
                    user32.GetCursorPos(ctypes.byref(p))
                    self.cur = (float(p.x), float(p.y))
                    self.spawn_t = time.perf_counter()
                    self.ripples.append((p.x, p.y, self.spawn_t))
                if self.show_hologram and self.actor.ledge is None:  # beam in on the taskbar under the mouse
                    _, floor = hologram.scan_platforms(self.sw, self.sh)
                    self.actor.spawn(min(max(self.cur[0], floor.x1 + 40), floor.x2 - 40), floor)
            elif cmd == "deactivate":
                self.fade_target = 0.0
                if self.presence and self.actor.ledge is not None:  # stay: go back home (where you put it)
                    _, floor = hologram.scan_platforms(self.sw, self.sh)
                    if not self.grab:
                        self.actor.go_home(floor)
                else:
                    self.actor.leave()
                for g in [self.glide] if self.glide else []:
                    g[4].set()
                self.glide = None
            elif cmd == "status":
                self.status = arg
            elif cmd == "border":
                self._apply_border(arg)
            elif cmd == "preview":  # show the border for a moment
                if self.fade_target == 0:
                    self.fade_target, self.status = 1.0, "Border preview"
                    self._preview_until = time.perf_counter() + 2.5
            elif cmd == "presence":
                self.presence = arg
                if arg and self.show_hologram and self.actor.ledge is None:
                    p = wt.POINT()
                    user32.GetCursorPos(ctypes.byref(p))
                    _, floor = hologram.scan_platforms(self.sw, self.sh)
                    self.actor.spawn(min(max(p.x, floor.x1 + 40), floor.x2 - 40), floor)
                    self.say_text, self.say_until = "Hi! I'm ready — ask me in Shared Canvas.", time.perf_counter() + 6
                elif not arg and self.fade_target == 0:
                    self.actor.leave()
            elif cmd == "say":
                text, seconds = arg
                self.say_text = text
                self.say_until = float("inf") if seconds == 0 else time.perf_counter() + seconds
            elif cmd == "recording":
                self.recording_text = arg
                if not arg and self.fade_target == 0:
                    self.pill.hide()
            elif cmd == "glide":
                x, y, done = arg
                if self.cur is None:
                    self.cur = (float(x), float(y))
                    self.spawn_t = time.perf_counter()
                    done.set()
                    continue
                dist = math.dist(self.cur, (x, y))
                dur = max(0.25, min(0.65, dist / 1600))
                if self.glide:
                    self.glide[4].set()
                self.glide = (self.cur, (float(x), float(y)), time.perf_counter(), dur, done)
                if self.show_hologram:  # the hologram heads for the app being used
                    windows, floor = hologram.scan_platforms(self.sw, self.sh)
                    self.actor.go(hologram.platform_for((x, y), windows, floor), (x, y))
            elif cmd == "aim":
                x, y = arg
                self.follow_until = time.perf_counter() + 2.5
                if self.glide:
                    self.glide[4].set()
                    self.glide = None
                if self.show_hologram and not self.grab:  # the hologram heads for the app being used
                    windows, floor = hologram.scan_platforms(self.sw, self.sh)
                    self.actor.go(hologram.platform_for((x, y), windows, floor), (x, y))
            elif cmd == "walk":
                x, y, done, result, deadline = arg
                windows, floor = hologram.scan_platforms(self.sw, self.sh)
                there = hologram.platform_for((x, y), windows, floor)
                if self.grab or not hologram.can_reach(there, (x, y), self.figure_height):
                    result.append(False)
                    done.set()
                else:
                    self.actor.go(there, (x, y))
                    self.walking = (done, result, deadline)
            elif cmd == "let_go":
                self._let_go(time.perf_counter())
            elif cmd == "land":
                number, found = arg
                a = self.actor
                if number == self._drops and not self.grab and a.mode == "fall" and hologram.lands_sooner(a.y, a.ledge, found):
                    a.drop(found)
            elif cmd == "click":
                self.ripples.append((arg[0], arg[1], time.perf_counter()))
                self.actor.tap((arg[0], arg[1]), time.perf_counter())
            elif cmd == "hide_all":
                self.hidden_for_capture = True
                self._hide_all()
                arg.set()
            elif cmd == "show_all":
                self.hidden_for_capture = False

    def _hide_all(self) -> None:
        for layer in (*self.edges.values(), self.pill, self.cursor, self.trail_layer, self.holo, self.bubble,
                      self.stop_btn):
            layer.hide()

    def _let_go(self, now: float) -> None:
        """It starts falling right away, towards the window or taskbar below. Meanwhile something smaller to stand on is
        looked for on the side, and if it's found in time, that's where it lands instead."""
        a = self.actor
        windows, floor = hologram.scan_platforms(self.sw, self.sh)
        wide = hologram.ledge_below(a.x, a.y, windows, floor)
        a.drop(wide)
        self.say_text, self.say_until = "I'll wait here.", now + 2.5
        self._drops += 1
        number, x, y = self._drops, a.x, a.y

        def look_below() -> None:
            try:
                found = hologram.element_ledge(x, y, self.sw, stop_y=wide.y)
            except Exception as e:
                print(f"[overlay] surfaces: {e}", file=sys.stderr)
                return
            self._post("land", (number, found))
        threading.Thread(target=look_below, daemon=True).start()

    def _holo_mouse(self, now: float) -> None:
        """Tap the hologram to chat with it; press and drag to carry it somewhere else."""
        self.holo.set_clickable(not self.acting)  # never block the AI's own clicks
        down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)  # VK_LBUTTON
        p = wt.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        a = self.actor
        if self.grab is None:
            half = self.figure_height * 0.36
            over = a.x - half <= p.x <= a.x + half and a.y - self.figure_height - 10 <= p.y <= a.y + 6
            if down and not self._mouse_down_before and over and a.visible and not self.acting:
                self.grab = [p.x, p.y, a.x - p.x, a.y - p.y, False]
        else:
            sx, sy, ox, oy, dragging = self.grab
            if down:
                if not dragging and math.hypot(p.x - sx, p.y - sy) > 6:
                    self.grab[4] = dragging = True
                    self.say_text, self.say_until = "Whoa! Where are we going?", now + 2
                if dragging:
                    a.hold(p.x + ox, p.y + oy)
            else:
                if dragging:
                    self._let_go(now)
                elif self.on_chat:  # a tap: open the chat box beside it
                    try:
                        self.on_chat(round(a.x + 30), round(a.y - self.figure_height - 12))
                    except Exception as e:
                        print(f"[overlay] chat: {e}", file=sys.stderr)
                self.grab = None
        self._mouse_down_before = down

    def _draw_hologram(self, now: float, opacity: float) -> None:
        dt, self._holo_t = min(0.1, now - self._holo_t), now
        if not self.show_hologram:
            return
        self._holo_mouse(now)
        self.actor.update(dt, now)
        if self.walking:
            done, result, deadline = self.walking
            if self.grab or now > deadline:
                result.append(False)
            elif not self.actor.route and self.actor.mode != "beam_in":
                result.append(True)
            if result:
                self.walking = None
                done.set()
        if not self.actor.visible:
            self.holo.hide()
            return
        img = hologram.render(self.actor.pose(now), now, self.look)
        size = float(self.look.get("size", 1.0))
        self.holo.draw(img, round(self.actor.x - hologram.FOOT_X * size), round(self.actor.y - hologram.FOOT_Y * size), opacity)

    def bubble_text(self, now: float) -> str:
        """What the hologram says: a fresh say() message wins, then what it's doing right now."""
        if self.say_text and now < self.say_until:
            return self.say_text
        if self.fade_target > 0:
            return self.status
        return ""

    def _draw_bubble(self, now: float, opacity: float) -> None:
        text = self.bubble_text(now) if self.show_hologram and self.actor.visible else ""
        if not text:
            self.bubble.hide()
            return
        if self._bubble_key != text:
            self._bubble_key, self._bubble_img = text, _render_bubble(text)
        img = self._bubble_img
        head_y = self.actor.y - self.figure_height - 14 - self.actor.pose(now)["lift"]
        x = min(max(round(self.actor.x - img.width / 2), 4), self.sw - img.width - 4)
        y = max(4, round(head_y - img.height))
        self.bubble.draw(img, x, y, opacity * min(1.0, self.actor.beam * 1.5))

    def _draw_stop(self, now: float) -> None:
        """A Stop button appears beside the hologram while you hover it, during a task or a takeover."""
        working = self.fade_target > 0 or bool(self.recording_text)
        if not (self.show_hologram and self.actor.visible and working):
            self.stop_btn.hide()
            self._stop_rect = None
            return
        p = wt.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        ax, ay = self.actor.x, self.actor.y
        bx, by = round(ax + self.figure_height * 0.42), round(ay - self.figure_height * 0.62 - STOP_H / 2)
        bx = min(bx, self.sw - STOP_W - 4)
        over_holo = ax - 55 <= p.x <= ax + 55 and ay - self.figure_height - 20 <= p.y <= ay + 8
        over_btn = bx - 6 <= p.x <= bx + STOP_W + 6 and by - 6 <= p.y <= by + STOP_H + 6
        if not (over_holo or over_btn):
            self.stop_btn.hide()
            self._stop_rect = None
            self._mouse_was_down = False
            return
        hover_btn = bx <= p.x <= bx + STOP_W and by <= p.y <= by + STOP_H
        self.stop_btn.draw(_render_stop(hover_btn), bx, by, 1.0)
        self._stop_rect = (bx, by, bx + STOP_W, by + STOP_H)
        down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)  # VK_LBUTTON
        if hover_btn and self._mouse_was_down and not down and self.on_stop:  # click = press then release on it
            self.say_text, self.say_until = "Stopping…", now + 3
            try:
                self.on_stop()
            except Exception as e:
                print(f"[overlay] stop: {e}", file=sys.stderr)
        self._mouse_was_down = down and hover_btn

    def _apply_border(self, name: str) -> None:
        """Build the colour/shimmer strips and edge masks for a border style."""
        style = BORDER_STYLES.get(name, BORDER_STYLES["aurora"])
        self.style, perim = style, self.perim
        base = _cyclic_strip(style["colors"], perim)
        self.colors = Image.new("RGB", (perim * 2, 1))
        self.colors.paste(base, (0, 0))
        self.colors.paste(base, (perim, 0))
        shim = _shimmer_strip(perim)
        self.shimmer = Image.new("L", (perim * 2, 1))
        self.shimmer.paste(shim, (0, 0))
        self.shimmer.paste(shim, (perim, 0))
        self.masks = {"h": _edge_mask(self.sw, style["falloff"]), "v": _edge_mask(self.sh, style["falloff"])}
        # A pattern tile is twice as long as it needs to be, so it can scroll without a seam.
        self.tiles = {}
        draw_tile = {"digits": _digits_tile, "circuit": _circuit_tile}.get(style.get("pattern"))
        if draw_tile:
            color = style["colors"][0]
            self.tiles = {"h": draw_tile(self.sw * 2, EDGE * 2, color, 3), "v": draw_tile(EDGE, self.sh * 2, color, 7)}

    def _draw_aurora(self, t: float) -> None:
        sw, sh, perim, style = self.sw, self.sh, self.perim, self.style
        speed, depth = style["breathe"]
        breathe = (1 - depth) + depth * math.sin(t * speed)
        if style["flicker"]:
            breathe *= 1 - style["flicker"] * abs(math.sin(t * 23.0) * math.sin(t * 7.3))
        off_c = int(t * style["flow"]) % perim       # colours flow around the screen
        off_s = int(t * style["shimmer"]) % perim    # shimmer drifts its own way
        vlen = sh
        # perimeter order: top (L->R), right (T->B), bottom (R->L), left (B->T)
        segs = {"top": (0, sw), "right": (sw, vlen), "bottom": (sw + vlen, sw), "left": (2 * sw + vlen, vlen)}
        for name, (start, length) in segs.items():
            c = self.colors.crop((off_c + start, 0, off_c + start + length, 1))
            s = self.shimmer.crop((off_s + start, 0, off_s + start + length, 1))
            if name in ("bottom", "left"):
                c, s = c.transpose(Image.FLIP_LEFT_RIGHT), s.transpose(Image.FLIP_LEFT_RIGHT)
            mask = self.masks["h" if name in ("top", "bottom") else "v"]
            rgb = c.resize((length, EDGE), Image.NEAREST)
            alpha = ImageChops.multiply(mask, s.resize((length, EDGE), Image.NEAREST))
            img = Image.merge("RGBA", (*rgb.split(), alpha))  # edge at row 0, fading downward
            if self.tiles:
                img = self._with_pattern(img, name, length, mask, t)
            if name == "top":
                self.edges[name].draw(img, 0, 0, self.fade * breathe)
            elif name == "bottom":
                self.edges[name].draw(img.transpose(Image.FLIP_TOP_BOTTOM), 0, sh - EDGE, self.fade * breathe)
            elif name == "left":   # transpose: row 0 (the edge) becomes column 0 (the left side)
                self.edges[name].draw(img.transpose(Image.TRANSPOSE), 0, 0, self.fade * breathe)
            else:                  # right edge: transpose, then mirror so the edge is on the right
                self.edges[name].draw(img.transpose(Image.TRANSPOSE).transpose(Image.FLIP_LEFT_RIGHT), sw - EDGE, 0, self.fade * breathe)

    def _with_pattern(self, img: Image.Image, name: str, length: int, mask: Image.Image, t: float) -> Image.Image:
        """Falling digits or running circuits over the glow. Down the sides they fall the length of the screen, and across the
        top and bottom they drop through the band, with a scrolling sideways drift."""
        if name in ("left", "right"):
            # The strip is on its side here, so "along the strip" is down the screen.
            fall = int(t * 120) % self.sh
            tile = self.tiles["v"].crop((0, self.sh - fall, EDGE, 2 * self.sh - fall)).transpose(Image.TRANSPOSE)
        else:  # they fall through the band, wrapping round, with the columns drifting
            drop = int(t * 45) % EDGE
            drift = int(t * 14) % self.sw
            tile = self.tiles["h"].crop((drift, EDGE - drop, drift + self.sw, 2 * EDGE - drop))
        tile = tile.crop((0, 0, length, EDGE))
        if name in ("right", "bottom"):  # these get flipped when they're drawn, so they're flipped now to end up the right way
            tile = tile.transpose(Image.FLIP_TOP_BOTTOM)
        pattern = Image.merge("RGBA", (*tile.split()[:3], ImageChops.multiply(tile.getchannel("A"), mask.point(lambda v: min(255, v * 2)))))
        return Image.alpha_composite(img, pattern)

    def _draw_pill(self, t: float) -> None:
        key = (self.status, int(t * 2) % 2 == 0)  # re-render only when the text or the blinking dot changes
        if getattr(self, "_pill_key", None) != key:
            self._pill_key, self._pill_img = key, _render_pill(*key)
        img = self._pill_img
        self.pill.draw(img, (self.sw - img.width) // 2, 6, self.fade)

    TRAIL_SECONDS = 0.45

    def _draw_trail(self, now: float) -> None:
        """A fading comet tail behind the AI cursor while the AI moves the mouse."""
        if self.cur is None or now >= self.follow_until:
            self.trail = []
            self.trail_layer.hide()
            return
        if not self.trail or math.dist(self.trail[-1][:2], self.cur) > 1.5:
            self.trail.append((self.cur[0], self.cur[1], now))
        self.trail = [p for p in self.trail if now - p[2] < self.TRAIL_SECONDS]
        if len(self.trail) < 2:
            self.trail_layer.hide()
            return
        pad = 14
        x0, y0 = min(p[0] for p in self.trail) - pad, min(p[1] for p in self.trail) - pad
        x1, y1 = max(p[0] for p in self.trail) + pad, max(p[1] for p in self.trail) + pad
        img = Image.new("RGBA", (max(2, int(x1 - x0)), max(2, int(y1 - y0))), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        for (ax, ay, at), (bx, by, bt) in zip(self.trail, self.trail[1:]):
            f = 1 - (now - bt) / self.TRAIL_SECONDS  # 1 = newest
            col = (int(140 - 100 * f), int(90 + 160 * f), 255, int(210 * f))
            d.line([(ax - x0, ay - y0), (bx - x0, by - y0)], fill=col, width=max(2, int(9 * f)))
        img = Image.alpha_composite(img.filter(ImageFilter.GaussianBlur(3)), img)
        self.trail_layer.draw(img, x0, y0, self.fade)

    def _draw_cursor(self, now: float) -> None:
        if self.cur is None:
            self.cursor.hide()
            self.trail_layer.hide()
            return
        if self.glide:
            (x0, y0), (x1, y1), t0, dur, done = self.glide
            f = min(1.0, (now - t0) / dur)
            e = _ease(f)
            self.cur = (x0 + (x1 - x0) * e, y0 + (y1 - y0) * e)
            if f >= 1.0:
                done.set()
                self.glide = None
                self.hold_until = now + 0.4  # give the real pointer time to jump to the target
        elif (self.hide_cursor or now < self.follow_until) and now >= getattr(self, "hold_until", 0):
            # Follow the real pointer: it's hidden (the AI cursor *is* the pointer) or the AI is moving it.
            p = wt.POINT()
            user32.GetCursorPos(ctypes.byref(p))
            self.cur = (float(p.x), float(p.y))
        self._draw_trail(now)
        scale, alpha = 1.0, 1.0
        if self.spawn_t is not None:  # pop in: grow and fade in over 300 ms with a slight overshoot
            f = min(1.0, (now - self.spawn_t) / 0.3)
            scale = 0.35 + 0.65 * f + 0.12 * math.sin(f * math.pi)
            alpha = f
            if f >= 1.0:
                self.spawn_t = None
        img = self.cursor_img
        if scale != 1.0:
            size = max(8, int(CURSOR_BOX * scale))
            scaled = img.resize((size, size), Image.BILINEAR)
            img = Image.new("RGBA", (CURSOR_BOX, CURSOR_BOX), (0, 0, 0, 0))
            off = int(TIP - TIP * scale)  # keep the tip fixed while scaling
            img.paste(scaled, (off, off), scaled)
        live = [(x, y, t) for x, y, t in self.ripples if now - t < 0.6]
        self.ripples = live
        if live:
            img = img.copy()
            d = ImageDraw.Draw(img)
            for x, y, t in live:
                f = (now - t) / 0.6
                r = 6 + 34 * _ease(f)
                cx, cy = TIP + (x - self.cur[0]), TIP + (y - self.cur[1])
                a = int(230 * (1 - f))
                d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(0, 255, 210, a), width=3)
                d.ellipse([cx - r * 0.6, cy - r * 0.6, cx + r * 0.6, cy + r * 0.6], outline=(170, 120, 255, a), width=2)
        self.cursor.draw(img, round(self.cur[0]) - TIP, round(self.cur[1]) - TIP, self.fade * alpha)
