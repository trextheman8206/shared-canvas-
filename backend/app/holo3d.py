"""The hologram as a real 3D figure, drawn with a tiny software renderer (numpy + PIL, no GPU).

A low-poly humanoid (helmet head with a visor, tapered torso, jointed arms and legs, hands, feet)
is posed from the actor's state, turned (it sways while idle, shows its side walking and its back
climbing), projected with perspective, lit (soft key light + bright holographic rim) and painted
back to front. Then the hologram look goes on top: scanlines, flicker, glow, a projector ring and
the materialise beam. `render(pose, now)` returns a BOX_W x BOX_H RGBA image with the feet at
(FOOT_X, FOOT_Y), like the old 2D figure.
"""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .hologram import BOX_H, BOX_W, CORE, CYAN, FOOT_X, FOOT_Y, HEIGHT

FOCAL = 260.0               # perspective strength (larger = flatter)
LIGHT = np.array([-0.45, 0.65, 0.62]) / np.linalg.norm([-0.45, 0.65, 0.62])
BASE = np.array([35.0, 165.0, 225.0])
RIM = np.array([175.0, 250.0, 255.0])
VISOR = np.array([235.0, 255.0, 255.0])


# --------------------------------------------------------------------------------------------
# Mesh building (body space: x right, y up, z towards the viewer; feet at y = 0, units = pixels)
# --------------------------------------------------------------------------------------------
class Mesh:
    def __init__(self) -> None:
        self.faces: list[np.ndarray] = []   # each (n, 3)
        self.refs: list[np.ndarray] = []    # a point inside the solid, to orient normals outward
        self.kinds: list[str] = []

    def add(self, pts, ref, kind="body") -> None:
        self.faces.append(np.asarray(pts, dtype=float))
        self.refs.append(np.asarray(ref, dtype=float))
        self.kinds.append(kind)


def _basis(axis: np.ndarray, hint=(1.0, 0.0, 0.0)) -> tuple[np.ndarray, np.ndarray]:
    a = axis / (np.linalg.norm(axis) or 1.0)
    h = np.asarray(hint, dtype=float)
    if abs(float(np.dot(a, h))) > 0.9:
        h = np.array([0.0, 0.0, 1.0])
    u = np.cross(a, h)
    u /= np.linalg.norm(u)
    return u, np.cross(a, u)


