"""Eye and head mouse: the webcam watches your face and drives the Windows cursor, in its own Python (with MediaPipe).

Eyes (the default): look where you want the cursor. A short calibration first (look at 9 dots) learns how your eyes and
head look at each part of the screen. Blink a little longer than normal to click. Nod up or down to scroll, turn your
head left or right to scroll sideways; the cursor holds still while you scroll.
Head: your head steers instead; looking straight at the screen puts the cursor in the middle.

Ctrl+Alt+M pauses and resumes from anywhere. Moving the real mouse takes over for a moment. Nothing is recorded or sent
anywhere: each camera frame is looked at once and dropped.

Talks to the app with JSON lines: status out on stdout, commands in on stdin ("stop", "pause", "resume", "recenter",
"calibrate", or {"set": {...settings}}).
"""
import argparse
import ctypes
import json
import math
import queue
import sys
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)  # its own handle: never change argtypes on the shared windll
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_int, ctypes.c_size_t]

LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP, WHEEL, HWHEEL = 0x0002, 0x0004, 0x0008, 0x0010, 0x0800, 0x01000
MOD_CONTROL, MOD_ALT, MOD_NOREPEAT, VK_M, WM_HOTKEY = 0x0002, 0x0001, 0x4000, 0x4D, 0x0312
DEFAULTS = {"mode": "eyes", "click": "blink", "speed": 1.0, "dwell_ms": 1000, "smoothing": 0.6, "camera": 0, "right_click": False,
            "head_scroll": True, "scroll_speed": 1.0, "calibration": None, "blink_min": 0.22}
# 16 dots: the middle first, then a 4×4 grid less one, snaking so the eyes never jump far
DOTS = [(0.5, 0.5), *[((0.06, 0.35, 0.65, 0.94)[c if r % 2 == 0 else 3 - c], (0.06, 0.35, 0.65, 0.94)[r]) for r in range(4) for c in range(4)]][:16]
NOD_START, TURN_START = 0.12, 0.16  # how far the nose moves (in eye-to-eye distances, about 12–15°) before it scrolls
BLINK_MAX = 1.5  # seconds: a click-blink is shorter than resting your eyes. The shortest is a setting (blink_min), 0.22 s to start:
# measured on this laptop, natural blinks were 0.03–0.15 s and deliberate slow ones 0.25–0.45 s.


def say(**fields):
    print(json.dumps(fields), flush=True)


class OneEuro:
    """Smooths jitter when still, keeps up when moving fast (Casiez et al.'s 1€ filter)."""

    def __init__(self, cutoff=1.0, beta=0.02, dcutoff=1.0):
        self.cutoff, self.beta, self.dcutoff = cutoff, beta, dcutoff
        self.x = self.dx = None
        self.t = None

    @staticmethod
    def _alpha(cutoff, dt):
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x, t):
        if self.x is None:
            self.x, self.dx, self.t = x, 0.0, t
            return x
        dt = max(1e-3, t - self.t)
        self.t = t
        dx = (x - self.x) / dt
        a_d = self._alpha(self.dcutoff, dt)
        self.dx = a_d * dx + (1 - a_d) * self.dx
        a = self._alpha(self.cutoff + self.beta * abs(self.dx), dt)
        self.x = a * x + (1 - a) * self.x
        return self.x


def screen_box():
    """The main screen, in real pixels (where the dots are shown and the cursor is aimed)."""
    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def cursor():
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


DRY = {"on": False}  # a try-out: clicks and scrolls are reported, not done


def click(right=False):
    if DRY["on"]:
        return
    down, up = (RIGHT_DOWN, RIGHT_UP) if right else (LEFT_DOWN, LEFT_UP)
    user32.mouse_event(down, 0, 0, 0, 0)
    time.sleep(0.03)
    user32.mouse_event(up, 0, 0, 0, 0)


def scroll(vertical=0, sideways=0):
    say(stage="scroll", up=int(vertical), right=int(sideways))
    if DRY["on"]:
        return
    if vertical:
        user32.mouse_event(WHEEL, 0, 0, int(vertical), 0)
    if sideways:
        user32.mouse_event(HWHEEL, 0, 0, int(sideways), 0)


