"""Taking over the mouse pauses the agent, records the lesson and carries on; the hologram's Stop
button ends everything. Runs without touching the real desktop (overlay and recorder are faked)."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import takeover  # noqa: E402
from app.overlay import NullOverlay, Overlay, _render_bubble, _render_stop, _wrap, _font  # noqa: E402
from app.takeover import TakeoverWatch, is_ours  # noqa: E402


class FakeComputer:
    injecting = False

    def ai_is_injecting(self):
        return self.injecting


def test_watch():
    assert is_ours("Shared Canvas - Google Chrome", "C:\\Program Files\\Google\\Chrome\\chrome.exe")
    assert is_ours("Shared Canvas overlay", "python.exe")
    assert is_ours("Claude", "C:\\Users\\x\\AppData\\Local\\AnthropicClaude\\claude.exe")
    assert not is_ours("Netflix", "C:\\Program Files\\WindowsApps\\Netflix\\Netflix.exe")

    fired, comp = [], FakeComputer()
    watch = TakeoverWatch(comp, fired.append)
    takeover.ours_at = lambda x, y: x < 100  # pretend the left strip of the screen is Shared Canvas
    watch.armed = True  # arm() would install real input hooks; the callbacks are what matter here
    comp.injecting = True
    watch._on_click(500, 500, None, True)            # the AI's own click
    watch._on_click(50, 500, None, True)             # a click inside Shared Canvas (approving a step)
    comp.injecting = False
    watch._on_click(500, 500, None, False)           # a mouse-up isn't a takeover
    assert fired == []
    watch._on_click(600, 400, type("B", (), {"name": "left"})(), True)
    watch._on_click(700, 400, None, True)            # only the first one counts
    assert fired == [("click", 600, 400, "left")] and not watch.armed
    print("takeover watch: all checks pass")


class FakeRecorder:
    def __init__(self):
        self.active, self.auto, self.idle, self.fed, self.started = False, False, 0.0, [], None
        self.training, self.mem = False, None

    def start(self, owner, title, context="", auto=False, banner=None, training=False):
        self.active, self.auto, self.training, self.started = True, auto, training, (owner, title, context, banner)
        self.mem = {"raw_steps": []}
        return {"title": title}

    def feed(self, event):
        self.fed.append(event)

    def idle_for(self):
        return self.idle

    def status(self):
        return {"active": self.active}

    def stop(self):
        self.active = self.auto = self.training = False
        return {"id": "m1", "owner": "nova", "kind": "lesson", "title": "Shown", "raw_steps":
                ['click button "Search" in "Netflix"', 'type "Cyberpunk"', 'press enter']}


def test_takeover_flow():
    from app import main
    saved = (main.recorder, main.computer.overlay, main.summarize_memory, main.agent.submit, main.MAIN_LOOP)
    main.computer.overlay = NullOverlay()             # no windows on the real desktop
    main.summarize_memory = lambda mem, resume=None: asyncio.sleep(0)
    submitted = []
    main.agent.submit = submitted.append

    async def scenario():
        main.MAIN_LOOP = asyncio.get_running_loop()
        fake = main.recorder = FakeRecorder()
        main.agent._task = asyncio.create_task(asyncio.sleep(30))
        main.agent.current_request = "open Netflix, search for Cyberpunk and play episode 1"
        await main.human_takeover(("click", 640, 120, "left"))
        await asyncio.sleep(0)
        assert main.agent._task.cancelled(), "the agent pauses"
        assert fake.active and fake.auto and fake.started[0] == main.active_owner()  # the active agent's memory
        assert fake.fed == [("click", 640, 120, "left")], "the takeover click is the first lesson step"
        fake.idle = main.IDLE_RESUME_SECONDS + 0.5        # the human lets go of the mouse
        await asyncio.wait_for(main._recording_ticker(), 5)
        assert not fake.active and len(submitted) == 1
        assert 'click button "Search"' in submitted[0] and "play episode 1" in submitted[0], submitted[0]
        assert main.agent.pinned_memories == ["m1"]

        # the Stop button on the hologram: stops recording and the agent, and nothing resumes
        submitted.clear()
        fake2 = main.recorder = FakeRecorder()
        main.agent._task = asyncio.create_task(asyncio.sleep(30))
        await main.human_takeover(("key", "a"))
        assert fake2.active and fake2.fed == []          # a key press takes over but isn't replayed
        await main.stop_from_hologram()
        assert not fake2.active and submitted == [] and main.resume_after_recording is None

        # nothing happens when the agent isn't working
        fake3 = main.recorder = FakeRecorder()
        await main.human_takeover(("click", 1, 1, "left"))
        assert not fake3.active

    try:
        asyncio.run(scenario())
    finally:
        (main.recorder, main.computer.overlay, main.summarize_memory, main.agent.submit, main.MAIN_LOOP) = saved
    print("takeover flow: all checks pass")


def test_bubble_and_stop_art():
    long = "Clicking the search box in Netflix so I can type Cyberpunk and then press Enter to find the show " * 3
    lines = _wrap(long, _font(13), 272)
    assert len(lines) == 4 and lines[-1].endswith("…")
    img = _render_bubble(long)
    assert img.width <= 320 and img.getbbox() is not None
    assert _render_bubble("Hi!").width < img.width
    assert _render_stop(True).getpixel((5, 15))[3] > 0
    ov = Overlay()  # no windows are created until it's used
    ov.say_text, ov.say_until, ov.fade_target, ov.status = "", 0.0, 1.0, "Typing “Cyberpunk”"
    assert ov.bubble_text(10.0) == "Typing “Cyberpunk”"
    ov.say_text, ov.say_until = "I'm watching — show me.", float("inf")
    assert ov.bubble_text(10.0) == "I'm watching — show me."
    ov.say_until, ov.fade_target = 5.0, 0.0
    assert ov.bubble_text(10.0) == ""                    # expired and idle: no bubble
    print("bubble + stop button art: all checks pass")


def test_travel_path_and_hologram_chat():
    from app.computer import travel_path
    pts, secs = travel_path(100, 100, 1100, 600, bend=0.12)
    assert pts[-1] == (1100, 600) and 0.45 <= secs <= 1.2 and len(pts) >= 12
    xs = [p[0] for p in pts]
    assert xs == sorted(xs)                                    # always heading for the target
    straight_mid_y = 100 + (600 - 100) * (pts[len(pts) // 2][0] - 100) / 1000
    assert abs(pts[len(pts) // 2][1] - straight_mid_y) > 20      # a visible arc, not a straight line
    assert travel_path(5, 5, 6, 6) == ([(6, 6)], 0.0)          # tiny moves are instant
    assert travel_path(0, 0, 3000, 0)[1] == 1.2                # long trips are capped

    from app import main
    saved = (main.computer.overlay, main.agent.submit)
    main.computer.overlay = NullOverlay()
    submitted = []
    main.agent.submit = submitted.append
    try:
        asyncio.run(main.chat_from_hologram("open the planner"))
        assert submitted == ["open the planner"]
        opened = []
        main.chatbox.open = lambda x, y, hint, send, on_quiet=None: opened.append((x, y, hint, send))
        main.micvoice.available = lambda: False  # no real microphone in a test
        main.open_hologram_chat(400, 900)
        assert opened and opened[0][:2] == (400, 900) and opened[0][2].startswith("Ask ")
    finally:
        main.computer.overlay, main.agent.submit = saved
        main.chatbox.open = type(main.chatbox).open.__get__(main.chatbox)
    print("travel path + hologram chat: all checks pass")


if __name__ == "__main__":
    test_watch()
    test_takeover_flow()
    test_bubble_and_stop_art()
    test_travel_path_and_hologram_chat()