def tube(m: Mesh, a, b, ra, rb, segs=8, kind="body") -> None:
    """A tapered cylinder from joint a to joint b."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    u, v = _basis(b - a)
    ang = np.linspace(0, 2 * math.pi, segs, endpoint=False)
    ring_a = [a + ra * (math.cos(t) * u + math.sin(t) * v) for t in ang]
    ring_b = [b + rb * (math.cos(t) * u + math.sin(t) * v) for t in ang]
    mid = (a + b) / 2
    for i in range(segs):
        j = (i + 1) % segs
        m.add([ring_a[i], ring_a[j], ring_b[j], ring_b[i]], mid, kind)


def ellipsoid(m: Mesh, c, rx, ry, rz, nu=10, nv=6, kind="body", visor=None) -> None:
    """A low-poly ellipsoid; faces whose centre falls in `visor(local_point) -> bool` get the visor kind."""
    c = np.asarray(c, float)
    pts = [[c + np.array([rx * math.sin(p) * math.cos(t), ry * math.cos(p), rz * math.sin(p) * math.sin(t)])
            for t in np.linspace(0, 2 * math.pi, nu, endpoint=False)]
           for p in np.linspace(0, math.pi, nv + 1)]
    for i in range(nv):
        for j in range(nu):
            k = (j + 1) % nu
            quad = [pts[i][j], pts[i][k], pts[i + 1][k], pts[i + 1][j]]
            centre = np.mean(quad, axis=0) - c
            m.add(quad, c, "visor" if visor is not None and visor(centre) else kind)


def torso(m: Mesh, rings, kind: str = "body") -> None:
    """Stacked elliptical rings [(centre, rx, rz), ...] bottom to top, with capped ends."""
    segs = 10
    ang = np.linspace(0, 2 * math.pi, segs, endpoint=False)
    loops = [[np.asarray(c, float) + np.array([rx * math.cos(t), 0.0, rz * math.sin(t)]) for t in ang]
             for c, rx, rz in rings]
    ref = np.mean([np.asarray(c, float) for c, _, _ in rings], axis=0)
    for lo, hi in zip(loops, loops[1:]):
        for i in range(segs):
            j = (i + 1) % segs
            m.add([lo[i], lo[j], hi[j], hi[i]], ref, kind)
    for loop, (c, _, _) in ((loops[0], rings[0]), (loops[-1], rings[-1])):
        for i in range(segs):
            m.add([np.asarray(c, float), loop[i], loop[(i + 1) % segs]], ref, kind)


def _dir(angle: float, spread: float = 0.0) -> np.ndarray:
    """Limb direction from a swing angle (0 = straight down, +ve = forward towards the viewer)."""
    d = np.array([spread, -math.cos(angle), math.sin(angle)])
    return d / np.linalg.norm(d)


def _rot_y(yaw: float) -> np.ndarray:
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


# --------------------------------------------------------------------------------------------
# Posing
# --------------------------------------------------------------------------------------------
def pose_angles(mode: str, phase: float, now: float) -> dict:
    """Swing angles for legs (thigh a, knee k) and arms (a, elbow e, spread) per gait."""
    if mode == "walk":
        sw = math.sin(phase * 11)
        return {"legs": [(0.5 * sw, max(0.0, -sw) * 0.9), (-0.5 * sw, max(0.0, sw) * 0.9)],
                "arms": [(-0.45 * sw, 0.35, 0.12), (0.45 * sw, 0.35, 0.12)], "bob": abs(sw) * 0.8}
    if mode == "climb":
        c = math.sin(phase * 9)
        return {"legs": [(0.9 + 0.5 * c, 1.6), (0.35 - 0.5 * c, 1.2)],
                "arms": [(math.pi - 0.35 + 0.3 * c, 0.3, 0.25), (math.pi - 0.35 - 0.3 * c, 0.3, 0.25)], "bob": 0.0}
    if mode in ("jump", "fall"):
        return {"legs": [(0.85, 1.4), (0.2, 0.9)], "arms": [(2.3, 0.2, 0.55), (2.3, 0.2, 0.55)], "bob": 0.0}
    if mode == "held":  # dangling from your mouse: arms up, legs kicking a little
        k = math.sin(now * 6)
        return {"legs": [(0.25 * k, 0.3), (-0.25 * k, 0.3)], "arms": [(2.75, 0.1, 0.55), (2.75, 0.1, 0.55)], "bob": 0.0}
    breathe = math.sin(now * 2.2)
    return {"legs": [(0.0, 0.05), (0.0, 0.05)], "arms": [(0.1, 0.18, 0.16), (0.1, 0.18, 0.16)], "bob": 0.5 * breathe}


def yaw_for(mode: str, facing: int, beam: float, now: float) -> float:
    if mode in ("beam_in", "beam_out") or beam < 1.0:
        return (1.0 - beam) * 5.0 + 0.35 * math.sin(now * 0.7)   # spins as it materialises
    if mode in ("walk", "jump", "fall"):
        return facing * 1.2
    if mode == "climb":
        return math.pi
    if mode == "held":
        return 0.35 * math.sin(now * 2.5)
    return 0.45 * math.sin(now * 0.7)                              # idle: slow sway shows it's 3D


def clothes(m: Mesh, look: dict, joints: dict) -> None:
    """What it's wearing, built just outside the same joints, so it moves with the body."""
    hip_y, chest_y = joints["hip_y"], joints["chest_y"]
    top, bottom = look.get("top", "none"), look.get("bottom", "none")
    if top != "none":
        torso(m, [((0, hip_y + 1, 0), 6.0, 4.0), ((0, hip_y + 4.5, 0), 5.6, 3.9), ((0, hip_y + 11, 0), 7.0, 4.5), ((0, chest_y - 2, 0), 8.7, 5.0), ((0, chest_y + 2.4, 0), 6.7, 4.2)], kind="top")
        for shoulder, elbow, hand in joints["arms"]:
            ellipsoid(m, shoulder, 3.8, 3.6, 3.6, nu=8, nv=4, kind="top")
            if top == "tee":
                tube(m, shoulder, shoulder + (elbow - shoulder) * 0.55, 2.8, 2.5, kind="top")
            else:
                tube(m, shoulder, elbow, 2.8, 2.4, kind="top")
                tube(m, elbow, hand, 2.4, 2.0, kind="top")
        if top == "hoodie":
            head = joints["head"]
            ellipsoid(m, head + np.array([0.0, -5.2, -4.2]), 6.2, 3.6, 4.0, nu=10, nv=5, kind="top")
    if bottom != "none":
        torso(m, [((0, hip_y - 3, 0), 6.2, 4.1), ((0, hip_y + 4.2, 0), 5.5, 3.8)], kind="bottom")
        for hip, knee, ankle in joints["legs"]:
            if bottom == "shorts":
                tube(m, hip, hip + (knee - hip) * 0.75, 3.5, 3.1, kind="bottom")
            else:
                tube(m, hip, knee, 3.5, 2.9, kind="bottom")
                tube(m, knee, ankle, 2.9, 2.3, kind="bottom")
    if look.get("shoes", "none") != "none":
        for _, _, ankle in joints["legs"]:
            ellipsoid(m, ankle + np.array([0.0, -0.7, 1.7]), 2.5, 1.9, 3.9, nu=8, nv=4, kind="shoes")
    hat = look.get("hat", "none")
    if hat != "none":
        head = joints["head"]
        ellipsoid(m, head + np.array([0.0, 3.4, 0.0]), 6.2, 4.2, 6.4, nu=12, nv=5, kind="hat")
        if hat == "cap":
            ellipsoid(m, head + np.array([0.0, 2.6, 6.2]), 4.6, 0.9, 4.2, nu=10, nv=3, kind="hat")


