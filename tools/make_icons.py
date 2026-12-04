"""Draws Shared Canvas's own icons and builds them into a font, so every place in the app, the phone pages and the tools
shows them instead of emoji, with no code changes needed where an icon is used. Run this after changing a drawing:

    python tools/make_icons.py

It writes frontend/src/icons.css, and puts the font into the pages that can't import that file.
Icons are drawn on a 24-unit grid with y going down, in one line weight. Each closed shape also gets a soft fill behind its
outline, in the text's own colour, so they're two-tone and still match light and dark mode (a COLRv1 colour font).
"""
from __future__ import annotations

import base64
import math
import re
from io import BytesIO
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

ROOT = Path(__file__).resolve().parent.parent
FAMILY = "SCIcons"
TINT = 0.22  # how strong the fill behind the outline is
SCALE, LEFT, TOP = 37.5, 50, 800


def _area(points):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1])) / 2


class Icon:
    def __init__(self) -> None:
        self.contours: list[list[tuple[float, float]]] = []
        self.fills: list[list[tuple[float, float]]] = []  # the soft second tone

    def _add(self, points, hole=False):
        points = list(points)
        if (_area(points) > 0) != hole:  # on the grid, y runs down: positive area is clockwise on screen, and flips in the font
            points.reverse()
        self.contours.append(points)
        return self

    def shape(self, *points):
        return self._add(points)

    def cut(self, *points):
        return self._add(points, hole=True)

    def disk(self, x, y, r, n=28):
        return self._add([(x + r * math.cos(i * 2 * math.pi / n), y + r * math.sin(i * 2 * math.pi / n)) for i in range(n)])

    def hole(self, x, y, r, n=28):
        return self._add([(x + r * math.cos(i * 2 * math.pi / n), y + r * math.sin(i * 2 * math.pi / n)) for i in range(n)], hole=True)

    def ring(self, x, y, r, w=2):
        if r > 3:
            self.tint(*[(x + r * math.cos(i * 2 * math.pi / 36), y + r * math.sin(i * 2 * math.pi / 36)) for i in range(36)])
        return self.disk(x, y, r + w / 2, 36).hole(x, y, r - w / 2, 36)

    def tint(self, *points):
        """A soft fill for an area, behind the lines."""
        points = list(points)
        if _area(points) > 0:
            points.reverse()
        self.fills.append(points)
        return self

    def line(self, *points, w=2, close=False):
        pts = list(points) + ([points[0]] if close else [])
        if len(pts) >= 4 and math.dist(pts[0], pts[-1]) < 0.01 and abs(_area(pts[:-1])) > 12:
            self.tint(*pts[:-1])  # a closed outline gets its fill
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            d = math.hypot(x2 - x1, y2 - y1) or 1
            nx, ny = -(y2 - y1) / d * w / 2, (x2 - x1) / d * w / 2
            self._add([(x1 + nx, y1 + ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)])
        for x, y in pts:
            self.disk(x, y, w / 2, 12)
        return self

    def arc(self, x, y, r, start, end, w=2, n=14):
        return self.line(*[(x + r * math.cos(math.radians(start + (end - start) * i / n)), y + r * math.sin(math.radians(start + (end - start) * i / n))) for i in range(n + 1)], w=w)

    def box(self, x1, y1, x2, y2, r=2, w=2):
        """An outlined box with rounded corners."""
        pts = []
        for cx, cy, a in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0), (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
            pts += [(cx + r * math.cos(math.radians(a + t * 15)), cy + r * math.sin(math.radians(a + t * 15))) for t in range(7)]
        return self.line(*pts, w=w, close=True)

    def solid(self, x1, y1, x2, y2, r=1.5):
        pts = []
        for cx, cy, a in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0), (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
            pts += [(cx + r * math.cos(math.radians(a + t * 15)), cy + r * math.sin(math.radians(a + t * 15))) for t in range(7)]
        return self._add(pts)

    def glyph(self, which=None):
        pen = TTGlyphPen(None)
        for contour in (self.contours if which is None else which):
            pts = [(round(LEFT + x * SCALE), round(TOP - y * SCALE)) for x, y in contour]
            pen.moveTo(pts[0])
            for p in pts[1:]:
                pen.lineTo(p)
            pen.closePath()
        return pen.glyph()


def I():
    return Icon()


def spark(i, x, y, r):
    t = r * 0.22
    return i.shape((x, y - r), (x + t, y - t), (x + r, y), (x + t, y + t), (x, y + r), (x - t, y + t), (x - r, y), (x - t, y - t))


def face(i):
    return i.ring(12, 12, 9.5)


DRAWINGS: dict[str, tuple[str, Icon]] = {}


def icon(chars: str, drawing: Icon) -> None:
    for ch in chars:
        if ch != "️":
            DRAWINGS[ch] = (f"u{ord(ch):X}", drawing)


icon("🧩", I().line((4, 8), (9, 8), w=2).arc(12, 7, 3, 180, 360).line((15, 8), (20, 8), (20, 12)).arc(20, 15, 3, -90, 90).line((20, 18), (20, 21), (4, 21), (4, 8)))
icon("📝🗒✎✍", I().box(4, 3, 18, 21).line((8, 8), (12, 8)).line((8, 12), (11, 12)).line((21, 6), (13, 15), w=2.4).shape((11.5, 17.5), (12.2, 14.2), (14.8, 16.5)))
icon("✨🪄", spark(spark(spark(I(), 10, 13, 8), 19, 6, 4), 19, 19, 2.8))
icon("🎬", I().box(3, 9, 21, 21).line((3, 9), (20, 4.5)).line((8, 8), (6, 4.5 + 1.5), w=2).line((13.5, 7), (11.5, 3.5 + 1)).line((3, 14), (21, 14)))
icon("📥⬇", I().line((12, 3), (12, 15)).line((7, 10.5), (12, 15.5), (17, 10.5)).line((3, 15), (3, 21), (21, 21), (21, 15)))
icon("⬆", I().line((12, 21), (12, 9)).line((7, 13.5), (12, 8.5), (17, 13.5)).line((3, 3), (21, 3)))
icon("🗣", I().ring(9, 8, 4.5).arc(9, 22, 8, 200, 340).arc(16, 8, 5, -50, 50).arc(16, 8, 8.5, -45, 45))
icon("🧠", I().tint(*[(12 + 8.5 * math.cos(math.radians(a)), 12.5 + 8.5 * math.sin(math.radians(a))) for a in range(0, 360, 15)]).arc(8.5, 8, 4.5, 90, 300).arc(7.5, 15, 4.5, 90, 270).arc(15.5, 8, 4.5, -120, 90).arc(16.5, 15, 4.5, -90, 90).line((12, 4), (12, 21)).line((7.5, 19.5), (12, 21), (16.5, 19.5)).line((12, 12), (9, 12)).line((12, 15), (15, 15)))
icon("✳", I().line((12, 3), (12, 21)).line((4.2, 7.5), (19.8, 16.5)).line((19.8, 7.5), (4.2, 16.5)))
icon("✅☑", I().box(3, 3, 21, 21).line((7.5, 12.5), (10.5, 15.5), (16.5, 8.5), w=2.4))
icon("☐⬜", I().box(4, 4, 20, 20))
icon("🧪", I().tint((7.2, 15), (4.5, 19), (6, 21), (18, 21), (19.5, 19), (16.8, 15)).line((9, 3), (15, 3)).line((10, 3), (10, 10), (4.5, 19), (6, 21), (18, 21), (19.5, 19), (14, 10), (14, 3)).line((7.5, 15), (16.5, 15)))
icon("🎙🎤", I().solid(8.5, 2.5, 15.5, 14, 3.4).arc(12, 10, 7, 20, 160).line((12, 17), (12, 21)).line((8, 21.5), (16, 21.5)))
icon("🐞", I().ring(12, 14, 6).line((12, 8), (12, 20)).arc(12, 8, 3.5, 180, 360).line((6, 11), (2.5, 8.5)).line((18, 11), (21.5, 8.5)).line((5.5, 15), (2, 15)).line((18.5, 15), (22, 15)).line((7, 19), (4, 22)).line((17, 19), (20, 22)))
icon("⚡", I().shape((13.5, 1.5), (4, 13.5), (11, 13.5), (9.5, 22.5), (20, 9.5), (12.5, 9.5)))
icon("📁🗂", I().tint((3, 5), (9, 5), (11.5, 8), (21, 8), (21, 20), (3, 20)).line((3, 6), (3, 20), (21, 20), (21, 8), (11.5, 8), (9, 5), (3, 5), (3, 6)))
icon("📄", I().tint((5, 3), (13, 3), (19, 9), (19, 21), (5, 21)).line((5, 3), (5, 21), (19, 21), (19, 9), (13, 3), (5, 3)).line((13, 3), (13, 9), (19, 9)).line((8.5, 13), (15.5, 13)).line((8.5, 17), (15.5, 17)))
icon("💭", I().ring(12, 9.5, 7.5).ring(7, 19, 1.8, w=1.8).disk(3.2, 22, 1.2))
icon("🖼", I().box(3, 4, 21, 20).disk(8.5, 9.5, 2).line((3.5, 17), (9, 12.5), (13, 16), (16, 13.5), (20.5, 17.5)))
icon("💬", I().tint((5, 4), (19, 4), (22, 7), (22, 13), (19, 16), (11, 16), (6, 21), (6, 16), (5, 16), (2, 13), (2, 7)).line((5, 4), (19, 4)).arc(19, 7, 3, -90, 0).line((22, 7), (22, 13)).arc(19, 13, 3, 0, 90).line((19, 16), (11, 16), (6, 21), (6, 16)).arc(5, 13, 3, 90, 180).line((2, 13), (2, 7)).arc(5, 7, 3, 180, 270))
icon("🤖", I().box(4, 8, 20, 21).line((12, 8), (12, 3.5)).disk(12, 3, 1.5).disk(8.8, 13.5, 1.6).disk(15.2, 13.5, 1.6).line((9, 17.5), (15, 17.5)).line((1.5, 13), (1.5, 17)).line((22.5, 13), (22.5, 17)))
icon("🎓", I().shape((12, 3.5), (23, 9), (12, 14.5), (1, 9)).line((6, 12), (6, 17.5)).arc(12, 15, 6, 25, 155).line((18, 12), (18, 17.5)).line((21.5, 10), (21.5, 16)))
icon("⚪🟢●", I().disk(12, 12, 7))
icon("🗑", I().tint((5.5, 6), (7, 21), (17, 21), (18.5, 6)).line((3.5, 6), (20.5, 6)).line((8.5, 6), (9.5, 3), (14.5, 3), (15.5, 6)).line((5.5, 6), (7, 21), (17, 21), (18.5, 6)).line((10, 10), (10.5, 17)).line((14, 10), (13.5, 17)))
icon("💻", I().box(4, 4, 20, 16).line((1.5, 20), (22.5, 20), w=2.6))
icon("📎", I().line((19, 11), (11, 19.5)).arc(8, 16.5, 4.2, 45, 225).line((5, 13.5), (14.5, 4)).arc(17, 6.5, 3.5, 225, 405).line((19.5, 9), (10.5, 18)).line((14, 8), (7, 15)))
icon("📋", I().box(4.5, 4.5, 19.5, 21.5).solid(8.5, 2, 15.5, 7, 1.2).line((8.5, 12), (15.5, 12)).line((8.5, 16.5), (15.5, 16.5)))
icon("⚙", I().ring(12, 12, 6, w=2.6).hole(12, 12, 0.01).line((12, 1.5), (12, 5), w=3).line((12, 19), (12, 22.5), w=3).line((1.5, 12), (5, 12), w=3).line((19, 12), (22.5, 12), w=3).line((4.5, 4.5), (7, 7), w=3).line((17, 17), (19.5, 19.5), w=3).line((19.5, 4.5), (17, 7), w=3).line((7, 17), (4.5, 19.5), w=3))
icon("🛠", I().line((4, 20), (14, 10), w=3).arc(17, 7, 4.5, -60, 150).line((20, 21), (11, 12), w=2.4).line((4.5, 4.5), (11, 11), w=2.4).line((2.5, 7), (7, 2.5), w=2.4))
icon("🎯", I().ring(12, 12, 9.5).ring(12, 12, 5).disk(12, 12, 1.8))
icon("🖱", I().box(6, 2.5, 18, 21.5, r=6).line((12, 6.5), (12, 10.5)))
icon("🎮", I().box(2, 7, 22, 19, r=6).line((6, 13), (10, 13)).line((8, 11), (8, 15)).disk(15, 14.5, 1.3).disk(18, 11.5, 1.3))
icon("📌", I().tint((10, 3), (10, 9), (6, 14), (18, 14), (14, 9), (14, 3)).line((9, 3), (15, 3)).line((10, 3), (10, 9), (6, 14), (18, 14), (14, 9), (14, 3)).line((12, 14), (12, 22)))
icon("📓📚", I().tint((5, 3), (20, 3), (20, 21), (5, 21)).line((5, 21), (5, 3), (20, 3), (20, 21), (5, 21)).line((9, 3), (9, 21)).line((12.5, 8), (17, 8)).line((12.5, 12), (17, 12)))
icon("🔊", I().tint((3, 9), (7.5, 9), (13, 4), (13, 20), (7.5, 15), (3, 15)).shape((3, 9), (7.5, 9), (13, 4), (13, 20), (7.5, 15), (3, 15)).arc(13, 12, 4.5, -50, 50).arc(13, 12, 8.5, -50, 50))
icon("🔇", I().tint((3, 9), (7.5, 9), (13, 4), (13, 20), (7.5, 15), (3, 15)).shape((3, 9), (7.5, 9), (13, 4), (13, 20), (7.5, 15), (3, 15)).line((16, 9), (22, 15)).line((22, 9), (16, 15)))
icon("🔔", I().tint(*[(12 + 6.5 * math.cos(math.radians(a)), 10 + 6.5 * math.sin(math.radians(a))) for a in range(180, 361, 15)], (18.5, 15), (21, 18), (3, 18), (5.5, 15)).arc(12, 10, 6.5, 180, 360).line((5.5, 10), (5.5, 15), (3, 18), (21, 18), (18.5, 15), (18.5, 10)).arc(12, 19, 2.8, 20, 160))
icon("🌐", I().ring(12, 12, 9.5).line((2.5, 12), (21.5, 12)).line(*[(12 + 4.2 * math.cos(math.radians(a)), 12 + 9.5 * math.sin(math.radians(a))) for a in range(-90, 271, 20)], w=1.8))
icon("⚠", I().line((12, 3), (22, 20.5), (2, 20.5), w=2.2, close=True).line((12, 9), (12, 14.5)).disk(12, 17.5, 1.2))
icon("💎", I().line((6.5, 4), (17.5, 4), (22, 9.5), (12, 21), (2, 9.5), w=2, close=True).line((2, 9.5), (22, 9.5)).line((8.5, 9.5), (12, 21), (15.5, 9.5)))
icon("⏹■", I().solid(6, 6, 18, 18, 2))
icon("📱", I().box(6, 2, 18, 22).line((10.5, 18.5), (13.5, 18.5)))
icon("🧊🧱", I().line((12, 2.5), (21, 7.5), (21, 16.5), (12, 21.5), (3, 16.5), (3, 7.5), close=True).line((3, 7.5), (12, 12.5), (21, 7.5)).line((12, 12.5), (12, 21.5)))
icon("🔌", I().line((9, 2), (9, 7)).line((15, 2), (15, 7)).line((5.5, 7), (18.5, 7)).line((6.5, 7), (6.5, 11)).arc(12, 11, 5.5, 0, 180).line((17.5, 7), (17.5, 11)).line((12, 16.5), (12, 22)))
icon("⏱⏰", I().ring(12, 13.5, 8).line((12, 13.5), (12, 8.5)).line((12, 13.5), (15.5, 15.5)).line((9, 2), (15, 2)))
icon("🗓📅📆", I().box(3, 5, 21, 21).line((3, 10), (21, 10)).line((8, 2.5), (8, 7)).line((16, 2.5), (16, 7)).disk(8, 14.5, 1.2).disk(12, 14.5, 1.2).disk(16, 14.5, 1.2).disk(8, 18, 1.2).disk(12, 18, 1.2))
icon("🤗", face(I()).disk(8.5, 10, 1.3).disk(15.5, 10, 1.3).arc(12, 13, 4.5, 20, 160))
icon("🙂😀🫥", face(I()).disk(8.5, 10, 1.3).disk(15.5, 10, 1.3).arc(12, 12.5, 5, 25, 155))
icon("📊", I().line((3, 3), (3, 21), (21, 21)).solid(7, 12, 10, 18, 0.8).solid(12, 7, 15, 18, 0.8).solid(17, 10, 20, 18, 0.8))
icon("🔑", I().ring(7.5, 16.5, 4.5).line((11, 13), (21, 3)).line((17, 7), (20.5, 10.5)).line((14, 10), (16.5, 12.5)))
icon("✋", I().line((12, 12), (12, 3.5)).line((8, 12), (8, 5)).line((16, 12), (16, 5)).line((20, 13), (20, 8)).line((8, 12), (8, 15), (4, 11.5), (3, 13), (9, 21.5), (17, 21.5), (20, 17), (20, 13)))
icon("🕸", I().line((12, 2), (12, 22)).line((2, 12), (22, 12)).line((5, 5), (19, 19)).line((19, 5), (5, 19)).ring(12, 12, 4.5, w=1.6).ring(12, 12, 8.5, w=1.6))
icon("🔗", I().arc(8, 16, 4, 45, 225).line((5.2, 13.2), (10.5, 8)).arc(13, 10.5, 3.5, 225, 405).arc(16, 8, 4, 225, 405).line((18.8, 10.8), (13.5, 16)).arc(11, 13.5, 3.5, 45, 225))
icon("📸📷", I().box(2, 7, 22, 20).ring(12, 13.5, 3.8).line((8, 7), (9.5, 3.5), (14.5, 3.5), (16, 7)))
icon("🪶", I().line((4, 21), (16, 8)).line((8, 16), (8, 9)).arc(14, 9, 6, 180, 330).line((19.5, 7), (15, 15), (9, 15)))
icon("🔁🔄↻", I().arc(12, 12, 9, -60, 210).line((21, 3), (20, 8), (15, 7.5)).line((3, 21), (4, 16), (9, 16.5)))
icon("❓", I().arc(12, 8, 5, 180, 400).line((15.5, 11.5), (12, 14), (12, 16)).disk(12, 20, 1.3))
icon("⌘", I().line((8, 8), (16, 8), (16, 16), (8, 16), close=True).ring(5.5, 5.5, 2.6).ring(18.5, 5.5, 2.6).ring(5.5, 18.5, 2.6).ring(18.5, 18.5, 2.6))
icon("🎨", I().arc(12, 12, 9.5, 60, 330).arc(16.5, 16, 3, -30, 150).disk(7.5, 9.5, 1.4).disk(12.5, 6.5, 1.4).disk(16.5, 10, 1.4).disk(7, 15, 1.4).line((20.2, 7.2), (21, 12), (17, 13.5)))
icon("⌨", I().box(2, 6, 22, 18).line((6, 10), (6.1, 10)).line((10, 10), (10.1, 10)).line((14, 10), (14.1, 10)).line((18, 10), (18.1, 10)).line((7, 14), (17, 14)))
icon("🍓", I().line((12, 21.5), (4.5, 12), (6, 7), (18, 7), (19.5, 12), close=True).line((12, 7), (12, 2.5)).line((8, 4), (16, 4)).disk(9, 11, 0.9).disk(15, 11, 0.9).disk(12, 15, 0.9))
icon("🍅", I().ring(12, 13.5, 8).line((12, 5.5), (12, 2.5)).line((8, 6), (12, 8), (16, 6)))
icon("🧮🔢", I().box(4, 2.5, 20, 21.5).solid(7.5, 5.5, 16.5, 9.5, 0.8).disk(8.5, 13, 1.2).disk(12, 13, 1.2).disk(15.5, 13, 1.2).disk(8.5, 17.5, 1.2).disk(12, 17.5, 1.2).disk(15.5, 17.5, 1.2))
icon("🎧🎵", I().arc(12, 13, 9, 180, 360).solid(2, 13, 6.5, 21, 1.8).solid(17.5, 13, 22, 21, 1.8))
icon("🪟", I().box(3, 3, 21, 21).line((12, 3), (12, 21)).line((3, 12), (21, 12)))
icon("🏷", I().line((3, 3), (12, 3), (21.5, 12.5), (12.5, 21.5), (3, 12), close=True).disk(7.5, 7.5, 1.5))
icon("🥇", I().ring(12, 15, 6.5).disk(12, 15, 2.5).line((8, 9), (4, 2), (9, 2), (12, 8)).line((16, 9), (20, 2), (15, 2), (12, 8)))
icon("🎲", I().box(3, 3, 21, 21).disk(8, 8, 1.5).disk(16, 8, 1.5).disk(12, 12, 1.5).disk(8, 16, 1.5).disk(16, 16, 1.5))
icon("👁", I().arc(12, 19, 11.5, 215, 325).arc(12, 5, 11.5, 35, 145).disk(12, 12, 3.2))
icon("▶", I().shape((6, 3.5), (20, 12), (6, 20.5)))
icon("✓", I().line((4, 13), (9.5, 18.5), (20, 6), w=2.6))
icon("✕", I().line((5, 5), (19, 19), w=2.6).line((19, 5), (5, 19), w=2.6))


def strip_variation_selectors() -> list[Path]:
    """A hidden character after some emoji asks for the colour version, whatever font is set. They come out of the app's own files."""
    changed = []
    for folder, globs in ((ROOT / "frontend" / "src", ("*.jsx", "*.js")), (ROOT / "backend" / "studio", ("*.html",)), (ROOT / "backend" / "sample_tools", ("*.html", "*.js")), (ROOT / "control_mesh" / "frontend", ("*.html", "*.js")), (ROOT / "backend" / "app", ("*.py", "*.js", "*.html"))):
        for glob in globs:
            for path in folder.rglob(glob):
                text = path.read_text("utf-8")
                if "️" in text:
                    path.write_text(text.replace("️", ""), "utf-8", newline="")
                    changed.append(path)
    return changed


def build_font() -> bytes:
    codes = {ord(ch): name for ch, (name, _) in DRAWINGS.items()}
    names = list(dict.fromkeys(name for name, _ in DRAWINGS.values()))
    empty = TTGlyphPen(None).glyph()
    fb = FontBuilder(1000, isTTF=True)
    drawings = {name: drawing for name, drawing in DRAWINGS.values()}
    toned = [name for name in names if drawings[name].fills]
    layers = [f"{name}.{part}" for name in toned for part in ("fill", "line")]
    fb.setupGlyphOrder([".notdef", "vs", *names, *layers])
    fb.setupCharacterMap({0xFE0F: "vs", **codes})
    glyphs = {".notdef": empty, "vs": empty}
    for name in names:
        glyphs[name] = drawings[name].glyph()  # one colour, for anything that can't show the two tones
    for name in toned:
        glyphs[f"{name}.fill"] = drawings[name].glyph(drawings[name].fills)
        glyphs[f"{name}.line"] = drawings[name].glyph()
    fb.setupGlyf(glyphs)
    # Each glyph's left side bearing has to be where its drawing starts, or the fill and the lines get shifted apart.
    glyf = fb.font["glyf"]

    def lsb(name):
        g = glyf[name]
        g.recalcBounds(glyf)
        return getattr(g, "xMin", 0) if getattr(g, "numberOfContours", 0) else 0
    fb.setupHorizontalMetrics({".notdef": (1000, 0), "vs": (0, 0), **{name: (1000, lsb(name)) for name in [*names, *layers]}})
    # 0xFFFF is "the colour of the text", so the two tones follow the theme and whatever colour the text is.
    solid = lambda alpha: {"Format": 2, "PaletteIndex": 0xFFFF, "Alpha": alpha}
    fb.setupCPAL([[(1.0, 1.0, 1.0, 1.0)]])
    fb.setupCOLR({name: {"Format": 1, "Layers": [{"Format": 10, "Paint": solid(TINT), "Glyph": f"{name}.fill"},
                                                  {"Format": 10, "Paint": solid(1.0), "Glyph": f"{name}.line"}]} for name in toned}, version=1)
    fb.setupHorizontalHeader(ascent=850, descent=-200)
    fb.setupNameTable({"familyName": FAMILY, "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=850, sTypoDescender=-200, usWinAscent=850, usWinDescent=200)
    fb.setupPost()
    fb.font["glyf"].__dict__.setdefault("padding", 1)
    fb.font.flavor = "woff2"
    out = BytesIO()
    fb.save(out)
    return out.getvalue()


def css(data: bytes) -> str:
    ranges = ",".join(f"U+{ord(ch):X}" for ch in sorted(DRAWINGS)) + ",U+FE0F"
    return f"@font-face{{font-family:{FAMILY};src:url(data:font/woff2;base64,{base64.b64encode(data).decode()}) format('woff2');unicode-range:{ranges};font-display:block}}"


def main() -> None:
    data = build_font()
    (ROOT / "frontend" / "public" / "icons.woff2").write_bytes(data)
    rule = css(data)
    (ROOT / "frontend" / "src" / "icons.css").write_text(rule + f'\nhtml{{font-family:{FAMILY},ui-sans-serif,system-ui,sans-serif}}\ncode,pre,kbd,.font-mono{{font-family:{FAMILY},ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}}\n', "utf-8", newline="")
    (ROOT / "backend" / "app" / "icons_font.css").write_text(rule + f"\n*{{font-family:{FAMILY},system-ui,-apple-system,\"Segoe UI\",sans-serif}}\n", "utf-8", newline="")
    for page in (ROOT / "backend" / "studio" / "studio.html", ROOT / "control_mesh" / "frontend" / "mobile.html", ROOT / "control_mesh" / "frontend" / "index.html"):
        text = page.read_text("utf-8")
        block = f"<style id=\"sc-icons\">{rule}\n*{{font-family:{FAMILY},system-ui,-apple-system,\"Segoe UI\",sans-serif}}</style>"
        if 'id="sc-icons"' in text:
            text = re.sub(r'<style id="sc-icons">.*?</style>', lambda _: block, text, flags=re.S)
        else:
            text = text.replace("</head>", block + "\n</head>", 1)
        page.write_text(text, "utf-8", newline="")
    print(f"{len(DRAWINGS)} characters, {len(set(n for n, _ in DRAWINGS.values()))} drawings, font {len(data) / 1024:.1f} KB; removed hidden characters from {len(strip_variation_selectors())} files")


if __name__ == "__main__":
    main()
