"""Models the app can't load are passed over, a failed video isn't swapped for a picture, and 3D makers are offered."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.media import RUNNABLE_3D, Media, MediaError  # noqa: E402
from app.studio import ModelShop  # noqa: E402


def _folder(root: Path, kind: str, name: str, *files: str) -> Path:
    p = root / kind / name
    p.mkdir(parents=True)
    for f in files:
        (p / f).write_text("{}", "utf-8")
    return p


def test_a_model_in_its_makers_own_format_is_passed_over(tmp_path):
    shop = ModelShop(tmp_path, SimpleNamespace(), SimpleNamespace())
    _folder(tmp_path, "video", "Wan-AI__Wan2.1-T2V-1.3B", "config.json")  # the original Wan release: no model_index.json
    good = _folder(tmp_path, "video", "ali-vilab__text-to-video-ms-1.7b", "model_index.json")
    shop.choose("video", "Wan-AI__Wan2.1-T2V-1.3B")
    assert shop.active("video") == good  # chosen, but it can't run: the one that can is used
    assert not ModelShop.runnable("video", tmp_path / "video" / "Wan-AI__Wan2.1-T2V-1.3B")
    assert ModelShop.runnable("voice", _folder(tmp_path, "voice", "v", "config.json"))


def _agent(request, run):
    from app.agent import Agent
    agent = Agent.__new__(Agent)
    agent.current_request = request
    turn = {"attachments": [], "media_asked": True}
    agent._turn_context = SimpleNamespace(get=lambda: turn)

    async def nothing(*a, **k):
        return None
    agent._set_status = agent._telemetry = nothing
    agent._persona = lambda: {}
    agent.on_files_changed = None
    agent.media = SimpleNamespace(run=run)
    return agent, turn


def test_a_failed_video_isnt_swapped_for_a_picture():
    made = []

    async def run(name, args, actor):
        if name == "make_video":
            raise MediaError("Wan2.1 couldn't run")
        made.append(name)
        return {"id": "p", "name": "p.png", "kind": "image", "size": 1}
    agent, turn = _agent("make a video of a person running", run)
    assert asyncio.run(agent._execute_media("make_video", {"prompt": "a person running on a track"}, None))["ok"] is False
    swapped = asyncio.run(agent._execute_media("make_image", {"prompt": "a person running on a track"}, None))
    assert swapped["ok"] is False and "not a picture" in swapped["error"] and "Wan2.1" in swapped["error"] and not made


def test_with_no_3d_maker_it_offers_to_get_one(tmp_path):
    media = Media(tmp_path / "m", None, None)
    media.shop = SimpleNamespace(installed=lambda: [])
    three_d = next(t for t in media.tools_for() if t["name"] == "make_3d_model")
    assert "ask them" in three_d["description"] and "get_3d_maker" in three_d["description"]
    assert all(r["id"] in three_d["description"] for r in RUNNABLE_3D)
    media.shop = SimpleNamespace(installed=lambda: [{"kind": "3d", "name": "openai/shap-e-img2img", "id": "openai__shap-e-img2img"}])
    three_d = next(t for t in media.tools_for({"3d": "openai__shap-e-img2img"}) if t["name"] == "make_3d_model")
    assert "shap-e-img2img" in three_d["description"] and "make_image" in three_d["description"]


def test_only_the_3d_makers_that_run_here_can_be_downloaded(tmp_path):
    media = Media(tmp_path / "m", None, None)
    started = []
    media.shop = SimpleNamespace(start=lambda repo, target, label, after, allow_bin: started.append(repo) or {"id": "j1"},
                                 folder=lambda kind, name: tmp_path / kind / name, choices=lambda: {})
    assert asyncio.run(media.get_maker("openai/shap-e"))["downloading"] == "openai/shap-e" and started == ["openai/shap-e"]
    try:
        asyncio.run(media.get_maker("someone/anything"))
        raise AssertionError("an unknown repo must not download")
    except MediaError:
        pass


def test_an_agent_can_keep_its_own_3d_maker(tmp_path):
    from app.profiles import Profiles
    made = Profiles(tmp_path / "agents.json").upsert({"name": "Pixel", "media": {"3d": "openai__shap-e-img2img"}})
    assert made["media"] == {"3d": "openai__shap-e-img2img"}
