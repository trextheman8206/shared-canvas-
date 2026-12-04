"""The hologram picks the right ledge, plans walk/climb/jump routes between windows, animates
every gait without errors and renders a visible figure. No real desktop is touched."""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import hologram  # noqa: E402
from app.hologram import Actor, Platform, plan_route, platform_for, render  # noqa: E402

FLOOR = Platform(0, 1920, 1040, "taskbar")
# z-order, front first: a browser over the left half, Netflix on the right
WINDOWS = [(100, 300, 900, 900, "Browser"), (1000, 200, 1800, 950, "Netflix"), (50, 150, 1850, 1000, "Big window behind")]


def test_ledges():
    assert platform_for((500, 500), WINDOWS, FLOOR).name == "Browser"
    assert platform_for((1400, 600), WINDOWS, FLOOR).name == "Netflix"
    assert platform_for((950, 600), WINDOWS, FLOOR).name == "Big window behind"  # gap between the front two
    assert platform_for((300, 1060), WINDOWS, FLOOR) is FLOOR  # taskbar click
    assert platform_for((5, 5), WINDOWS, FLOOR) is FLOOR       # nothing there
    maximized = [(0, 0, 1920, 1040, "Full screen app")]
    assert platform_for((500, 500), maximized, FLOOR).y == hologram.TOP_MARGIN  # stays below the status pill


def test_routes():
    netflix = platform_for((1400, 600), WINDOWS, FLOOR)
    route = plan_route((400, 1040), FLOOR, netflix, 1400)
    assert [w.mode for w in route] == ["walk", "climb", "walk"]
    assert route[0].x == 1000 and route[1] == hologram.Waypoint(1000, 200, "climb") and route[2].x == 1400

    browser = platform_for((500, 500), WINDOWS, FLOOR)
    hop = plan_route((1500, 200), netflix, browser, 600)  # Netflix ledge → across the gap → down the browser's side
    assert [w.mode for w in hop] == ["walk", "jump", "climb", "walk"], hop
    assert hop[0].x == 1000 and hop[1].x == 900 and hop[2].y == 300

    same = plan_route((1100, 200), netflix, netflix, 1700)
    assert len(same) == 1 and same[0].mode == "walk" and same[0].x == 1700
    edge = plan_route((1100, 200), netflix, netflix, 5000)
    assert edge[0].x == netflix.x2 - 14  # never walks off the end of a ledge


def test_actor_and_render():
    a = Actor()
    netflix = platform_for((1400, 600), WINDOWS, FLOOR)
    a.go(FLOOR, (400, 1060))  # first move spawns it (beam in)
    assert a.mode == "beam_in" and a.ledge is FLOOR
    t, seen = 0.0, set()
    for _ in range(30):
        t += 1 / 30
        a.update(1 / 30, t)
    a.go(netflix, (1400, 600))
    a.tap((1400, 600), t)
    for _ in range(400):
        t += 1 / 30
        a.update(1 / 30, t)
        seen.add(a.mode)
        if a.mode in ("walk", "climb", "idle") and len(seen) < 6:
            img = render(a.pose(t), t)
            assert img.size == (hologram.BOX_W, hologram.BOX_H) and img.getbbox() is not None
    assert {"walk", "climb", "idle"} <= seen, seen
    assert (round(a.x), round(a.y)) == (1400, 200) and a.beam == 1.0
    a.leave()
    for _ in range(30):
        t += 1 / 30
        a.update(1 / 30, t)
    assert not a.visible
    pose = {"mode": "jump", "phase": 0.2, "facing": -1, "lift": 30, "beam": 0.5, "point": (40, -20), "tapping": True}
    assert render(pose, 1.0).getbbox() is not None  # mid-jump, half materialised, tapping
    print("hologram: all checks pass")


def test_drag_drop_home_and_3d():
    from app.hologram import ledge_below
    # dropping lands on the nearest window top below the drop point, else the taskbar
    assert ledge_below(500, 250, WINDOWS, FLOOR).name == "Browser"         # browser top is y=300, below 250
    assert ledge_below(500, 320, WINDOWS, FLOOR) is FLOOR                  # already below every top under x=500
    assert ledge_below(1900, 100, WINDOWS, FLOOR) is FLOOR                 # nothing under x=1900

    a = Actor()
    a.spawn(400, FLOOR)
    a.beam = 1.0
    a.hold(1300, 120)                    # carried by the mouse
    t = 0.0
    for _ in range(5):
        t += 1 / 30
        a.update(1 / 30, t)
    assert a.mode == "held" and (a.x, a.y) == (1300, 120)
    landing = ledge_below(1300, 120, WINDOWS, FLOOR)
    top = max(150, hologram.TOP_MARGIN)  # window top, kept clear of the status pill
    assert landing.name == "Big window behind" and landing.y == top  # the first window top below the drop point
    a.drop(landing)
    seen = set()
    for _ in range(60):
        t += 1 / 30
        a.update(1 / 30, t)
        seen.add(a.mode)
    assert "fall" in seen and a.y == top and a.home[1] is landing
    a.go(FLOOR, (300, 1060))            # a task takes it elsewhere…
    for _ in range(400):
        t += 1 / 30
        a.update(1 / 30, t)
    a.go_home(FLOOR)                     # …and afterwards it goes back where you put it
    for _ in range(400):
        t += 1 / 30
        a.update(1 / 30, t)
    assert (round(a.x), round(a.y)) == (1300, top), (a.x, a.y)

    # the 3D figure: every gait renders, turns (yaw) and is visible; the held pose has no ground ring
    from app import holo3d
    for mode in ("idle", "walk", "climb", "jump", "fall", "held", "beam_in"):
        pose = {"mode": mode, "phase": 0.3, "facing": -1, "lift": 0, "beam": 1.0 if mode != "beam_in" else 0.4,
                "point": (50, 20) if mode == "idle" else None, "tapping": mode == "idle"}
        img = holo3d.render(pose, 1.0)
        assert img.size == (hologram.BOX_W, hologram.BOX_H) and img.getbbox() is not None, mode
    assert holo3d.yaw_for("climb", 1, 1.0, 0) == math.pi and holo3d.yaw_for("walk", -1, 1.0, 0) < 0
    mesh, hand, _, side = holo3d.build({"mode": "idle", "phase": 0, "facing": 1, "lift": 0, "beam": 1,
                                        "point": (60, 0), "tapping": False}, 0.0)
    assert len(mesh.faces) > 200 and "visor" in mesh.kinds and hand is not None and side is not None
    print("drag, drop, home + 3D render: all checks pass")


if __name__ == "__main__":
    test_ledges()
    test_routes()
    test_actor_and_render()
    test_drag_drop_home_and_3d()