def fox_parts(m: Mesh, joints: dict, yaw_tail: float, dressed: bool = False) -> None:
    """What makes it a fox, in the colors of the big one: muzzle, ears, cream chest, dark socks and gloves, and the brush."""
    head, chest_y, hip_y = joints["head"], joints["chest_y"], joints["hip_y"]
    ellipsoid(m, head + np.array([0.0, -1.5, 4.8]), 2.9, 2.1, 4.2, nu=10, nv=5, kind="cream")
    ellipsoid(m, head + np.array([0.0, -0.8, 8.8]), 1.1, 0.9, 0.9, nu=6, nv=3, kind="nose")
    for side in (-1, 1):
        base = head + np.array([side * 3.4, 4.6, -0.2])
        tip = head + np.array([side * 5.6, 12.4, -0.6])
        tube(m, base, tip, 2.3, 0.3, segs=6)
        tube(m, base + np.array([0.0, 0.4, 0.9]), tip + np.array([0.0, -1.0, 0.45]), 1.3, 0.2, segs=5, kind="cream")
        ellipsoid(m, head + np.array([side * 2.5, 1.3, 4.5]), 1.15, 0.85, 0.8, nu=6, nv=3, kind="eye")
        ellipsoid(m, head + np.array([side * 4.4, -1.8, 2.0]), 2.0, 2.2, 1.8, nu=6, nv=3, kind="cream")  # cheek ruff
    if not dressed:
        ellipsoid(m, np.array([0.0, chest_y - 3.0, 2.5]), 4.6, 9.4, 2.8, nu=10, nv=5, kind="cream")
    # The tail: a thick brush behind, swinging gently, with a white tip.
    points = [np.array([0.0, hip_y + 1, -3.0])]
    for i, (dy, dz) in enumerate(((-5.5, -5.0), (-7.0, -5.5), (-6.5, -3.5), (-5.0, -1.5))):
        points.append(points[-1] + np.array([3.2 + yaw_tail * (i + 1) * 1.2, dy, dz]))  # off to one side, so you can see it from the front
    radii = (2.4, 4.1, 4.7, 3.8, 0.7)
    for i in range(4):
        tube(m, points[i], points[i + 1], radii[i], radii[i + 1], segs=8, kind="tip" if i == 3 else "body")
    for shin, foot in joints["socks"]:
        tube(m, shin, foot, 2.45, 1.95, segs=8, kind="dark")
    for elbow, hand in joints["gloves"]:
        tube(m, elbow + (hand - elbow) * 0.45, hand, 1.95, 1.6, segs=8, kind="dark")