def face_numbers(face):
    """Where the nose points (head) and where the irises sit in the eyes (gaze).
    The head is the nose against the outer corners of the eyes, in eye-to-eye distances: steadier than the edges of the
    face, which jitter. Straight ahead is about 0.5 across; turning right makes it bigger, nodding down makes the second one bigger."""
    p = lambda i: face[i]  # noqa: E731
    nose, outer_r, outer_l = p(1), p(33), p(263)
    mid_x, mid_y = (outer_r.x + outer_l.x) / 2, (outer_r.y + outer_l.y) / 2
    span = max(1e-6, math.hypot(outer_l.x - outer_r.x, outer_l.y - outer_r.y))
    head_x = 0.5 + (nose.x - mid_x) / span
    head_y = (nose.y - mid_y) / span
    eye_x, eye_y = [], []
    for iris, a, b, up, down in ((468, 33, 133, 159, 145), (473, 362, 263, 386, 374)):
        if len(face) > iris:
            width = max(1e-6, math.hypot(p(b).x - p(a).x, p(b).y - p(a).y))
            eye_x.append((p(iris).x - p(a).x) / max(1e-6, p(b).x - p(a).x))
            # Up and down against the line between the eye's corners (not the eyelids, which droop when you look down),
            # in eye widths, shifted so looking straight ahead is about 0.5.
            eye_y.append(0.5 + 4.0 * (p(iris).y - (p(a).y + p(b).y) / 2) / width)
    gaze_x = sum(eye_x) / len(eye_x) if eye_x else 0.5
    gaze_y = sum(eye_y) / len(eye_y) if eye_y else 0.5
    return head_x, head_y, gaze_x, gaze_y


def eye_openness(face):
    """How open each eye is: the gap between the lids over the eye's width (lower when closing). Both eyes, averaged."""
    p = lambda i: face[i]  # noqa: E731
    out = []
    for up, down, a, b in ((159, 145, 33, 133), (386, 374, 362, 263)):
        out.append(math.hypot(p(up).x - p(down).x, p(up).y - p(down).y) / max(1e-6, math.hypot(p(a).x - p(b).x, p(a).y - p(b).y)))
    return sum(out) / len(out)


class Blinks:
    """A blink is the eyes closing well below your own usual openness (learned as you go), so it works whatever the light
    or the camera's angle. Gives the length of each finished blink."""

    def __init__(self):
        self.usual, self.closed_since, self.opened_at, self.shut = None, None, None, False

    def update(self, openness, now):
        """Returns (eyes shut now, length of a blink that just finished or None). Eyelids hovering at the line don't
        flicker it: it closes below 60% of your usual openness and only opens again above 75%, and an opening shorter
        than a tenth of a second is part of the same blink."""
        if self.usual is None:
            self.usual = openness
        if self.shut:
            if openness > 0.75 * self.usual:
                self.opened_at = self.opened_at or now
                if now - self.opened_at >= 0.1:
                    length = self.opened_at - self.closed_since
                    self.shut, self.closed_since, self.opened_at = False, None, None
                    return False, length
            else:
                self.opened_at = None
            return True, None
        if openness < 0.6 * self.usual:
            self.shut, self.closed_since, self.opened_at = True, now, None
            return True, None
        self.usual += (openness - self.usual) * 0.03  # follows your open eyes slowly, never your blinks
        return False, None


def features(n):
    """What the calibration maps to the screen: the eyes, plus the head, since turning your head moves the irises too.
    Kept simple (straight lines), because 9 dots can't pin down anything fancier without it wandering off."""
    hx, hy, gx, gy = n
    return [1.0, gx, gy, hx, hy, gy * gy]  # the slight bend up and down that eyes have; 16 dots are enough to learn it


def accuracy(calibration, samples):
    """How far off the calibration is on its own dots, as a share of the screen (0.05 = 5%)."""
    misses = [math.hypot(px - sx, py - sy) for n, (sx, sy) in samples for px, py in [predict(calibration, n)]]
    return sum(misses) / len(misses) if misses else 1.0


