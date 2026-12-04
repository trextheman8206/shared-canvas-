"""Which chat messages count as a plain 'open this app' request (launched without the model)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent import open_app_request, split_first_step  # noqa: E402

CHAINS = {
    "open Netflix in the hotbar, then click onto my account Jamie, then look up Cyberpunk and then click the first episode":
        ("open Netflix in the hotbar", "click onto my account Jamie, then look up Cyberpunk and then click the first episode"),
    "Open Blender and then create a cube": ("Open Blender", "create a cube"),
    "open netflix; search for cyberpunk": ("open netflix", "search for cyberpunk"),
    "Hey Nova, can you please open up Netflix for me? Click on my profile, which is Jamie, and then look up Cyberpunk.":
        ("Hey Nova, can you please open up Netflix for me?", "Click on my profile, which is Jamie, and then look up Cyberpunk."),
    "1. Use computer use to open up Netflix. 2. Click on my profile, which is Jamie. 3. Go to the search bar "
    "and look up Cyberpunk. 4. Play the first season and the first episode of Cyberpunk for me.":
        ("Use computer use to open up Netflix.", "2. Click on my profile, which is Jamie. 3. Go to the search bar "
         "and look up Cyberpunk. 4. Play the first season and the first episode of Cyberpunk for me."),
    "open Netflix, and click my profile": ("open Netflix", "click my profile"),
    "open Netflix": ("open Netflix", ""),
}

CASES = {
    "open Netflix": "Netflix",
    "Open up Netflix for me.": "Netflix",
    "Can you please open up Netflix using computer use?": "Netflix",
    "hey claude, could you open Netflix in my hotbar": "Netflix",
    "Use computer use to open up Netflix.": "Netflix",
    "Hey Nova, can you please open up Netflix for me?": "Netflix",
    "1. open Spotify": "Spotify",
    "launch blender": "blender",
    "please start the Godot app": "Godot",
    "open file explorer": "file explorer",
    # not plain launches -> handled by the model
    "open the report.docx file on my desktop": None,
    "open Netflix and then play Stranger Things": None,
    "move the card to done": None,
    "what apps are open?": None,
}


def test_open_app_request():
    for text, expected in CASES.items():
        got = open_app_request(text)
        assert got == expected, f"{text!r}: expected {expected!r}, got {got!r}"
    for text, expected in CHAINS.items():
        got = split_first_step(text)
        assert got == expected, f"{text!r}: expected {expected!r}, got {got!r}"
        assert open_app_request(got[0]) is not None, f"first step of {text!r} should be a launch"
    print("open-app request + chain parsing: all cases pass")


if __name__ == "__main__":
    test_open_app_request()
