"""Agents' own picture and video models, a picture turned into a video, and answers as voice notes."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.media import TOOLS, Media  # noqa: E402
from app.profiles import Profiles  # noqa: E402


def test_an_agent_keeps_its_media_models_and_voice_note_choice(tmp_path):
    profiles = Profiles(tmp_path / "agents.json")
    made = profiles.upsert({"name": "Loona", "media": {"image": "sdxl__turbo", "video": "bad id!", "3d": "x", "voice": "y"}, "voice_notes": 1})
    assert made["media"] == {"image": "sdxl__turbo", "3d": "x"}  # only known kinds, only safe folder names
    assert made["voice_notes"] is True


def test_make_video_takes_a_picture_to_start_from():
    video = next(t for t in TOOLS if t["name"] == "make_video")
    assert "image" in video["parameters"]["properties"]


def test_the_agents_own_model_wins_when_it_is_still_downloaded(tmp_path):
    (tmp_path / "video" / "mine").mkdir(parents=True)
    shop = SimpleNamespace(folder=lambda kind, model_id: tmp_path / kind / model_id, active=lambda kind: tmp_path / "video" / "app-pick")
    media = Media(tmp_path / "m", None, None)
    media.shop = shop
    assert media._model_for("video", "mine") == tmp_path / "video" / "mine"
    assert media._model_for("video", "deleted-since") == tmp_path / "video" / "app-pick"
    assert media._model_for("video", None) == tmp_path / "video" / "app-pick"


def test_the_ai_is_told_every_maker_so_it_can_offer_them(tmp_path):
    media = Media(tmp_path / "m", None, None)
    media.shop = SimpleNamespace(installed=lambda: [{"kind": "image", "name": "stabilityai/sdxl-turbo", "id": "stabilityai__sdxl-turbo"},
                                                     {"kind": "video", "name": "Lightricks/LTX", "id": "Lightricks__LTX"}])

    async def cloud(prompt):
        return b"", ".png"
    media.cloud_image = media.gemini_image = cloud
    tools = {t["name"]: t for t in media.tools_for({"video": "Lightricks__LTX"})}
    image, video = tools["make_image"]["description"], tools["make_video"]["description"]
    assert "sdxl-turbo" in image and "ChatGPT" in image and "Gemini" in image and "built-in" in image
    assert "LTX" in video and "can't make videos here yet" in video and "uses the model Lightricks__LTX" in video
    assert "ask_user" in image  # unsure: it talks it through and offers the makers
    assert "model" in tools["make_image"]["parameters"]["properties"]
    assert "model" not in TOOLS[0]["parameters"]["properties"]  # the shared list itself is left alone


def test_a_video_from_a_picture_starts_on_that_picture(tmp_path, monkeypatch):
    from PIL import Image
    picture = tmp_path / "cat.png"
    Image.new("RGB", (300, 200), (200, 30, 30)).save(picture)
    media = Media(tmp_path / "m", SimpleNamespace(save_bytes=lambda actor, name, data: {"id": "v1", "name": name}), None)
    painted = []

    def paint(prompt, out, w, h, seed, start=None, step=None):
        painted.append(start)
        Image.new("RGB", (w, h)).save(out)
    monkeypatch.setattr(media, "_paint", paint)
    import shutil
    if not shutil.which("ffmpeg"):
        return  # joining frames needs ffmpeg; the start frame is what this checks
    media._make_video("make it walk", {"image": str(picture), "seconds": 2}, None)
    assert painted[0].name == "key000.png"  # the first painted frame grows from their picture
    assert len(painted) == 2  # the picture itself is frame one


def test_an_answer_comes_with_a_voice_note_when_the_agent_wants_one():
    from app.agent import Agent
    agent = Agent.__new__(Agent)
    sent = []

    class Hub:
        async def broadcast(self, message):
            sent.append(message)
    agent.hub = Hub()
    turn = {"chat_id": "c1", "history": [{"role": "assistant", "content": "Hi there"}], "thinking": [], "attachments": []}
    agent._turn_context = SimpleNamespace(get=lambda: turn)
    agent._actor_context = SimpleNamespace(get=lambda: None)
    agent._persona = lambda: {"voice_notes": True}

    async def nothing(*a, **k):
        return None
    agent._set_status = agent._telemetry = nothing

    async def note(text, actor):
        return {"id": "n1", "name": "Voice note.wav", "kind": "audio"}
    agent.voice_note = note
    asyncio.run(agent._broadcast_chat("assistant", "Hi there"))
    assert sent[-1]["voice_note"] is True and sent[-1]["attachments"][0]["id"] == "n1"
    agent._persona = lambda: {}
    asyncio.run(agent._broadcast_chat("assistant", "Plain"))
    assert "voice_note" not in sent[-1]
