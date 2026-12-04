"""Small models often announce a step ("Searching for Cyberpunk...") and stop without the tool call.
The agent pushes them to actually do it, but leaves real final answers alone."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent import gave_up, narrates_action, next_step_hints  # noqa: E402
from app.computer import scroll_clicks  # noqa: E402

REQUEST = ("Hey Nova, can you please open up Netflix for me? Click on my profile, which is Jamie, and then go find "
           "the search button and then look up Cyberpunk. Find it, and then put on an episode of Cyberpunk.")
TITLE_PAGE = ['[1] button "Back"', '[2] button "Search"', '[3] text "Cyberpunk: Edgerunners"', '[4] button "Play"',
              '[5] button "My List"', '[6] button "Episode 1 Let You Down"', '[7] button "Episode 2 Like A Boy"',
              '[8] button "Rate"', '[9] link "More Like This"', '[10] button']

STALLED = [
    "Searching for Cyberpunk...",
    "Now I'll search for Cyberpunk.",
    "Let me type Cyberpunk into the search box.",
    "Okay, next I'm going to press play.",
    "Clicking the search icon",
    "I will now open the first result…",
    "Typing 'Cyberpunk: Edgerunners'",
]
FINAL = [
    "Done — Cyberpunk: Edgerunners is now playing.",
    "I opened Netflix, searched for Cyberpunk and pressed play. All set!",
    "Netflix isn't installed, so I couldn't open it.",
    "Which profile should I pick? I see Jamie and Kids.",
    "",
    "Finished searching — the show is playing.",
]


def test_narration():
    for reply in STALLED:
        assert narrates_action(reply), f"should push: {reply!r}"
    for reply in FINAL:
        assert not narrates_action(reply), f"should not push: {reply!r}"
    assert not narrates_action("Searching " + "x" * 300)  # long replies are real answers, not stalls

    # giving up halfway is pushed back too (only after the agent has already acted)
    assert gave_up("I'm sorry, I can't complete that task for you.")
    assert gave_up("Unfortunately I'm unable to find an episode.")
    assert not gave_up("Done — Cyberpunk: Edgerunners is now playing.")
    assert not gave_up("I opened Netflix and pressed play on episode 1.")

    # the push names the on-screen elements that fit what's left: play / episode first
    hints = next_step_hints(REQUEST, TITLE_PAGE)
    assert hints[0] in ('[4] button "Play"', '[6] button "Episode 1 Let You Down"'), hints
    assert '[4] button "Play"' in hints and '[3] text "Cyberpunk: Edgerunners"' in hints
    assert '[8] button "Rate"' not in hints and '[10] button' not in hints
    assert next_step_hints(REQUEST, "none detected") == []

    # scrolling: explicit direction wins, huge "pixel" amounts are capped, old signed amounts still work
    assert scroll_clicks({"amount": 200}) == (10, "up")
    assert scroll_clicks({"direction": "down", "amount": 200}) == (-10, "down")
    assert scroll_clicks({"direction": "down"}) == (-5, "down")
    assert scroll_clicks({"amount": -3}) == (-3, "down")
    assert scroll_clicks({}) == (-5, "down")
    print("narration detector: all cases pass")


def test_needs_computer():
    """With computer control off, clear desktop tasks stop before the model (which would only refuse)."""
    from app.agent import needs_computer
    tools = [{"id": "sample-planner", "name": "Planner"}, {"id": "sample-kanban", "name": "Kanban board"}]
    assert needs_computer("1. Use computer use to open up Netflix. 2. Click on my profile, which is Jamie.", tools)
    assert needs_computer(REQUEST, tools)                       # "open up Netflix for me? Click on ..."
    assert needs_computer("take a screenshot of my screen", tools)
    assert not needs_computer("open the planner", tools)        # a canvas tool, no computer needed
    assert not needs_computer("click the Done column and clear it", tools)  # could be the canvas: model decides
    assert not needs_computer("what is 15% of 80?", tools)
    print("needs_computer: all cases pass")


def test_transcribe_endpoint():
    """Without local speech-to-text the voice fallback says how to enable it instead of crashing."""
    from fastapi.testclient import TestClient
    from app import speech
    from app.main import app
    client = TestClient(app)
    assert client.get("/api/transcribe").json() == {"local": speech.available()}
    r = client.post("/api/transcribe", files={"file": ("speech.webm", b"\x1aE\xdf\xa3fake", "audio/webm")})
    if speech.available():
        assert r.status_code == 500 and "couldn't transcribe" in r.json()["detail"]  # garbage audio → clear error
        clip = _spoken_clip("Open the planner.")
        if clip:  # Windows: synthesise real speech and check it round-trips through the endpoint
            with open(clip, "rb") as f:
                r = client.post("/api/transcribe", files={"file": ("speech.wav", f, "audio/wav")})
            assert r.status_code == 200 and "planner" in r.json()["text"].lower(), r.json()
    else:
        assert r.status_code == 501 and "faster-whisper" in r.json()["detail"]
    print("transcribe endpoint: ok")


def _spoken_clip(sentence: str) -> str | None:
    import subprocess
    import tempfile
    if sys.platform != "win32":
        return None
    path = Path(tempfile.gettempdir()) / "cw_voice_test.wav"
    script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              f"$s.SetOutputToWaveFile('{path}'); $s.Speak('{sentence}'); $s.Dispose()")
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, timeout=60)
    return str(path) if done.returncode == 0 and path.exists() else None


if __name__ == "__main__":
    test_narration()
    test_needs_computer()
    test_transcribe_endpoint()