def build(pose: dict, now: float, look: dict | None = None) -> tuple[Mesh, np.ndarray, float, int | None]:
    """The posed mesh in body space, the hand that points (if any) and the yaw."""
    look = look or {}
    mode, phase = pose["mode"], pose["phase"]
    ang = pose_angles(mode, phase, now)
    yaw = yaw_for(mode, pose["facing"], pose["beam"], now)
    bob = ang["bob"]
    m = Mesh()

    hip_y, chest_y = 30.0 + bob * 0.3, 50.0 + bob * 0.5
    hips = [np.array([s * 4.0, hip_y, 0.0]) for s in (-1, 1)]
    shoulders = [np.array([s * 8.2, chest_y, 0.0]) for s in (-1, 1)]
    joints: dict = {"hip_y": hip_y, "chest_y": chest_y, "legs": [], "arms": [], "socks": [], "gloves": []}

    # legs, knees, feet
    for hip, (a, k) in zip(hips, ang["legs"]):
        knee = hip + _dir(a) * 15.0
        ankle = knee + _dir(a - k) * 14.0
        tube(m, hip, knee, 2.9, 2.3)
        tube(m, knee, ankle, 2.3, 1.7)
        ellipsoid(m, knee, 2.3, 2.3, 2.3, nu=6, nv=3)
        ellipsoid(m, ankle + np.array([0.0, -0.6, 1.6]), 2.0, 1.4, 3.3, nu=8, nv=4, kind="dark" if look.get("figure") == "fox" else "body")
        joints["legs"].append((hip, knee, ankle))
        joints["socks"].append((knee + (ankle - knee) * 0.4, ankle))

    # torso: pelvis -> waist -> chest -> shoulders
    torso(m, [((0, hip_y - 1.5, 0), 5.8, 3.6), ((0, hip_y + 4, 0), 5.0, 3.3), ((0, hip_y + 11, 0), 6.4, 3.9),
              ((0, chest_y - 2, 0), 8.0, 4.4), ((0, chest_y + 1.8, 0), 6.0, 3.6)])
    neck_top = np.array([0.0, chest_y + 6.0, 0.0])
    tube(m, (0, chest_y + 1.5, 0), neck_top, 2.1, 1.9, segs=6)
    head_c = np.array([0.0, chest_y + 10.5 + bob * 0.2, 0.0])
    joints["head"] = head_c
    if look.get("figure") == "fox":
        ellipsoid(m, head_c, 5.0, 5.4, 5.4, nu=12, nv=7)
    else:
        ellipsoid(m, head_c, 5.6, 6.3, 5.8, nu=12, nv=7,
                  visor=lambda p: p[2] > 2.6 and -2.4 < p[1] < 2.0 and abs(p[0]) < 4.6)

    # arms (one may point at the target instead)
    point_hand, hands = None, []
    point = pose.get("point")
    pointing_side = None
    if point is not None and mode in ("idle", "walk"):
        wd = np.array([point[0], -point[1], 0.35 * math.hypot(*point)])
        wd /= np.linalg.norm(wd) or 1.0
        body_dir = _rot_y(-yaw) @ wd
        sx = [(_rot_y(yaw) @ s)[0] for s in shoulders]
        pointing_side = int(np.argmax(sx) if point[0] >= 0 else np.argmin(sx))
    for i, (shoulder, (a, e, spread)) in enumerate(zip(shoulders, ang["arms"])):
        side = -1 if i == 0 else 1
        if i == pointing_side:
            elbow = shoulder + body_dir * 10.5
            hand = elbow + body_dir * 10.5
        else:
            elbow = shoulder + _dir(a, side * spread) * 10.5
            hand = elbow + _dir(a + e, side * spread) * 10.0
        ellipsoid(m, shoulder, 3.3, 3.1, 3.1, nu=8, nv=4)
        tube(m, shoulder, elbow, 2.2, 1.8)
        tube(m, elbow, hand, 1.8, 1.4)
        ellipsoid(m, elbow, 1.9, 1.9, 1.9, nu=6, nv=3)
        ellipsoid(m, hand, 1.9, 2.1, 1.9, nu=6, nv=4, kind="dark" if look.get("figure") == "fox" else "body")
        hands.append(hand)
        joints["arms"].append((shoulder, elbow, hand))
        joints["gloves"].append((elbow, hand))
    if pointing_side is not None:
        point_hand = hands[pointing_side]
    if look.get("figure") == "fox":
        fox_parts(m, joints, math.sin(now * 1.6) * 0.5 + (math.sin(phase * 11) * 0.6 if mode == "walk" else 0.0), look.get("top", "none") != "none")
    clothes(m, look, joints)
    return m, point_hand, yaw, pointing_side