def fit(samples):
    """Least squares from features to screen x and y, each 0..1. samples: [(numbers, (sx, sy))]."""
    import numpy as np
    a = np.array([features(n) for n, _ in samples])
    out = []
    for axis in (0, 1):
        b = np.array([s[axis] for _, s in samples])
        # A little ridge pull towards zero (not on the constant), so a head that barely moved can't get a huge weight.
        ridge = np.diag([0.0, 1e-4, 1e-4, 1e-3, 1e-3, 1e-3])
        coef = np.linalg.solve(a.T @ a + ridge, a.T @ b)
        out.append([float(c) for c in coef])
    return out


def predict(calibration, n):
    f = features(n)
    return tuple(sum(c * v for c, v in zip(row, f)) for row in calibration)


class Calibration:
    """A full-screen window that shows one dot at a time. Collects what the face looks like for each dot."""

    def __init__(self):
        import tkinter as tk
        self.tk = tk.Tk()
        self.tk.attributes("-fullscreen", True)
        self.tk.attributes("-topmost", True)
        self.tk.configure(bg="#0b1020", cursor="none")
        self.w, self.h = self.tk.winfo_screenwidth(), self.tk.winfo_screenheight()
        self.canvas = tk.Canvas(self.tk, width=self.w, height=self.h, bg="#0b1020", highlightthickness=0)
        self.canvas.pack()
        self.canvas.create_text(self.w / 2, self.h / 2 - 90, fill="#e6ebf5", font=("Segoe UI", 20),
                                text="Keep your head still and follow the dot with your eyes")
        self.index, self.started, self.samples, self.current = 0, None, [], []  # the clock starts when your face is first seen
        self.tk.bind("<Escape>", lambda e: self.cancel())
        self.cancelled = False
        self._draw()

    def cancel(self):
        self.cancelled = True

    def _draw(self):
        self.canvas.delete("dot")
        x, y = DOTS[self.index]
        cx, cy = x * self.w, y * self.h
        for r, color in ((22, "#22d3ee"), (6, "#0b1020")):
            self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="", tags="dot")

    def step(self, numbers, eyes_closed):
        """Call once a frame. Returns the finished samples when done, None while going, or "cancel"."""
        self.tk.update()
        if self.cancelled:
            self.tk.destroy()
            return "cancel"
        if self.started is None:
            if not numbers:
                return None
            self.started = time.monotonic()
        age = time.monotonic() - self.started
        if 0.6 < age < 2.0 and numbers and not eyes_closed:  # the eyes have settled on the dot
            self.current.append(numbers)
        if age >= 2.0:
            if self.current:
                mid = [sorted(v)[len(v) // 2] for v in zip(*self.current)]  # the middle of each, so a glance away doesn't count
                self.samples.append((tuple(mid), DOTS[self.index]))
            self.index, self.started, self.current = self.index + 1, time.monotonic(), []
            if self.index >= len(DOTS):
                self.tk.destroy()
                return self.samples
            self._draw()
        return None


def commands(inbox):
    for line in sys.stdin:
        line = line.strip()
        if line:
            try:
                inbox.put(json.loads(line) if line.startswith("{") else line)
            except ValueError:
                pass


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model", required=True)
    p.add_argument("--settings", default="{}")
    a = p.parse_args()
    settings = {**DEFAULTS, **json.loads(a.settings)}
    DRY["on"] = bool(json.loads(a.settings).get("dry_run"))
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels on scaled screens
    except Exception:
        pass
    import cv2
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    marker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=a.model), running_mode=vision.RunningMode.VIDEO, num_faces=1,
        output_face_blendshapes=True))
    camera = cv2.VideoCapture(int(settings["camera"]), cv2.CAP_DSHOW)
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    if not camera.isOpened():
        say(stage="error", error="The webcam couldn't be opened. Is another app using it?")
        return
    # The pause key: Ctrl+Alt+M, or a spare if another program already has it.
    hotkey = next((name for name, mods, key in (("Ctrl+Alt+M", MOD_CONTROL | MOD_ALT, VK_M), ("Ctrl+Alt+Shift+M", MOD_CONTROL | MOD_ALT | 0x0004, VK_M),
                                               ("Ctrl+Alt+F12", MOD_CONTROL | MOD_ALT, 0x7B))
                   if user32.RegisterHotKey(None, 1, mods | MOD_NOREPEAT, key)), "")
    inbox = queue.Queue()
    threading.Thread(target=commands, args=(inbox,), daemon=True).start()

    fx, fy = OneEuro(), OneEuro()
    neutral = None  # the head and eyes when looking straight at the middle of the screen
    placed = cursor()
    paused, running, calibrating = False, True, None
    manual_until = 0.0
    still_since, still_at, armed, clicked_at = None, None, True, (0, 0)
    blinks, mouth_open, brows_up = Blinks(), False, False
    settling = []  # the first second of a face: its middle becomes the resting head
    scroll_left = [0.0, 0.0]
    shift, recenter_eyes = [0.0, 0.0], False  # a nudge on top of the calibration, set by Recenter
    frames, last_report, seen_face, last_t = 0, time.monotonic(), time.monotonic(), time.monotonic()
    if settings["mode"] == "eyes" and not settings.get("calibration"):
        calibrating = Calibration()
    say(stage="started", hotkey=hotkey, calibrated=bool(settings.get("calibration")))
    while running:
        while not inbox.empty():
            cmd = inbox.get()
            if cmd == "stop":
                running = False
            elif cmd == "pause":
                paused = True
            elif cmd == "resume":
                paused, neutral = False, None
            elif cmd == "recenter":  # you're looking at the middle of the screen: that's the new middle for eyes and for nodding
                paused, neutral, recenter_eyes = False, None, True
            elif cmd == "calibrate" and not calibrating:
                calibrating = Calibration()
            elif isinstance(cmd, dict) and isinstance(cmd.get("set"), dict):
                settings.update({k: v for k, v in cmd["set"].items() if k in DEFAULTS})
                neutral = None
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            if msg.message == WM_HOTKEY:
                paused, neutral = not paused, None
                say(stage="paused" if paused else "resumed")
        ok, frame = camera.read()
        if not ok:
            time.sleep(0.05)
            continue
        now = time.monotonic()
        dt, last_t = now - last_t, now
        frames += 1
        rgb = cv2.cvtColor(cv2.flip(frame, 1), cv2.COLOR_BGR2RGB)  # mirrored, so turning right moves right
        found = marker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), int(now * 1000))
        if now - last_report > 1.0:
            say(stage="tracking", fps=round(frames / (now - last_report), 1), face=bool(found.face_landmarks), paused=paused, hotkey=hotkey,
                calibrating=bool(calibrating), calibrated=bool(settings.get("calibration")))
            frames, last_report = 0, now
        shapes = {c.category_name: c.score for c in found.face_blendshapes[0]} if found.face_blendshapes else {}
        numbers = face_numbers(found.face_landmarks[0]) if found.face_landmarks else None
        eyes_closed, blink_length = (blinks.update(eye_openness(found.face_landmarks[0]), now) if found.face_landmarks else (False, None))
        if DRY["on"] and numbers:  # numbers only, for tuning: how open the eyes are, and where the head points
            say(stage="debug", t=round(now, 2), open=round(eye_openness(found.face_landmarks[0]), 3), usual=round(blinks.usual, 3),
                shut=eyes_closed, hx=round(numbers[0], 3), hy=round(numbers[1], 3))
        if calibrating:
            done = calibrating.step(numbers, eyes_closed)
            if done == "cancel":
                calibrating = None
                say(stage="calibration_cancelled")
            elif done is not None:
                calibrating = None
                if len(done) >= 10:
                    settings["calibration"] = fit(done)
                    neutral, fx, fy, shift = None, OneEuro(), OneEuro(), [0.0, 0.0]
                    say(stage="calibrated", calibration=settings["calibration"], dots=len(done), off=round(accuracy(settings["calibration"], done), 3))
                else:
                    say(stage="calibration_failed", error="Your face wasn't seen at enough dots. Sit facing the camera and try again.")
            continue
        if not numbers:
            if now - seen_face > 1.0:
                neutral = None
            continue
        seen_face = now
        hx, hy, gx, gy = numbers
        here = cursor()
        if abs(here[0] - placed[0]) > 6 or abs(here[1] - placed[1]) > 6:  # the real mouse moved: it wins for a moment
            manual_until, placed = now + 1.5, here
        if paused or now < manual_until:
            continue
        if neutral is None:  # the resting head: the middle of the first second, so one odd frame can't set it
            if not eyes_closed:
                settling.append(numbers)
            if len(settling) < 10:
                continue
            neutral = tuple(sorted(v)[len(v) // 2] for v in zip(*settling))
            settling = []
            fx, fy = OneEuro(), OneEuro()
        left, top, width, height = screen_box()
        mode = settings["mode"]
        # Scrolling with the head (in eyes mode): nod up or down, turn left or right. The cursor holds still meanwhile.
        nod, turn = hy - neutral[1], hx - neutral[0]
        scrolling = False
        if mode == "eyes" and settings.get("head_scroll") and (abs(nod) > NOD_START or abs(turn) > TURN_START):
            scrolling = True
            rate = 600 * float(settings["scroll_speed"])  # wheel units a second at the threshold, more the further you go
            if abs(nod) > NOD_START:
                scroll_left[0] += -math.copysign(rate * (1 + 6 * (abs(nod) - NOD_START)), nod) * dt
            if abs(turn) > TURN_START:
                scroll_left[1] += math.copysign(rate * (1 + 6 * (abs(turn) - TURN_START)), turn) * dt
        elif not eyes_closed:  # sitting a little differently over time: the resting head follows slowly, never a nod
            neutral = (neutral[0] + (hx - neutral[0]) * 0.01, neutral[1] + (hy - neutral[1]) * 0.01, *neutral[2:])
            whole = [int(scroll_left[0] / 40) * 40, int(scroll_left[1] / 40) * 40]
            if whole[0] or whole[1]:
                scroll(whole[0], whole[1])
                scroll_left = [scroll_left[0] - whole[0], scroll_left[1] - whole[1]]
        else:
            scroll_left = [0.0, 0.0]
        # Where the cursor goes
        target = None
        if mode == "eyes" and settings.get("calibration") and not eyes_closed:
            sx, sy = predict(settings["calibration"], numbers)
            if recenter_eyes:
                shift, recenter_eyes = [0.5 - sx, 0.5 - sy], False
                say(stage="recentered", shift=[round(v, 3) for v in shift])
            if not scrolling:
                target = (left + (sx + shift[0]) * width, top + (sy + shift[1]) * height)
        elif mode == "head" and not eyes_closed:
            gain = 2.4 * float(settings["speed"])
            target = (left + width / 2 + (hx - neutral[0]) * gain * width, top + height / 2 + (hy - neutral[1]) * gain * 1.6 * height)
        if target:
            fx.cutoff = fy.cutoff = max(0.05, (1.5 if mode == "head" else 0.9) - float(settings["smoothing"]) * (1.4 if mode == "head" else 0.85))
            x = int(min(left + width - 1, max(left, fx(target[0], now))))
            y = int(min(top + height - 1, max(top, fy(target[1], now))))
            user32.SetCursorPos(x, y)
            placed = (x, y)
        else:
            x, y = placed
        # Clicks
        how = settings["click"]
        if how == "blink":
            if blink_length and float(settings["blink_min"]) <= blink_length <= BLINK_MAX:
                click()
                say(stage="click", how="blink", seconds=round(blink_length, 2))
        elif how == "dwell" and not scrolling:
            if still_at is None or math.hypot(x - still_at[0], y - still_at[1]) > (40 if mode == "eyes" else 18):
                still_at, still_since = (x, y), now
            if armed and still_since and (now - still_since) * 1000 >= int(settings["dwell_ms"]):
                click()
                say(stage="click", how="dwell")
                armed, clicked_at = False, (x, y)
            if not armed and math.hypot(x - clicked_at[0], y - clicked_at[1]) > 60:
                armed = True
        elif how == "mouth":
            open_now = shapes.get("jawOpen", 0) > 0.45
            if open_now and not mouth_open:
                click()
                say(stage="click", how="mouth")
            mouth_open = open_now
        if settings.get("right_click"):
            up_now = shapes.get("browInnerUp", 0) > 0.7
            if up_now and not brows_up:
                click(right=True)
                say(stage="click", how="eyebrows", right=True)
            brows_up = up_now
    camera.release()
    say(stage="stopped")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # say why, so the app can show it
        say(stage="error", error=f"{type(e).__name__}: {str(e)[:300]}")
