"""Changing a marked part of a picture, and asking first when someone isn't sure what picture they want."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from app.media import Media, MediaError  # noqa: E402


def _media(tmp_path):
    saved = {}

    def save_bytes(actor, name, data):
        (tmp_path / "out.png").write_bytes(data)
        saved["name"] = name
        return {"id": "new1", "name": name}
    return Media(tmp_path / "m", SimpleNamespace(save_bytes=save_bytes), None), saved


def test_only_the_marked_part_changes(tmp_path, monkeypatch):
    media, _ = _media(tmp_path)
    picture, mask = tmp_path / "cat.png", tmp_path / "mask.png"
    Image.new("RGB", (400, 300), (0, 0, 255)).save(picture)
    marked = Image.new("L", (400, 300), 0)
    marked.paste(255, (0, 0, 100, 300))  # the left quarter
    marked.save(mask)
    calls = []

    def paint(prompt, out, w, h, seed, start=None, step=None, mask=None):
        calls.append((w, h, mask is not None))
        Image.new("RGB", (w, h), (255, 0, 0)).save(out)  # the maker paints everything red
    monkeypatch.setattr(media, "_paint", paint)
    media._edit_image("a red wall", picture, mask, None)
    result = Image.open(tmp_path / "out.png").convert("RGB")
    assert result.size == (400, 300)  # the original's own size
    assert result.getpixel((10, 150))[0] > 200  # marked: repainted
    assert result.getpixel((390, 150)) == (0, 0, 255)  # unmarked: exactly as it was
    assert calls == [(384, 256, True)]  # the maker works at a size it likes, multiples of 64


def test_an_empty_mask_is_turned_down(tmp_path, monkeypatch):
    media, _ = _media(tmp_path)
    picture, mask = tmp_path / "p.png", tmp_path / "m.png"
    Image.new("RGB", (64, 64)).save(picture)
    Image.new("L", (64, 64), 0).save(mask)
    monkeypatch.setattr(media, "_paint", lambda *a, **k: None)
    with pytest.raises(MediaError, match="Nothing is marked"):
        media._edit_image("x", picture, mask, None)


def test_cloud_makers_say_they_cant_edit_yet(tmp_path):
    media, _ = _media(tmp_path)
    with pytest.raises(MediaError, match="ChatGPT and Gemini edits aren't connected"):
        asyncio.run(media.run("make_image", {"prompt": "remove the hat", "image": "x", "with": "ChatGPT"}, None))


def test_the_viewer_request_gets_through_to_the_agent():
    from app.main import _chat_options
    opts = _chat_options({"image_edit": {"image": "abc123", "mask": "def456", "prompt": "remove the tree"}})
    assert opts["image_edit"] == {"image": "abc123", "mask": "def456", "prompt": "remove the tree"}
    assert "image_edit" not in _chat_options({"image_edit": {"image": 5}})


def _agent(request):
    from app.agent import Agent
    agent = Agent.__new__(Agent)
    agent.current_request = request
    turn = {"attachments": []}
    agent._turn_context = SimpleNamespace(get=lambda: turn)
    ran = []

    async def nothing(*a, **k):
        return None
    agent._set_status = agent._telemetry = nothing
    agent._persona = lambda: {}
    agent.on_files_changed = None

    async def run(name, args, actor):
        ran.append(args)
        return {"id": "p1", "name": "p.png", "kind": "image", "size": 1}
    agent.media = SimpleNamespace(run=run)
    return agent, turn, ran


def test_unsure_means_ask_first_then_make():
    agent, turn, ran = _agent("hey I kind of want to make an image but I don't know what")
    first = asyncio.run(agent._execute_media("make_image", {"prompt": "a cozy cabin in the snow"}, None))
    assert first["ok"] is False and "ask_user" in first["error"] and not ran
    second = asyncio.run(agent._execute_media("make_image", {"prompt": "a cozy cabin in the snow"}, None))
    assert second["ok"] is True and ran  # once asked, it goes ahead


def test_a_question_is_not_a_picture_description():
    agent, turn, ran = _agent("make me an image")
    out = asyncio.run(agent._execute_media("make_image", {"prompt": "what kind of image would you like to create?"}, None))
    assert out["ok"] is False and "question" in out["error"] and not ran


def test_a_clear_request_is_made_straight_away():
    agent, turn, ran = _agent("make me a picture of a fox in a hoodie")
    assert asyncio.run(agent._execute_media("make_image", {"prompt": "a fox wearing a hoodie, digital art"}, None))["ok"]