# --------------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------------
def _project(p: np.ndarray, fx: float, fy: float, scale: float) -> np.ndarray:
    """World (rotated body space, origin at the feet) -> supersampled image pixels."""
    k = FOCAL / (FOCAL - p[..., 2])
    return np.stack([fx + p[..., 0] * k * scale, fy - p[..., 1] * k * scale], axis=-1)


def _rgb(value: str, fallback: tuple) -> np.ndarray:
    try:
        return np.array([int(value[i:i + 2], 16) for i in (1, 3, 5)], dtype=float)
    except (TypeError, ValueError):
        return np.array(fallback, dtype=float)


DEFAULT_LOOK = {"figure": "hologram", "size": 1.0, "color": "#23a5e1", "fur": "#c8622a", "top": "none", "top_color": "#2f3b52", "bottom": "none", "bottom_color": "#232a3a", "shoes": "none", "shoes_color": "#e6e6e6", "hat": "none", "hat_color": "#b91c1c"}
CHOICES = {"figure": ("hologram", "fox"), "top": ("none", "tee", "shirt", "hoodie"), "bottom": ("none", "shorts", "pants"), "shoes": ("none", "shoes"), "hat": ("none", "cap", "beanie")}
SMALLEST, BIGGEST = 0.5, 2.5


def clean_look(value) -> dict:
    """Only what's known gets through: this ends up in a settings file and in every frame."""
    value = value if isinstance(value, dict) else {}
    look = dict(DEFAULT_LOOK)
    for key, options in CHOICES.items():
        if value.get(key) in options:
            look[key] = value[key]
    for key in ("color", "fur", "top_color", "bottom_color", "shoes_color", "hat_color"):
        text = str(value.get(key, ""))
        if len(text) == 7 and text[0] == "#" and all(c in "0123456789abcdefABCDEF" for c in text[1:]):
            look[key] = text
    try:
        look["size"] = round(max(SMALLEST, min(BIGGEST, float(value.get("size", 1.0)))), 2)
    except (TypeError, ValueError):
        pass
    return look


def render(pose: dict, now: float, look: dict | None = None) -> Image.Image:
    look = {**DEFAULT_LOOK, **(look or {})}
    size = float(look["size"])
    fox = look["figure"] == "fox"
    # Sharp at any size: bigger means more pixels, not a stretched picture.
    SS = 2 if size <= 1.0 else 3
    W, H = int(BOX_W * size) * SS, int(BOX_H * size) * SS
    unit = SS * size
    scale = unit * HEIGHT / 66.0
    fx, fy = FOOT_X * unit, FOOT_Y * unit - pose["lift"] * unit
    mesh, hand, yaw, _ = build(pose, now, look)
    R = _rot_y(yaw)

    body = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mask = Image.new("L", (W, H), 0)
    d, dm = ImageDraw.Draw(body), ImageDraw.Draw(mask)
    beam = pose["beam"]
    cut_y = None
    if beam < 1.0:  # materialise from the feet up
        cut_y = fy - (HEIGHT + 4) * unit * beam

    # All faces at once: triangles are padded to quads by repeating their last corner.
    quads = np.stack([f if len(f) == 4 else np.vstack([f, f[-1:]]) for f in mesh.faces])   # (F, 4, 3)
    w = quads @ R.T
    refs = np.stack(mesh.refs) @ R.T
    centres = w.mean(axis=1)
    normals = np.cross(w[:, 2] - w[:, 0], w[:, 3] - w[:, 1])  # diagonals: robust for degenerate quads
    length = np.linalg.norm(normals, axis=1)
    ok = length > 1e-9
    normals[ok] /= length[ok, None]
    flip = np.einsum("ij,ij->i", normals, centres - refs) < 0
    normals[flip] *= -1                                       # point outward
    keep = np.nonzero(ok & (normals[:, 2] > -0.08))[0]        # drop faces turned away from the viewer
    keep = keep[np.argsort(centres[keep, 2])]                  # far to near (painter's algorithm)

    n = normals[keep]
    diffuse = np.clip(n @ LIGHT, 0.0, None)[:, None]
    rim = ((1.0 - np.abs(n[:, 2])) ** 2.2)[:, None]
    palette = {"body": _rgb(look["fur"], (200, 98, 42)) if fox else _rgb(look["color"], BASE), "visor": VISOR, "cream": np.array([240.0, 226.0, 200.0]), "dark": np.array([40.0, 33.0, 30.0]),
               "nose": np.array([18.0, 15.0, 15.0]), "eye": np.array([210.0, 150.0, 40.0]), "tip": np.array([245.0, 240.0, 232.0]), "top": _rgb(look["top_color"], (47, 59, 82)),
               "bottom": _rgb(look["bottom_color"], (35, 42, 58)), "shoes": _rgb(look["shoes_color"], (230, 230, 230)), "hat": _rgb(look["hat_color"], (185, 28, 28))}
    base = np.stack([palette.get(mesh.kinds[i], BASE) for i in keep])
    if fox:
        # Lit like something solid, with a little unevenness from face to face so fur doesn't look like plastic.
        grain = 0.93 + 0.14 * ((keep * 2654435761 % 1000) / 1000.0)[:, None]
        furry = np.array([mesh.kinds[i] in ("body", "cream", "dark", "tip") for i in keep])[:, None]
        cols = np.clip(base * (0.42 + 0.72 * diffuse) * np.where(furry, grain, 1.0) + 30.0 * rim, 0, 255).astype(int)
        edges = cols
    else:
        rim_color = np.clip(_rgb(look["color"], BASE) * 0.5 + 135.0, 0, 255)
        cols = np.clip(base * (0.28 + 0.72 * diffuse) + rim_color * rim * 0.95, 0, 255).astype(int)
        edges = np.clip(cols * 1.25, 0, 255).astype(int)
    polys = _project(w[keep], fx, fy, scale)
    for poly, col, edge in zip(polys.tolist(), cols.tolist(), edges.tolist()):
        pts = [tuple(p) for p in poly]
        d.polygon(pts, fill=(*col, 255), outline=(*edge, 255))
        dm.polygon(pts, fill=255)

    if cut_y is not None:
        ImageDraw.Draw(mask).rectangle([0, 0, W, max(0, int(cut_y))], fill=0)
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gy = FOOT_Y * unit + 2 * unit
    k = HEIGHT / 66.0 * size  # ring and spark scale with the figure

    if fox:
        body.putalpha(mask)
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        if pose["mode"] != "held":
            ImageDraw.Draw(shadow).ellipse([fx - 15 * k * SS, gy - 3.5 * k * SS, fx + 15 * k * SS, gy + 3.5 * k * SS], fill=(0, 0, 0, int(95 * beam)))
            shadow = shadow.filter(ImageFilter.GaussianBlur(2 * SS))
        out = Image.alpha_composite(out, shadow)
        out = Image.alpha_composite(out, body)
    else:
        # hologram look: scanlines + flicker on the alpha, glow behind
        tint = tuple(int(v) for v in np.clip(_rgb(look["color"], BASE) * 0.6 + 100.0, 0, 255))
        t = now * 60
        rows = np.arange(H)
        scan = 160 + 95 * (0.5 + 0.5 * np.sin((rows + t) / (2.4 * SS)))
        scan[(rows // SS) % 3 == 2] *= 0.55
        flicker = 0.86 + 0.14 * math.sin(now * 37) * math.sin(now * 13.7)
        alpha = (np.asarray(mask, dtype=float) / 255.0) * (scan[:, None] / 255.0) * flicker * 0.92
        body.putalpha(Image.fromarray(np.clip(alpha * 255, 0, 255).astype(np.uint8)))
        if beam < 1.0:  # faint vertical beam behind the figure while it (de)materialises
            bw, ba = 14 * unit * HEIGHT / 66.0, int(55 * math.sin(beam * math.pi))
            beam_img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            bd = ImageDraw.Draw(beam_img)
            for i in range(int(bw)):
                a = int(ba * (1 - i / bw))
                for x in (fx - i, fx + i):
                    bd.line([(x, fy - (HEIGHT + 4) * unit), (x, gy)], fill=(*tint, a))
            out = Image.alpha_composite(out, beam_img)
        glow = Image.new("RGBA", (W, H), (*tint, 0))
        glow.putalpha(mask.filter(ImageFilter.GaussianBlur(6 * unit)).point(lambda v: min(255, int(v * 0.75 * flicker))))
        out = Image.alpha_composite(out, glow)
        out = Image.alpha_composite(out, body)
        od = ImageDraw.Draw(out)
        ring_a = int(170 * min(1.0, beam * 1.4) * (0.8 + 0.2 * math.sin(now * 5)))
        if pose["mode"] not in ("held",):  # projector ring on the ledge (not while you carry it)
            od.ellipse([fx - 16 * k * SS, gy - 4 * k * SS, fx + 16 * k * SS, gy + 4 * k * SS], outline=(*tint, ring_a), width=SS)
            od.ellipse([fx - 9 * k * SS, gy - 2 * k * SS, fx + 9 * k * SS, gy + 2 * k * SS], fill=(*tint, ring_a // 3))
    if pose.get("tapping") and hand is not None:  # a spark at the pointing fingertip
        hx, hy = _project(R @ hand, fx, fy, scale)
        rr = (3 + 3 * abs(math.sin(now * 14))) * SS
        ImageDraw.Draw(out).ellipse([hx - rr, hy - rr, hx + rr, hy + rr], outline=(255, 255, 255, 230), width=SS)
    return out.resize((W // SS, H // SS), Image.LANCZOS)
