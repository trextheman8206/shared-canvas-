"""Saved chats, spending limits, APIs, files, the arrow picture, live view and taking turns.

Run from backend/:  .venv\\Scripts\\python -m pytest -q tests/test_people.py
"""
import asyncio
import base64
import io
import sys
import threading
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from app.apis import APIError, APIRegistry  # noqa: E402
from app.assets import AssetError, AssetStore, safe_name  # noqa: E402
from app.capture import compose  # noqa: E402
from app.chats import ChatStore, owner_key  # noqa: E402
from app.gate import ModelGate  # noqa: E402
from app.gateway.openai_compat import split_think_tags  # noqa: E402
from app.liveview import LiveView  # noqa: E402
from app.prefs import Prefs, clean_background  # noqa: E402
from app.usage import Budget, BudgetExceeded, clean_limits  # noqa: E402

USER = "a" * 32


def test_chats_survive_a_restart_and_folders_keep_them(tmp_path):
    book = ChatStore(tmp_path).book(None)
    chat = book.index["active"]
    book.messages().append({"role": "user", "content": "plan my trip to Japan"})
    book.save(chat)
    assert book.get(chat)["title"].startswith("plan my trip")
    folder = book.add_folder("Travel")
    book.update(chat, {"folder": folder["id"]})
    other = book.new("Second")

    again = ChatStore(tmp_path).book(None)  # as after closing the app
    assert again.index["active"] == other["id"]
    assert again.messages(chat)[0]["content"] == "plan my trip to Japan"
    assert again.get(chat)["folder"] == folder["id"]
    again.delete_folder(folder["id"])
    assert again.get(chat)["folder"] is None, "deleting a folder must not lose its chats"
    with pytest.raises(ValueError):
        again.update(chat, {"folder": "missing"})


def test_chats_are_private_per_person(tmp_path):
    store = ChatStore(tmp_path)
    store.book(USER).messages().append({"role": "user", "content": "secret"})
    store.book(USER).save(store.book(USER).index["active"])
    assert store.book(None).messages() == []
    assert store.book("b" * 32).messages() == []
    with pytest.raises(ValueError):
        owner_key("../host")


def test_deleting_the_last_chat_leaves_a_new_one(tmp_path):
    book = ChatStore(tmp_path).book(None)
    book.delete(book.index["active"])
    assert len(book.index["chats"]) == 1 and book.messages() == []


def budget(tmp_path, **limits):
    return Budget(tmp_path / "usage.json", lambda: clean_limits(limits))


def test_budget_stops_at_the_limit_and_caps_the_reply(tmp_path):
    b = budget(tmp_path, daily_usd=1)
    allowed, hold = b.reserve("claude-opus-5-5", 1000, 16000)
    assert allowed == 16000
    b.release(hold)
    b.record("claude-opus-5-5", {"input_tokens": 0, "output_tokens": 49000})  # $0.98 at $20 per million
    allowed, hold = b.reserve("claude-opus-5-5", 0, 16000)
    assert allowed == pytest.approx(1000, abs=2), "a reply can't be allowed to pass the limit"
    b.release(hold)
    b.record("claude-opus-5-5", {"input_tokens": 0, "output_tokens": 1000})
    with pytest.raises(BudgetExceeded):
        b.reserve("claude-opus-5-5", 0, 16000)
    assert Budget(tmp_path / "usage.json", lambda: clean_limits({})).describe()["today"]["usd"] == pytest.approx(1.0)


def test_budget_counts_requests_in_flight(tmp_path):
    b = budget(tmp_path, daily_tokens=20000)
    first, _ = b.reserve("claude-sonnet-5-5", 0, 16000)
    assert first == 16000
    second, _ = b.reserve("claude-sonnet-5-5", 0, 16000)
    assert second == 4000, "two requests at once can't both spend the same room"


def test_unknown_model_is_priced_as_the_most_expensive(tmp_path):
    b = budget(tmp_path, daily_usd=1)
    b.record("claude-future-9", {"output_tokens": 20000})
    assert b.describe()["today"]["usd"] == pytest.approx(1.0)


def test_think_tags_become_thinking():
    assert split_think_tags("<think>hmm\nok</think>\nThe answer") == ("The answer", "hmm\nok")
    assert split_think_tags("plain") == ("plain", "")


def registry(tmp_path):
    return APIRegistry(tmp_path / "apis.json")


def test_api_keys_never_reach_a_screen_or_the_model(tmp_path):
    apis = registry(tmp_path)
    api = apis.add({"name": "Weather", "base_url": "https://api.example.com/", "description": "forecasts",
                    "headers": {"Authorization": "Bearer sk-secret"}}, None)
    shown = APIRegistry.public(api)
    assert "sk-secret" not in str(shown) and shown["headers"]["Authorization"] != "Bearer sk-secret"
    assert "sk-secret" not in str(apis.tool_specs(None))
    assert APIRegistry(tmp_path / "apis.json").get(api["id"])["headers"]["Authorization"] == "Bearer sk-secret"


def test_api_sharing_and_ownership(tmp_path):
    apis = registry(tmp_path)
    hosts = apis.add({"name": "H", "base_url": "https://h.example.com"}, None)
    mine = apis.add({"name": "U", "base_url": "https://u.example.com"}, USER)
    other = "b" * 32
    assert {a["id"] for a in apis.usable_by(USER)} == {hosts["id"], mine["id"]}
    assert {a["id"] for a in apis.usable_by(other)} == {hosts["id"]}
    assert {a["id"] for a in apis.usable_by(None)} == {hosts["id"]}, "a user's API never runs in the host's turn"
    apis.set_shared(hosts["id"], False)
    assert {a["id"] for a in apis.usable_by(USER)} == {mine["id"]}
    with pytest.raises(PermissionError):
        apis.remove(hosts["id"], USER)


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000", "http://localhost:8765", "http://192.168.1.1", "http://169.254.169.254"])
def test_a_users_api_cannot_reach_this_pc_or_network(tmp_path, url):
    apis = registry(tmp_path)
    api = apis.add({"name": "x", "base_url": url}, USER)
    with pytest.raises(APIError, match="private address"):
        asyncio.run(apis.call(api, {"method": "GET", "path": "/api/settings"}))


@pytest.mark.parametrize("path", ["https://evil.example.com/", "..//admin", "\\\\evil"])
def test_api_paths_stay_under_the_address(tmp_path, path):
    apis = registry(tmp_path)
    api = apis.add({"name": "x", "base_url": "https://api.example.com"}, None)
    with pytest.raises(APIError, match="relative"):
        asyncio.run(apis.call(api, {"method": "GET", "path": path}))


def test_bad_api_addresses_are_refused(tmp_path):
    apis = registry(tmp_path)
    for bad in ("file:///etc/passwd", "not a url", "https://user:pw@example.com"):
        with pytest.raises(ValueError):
            apis.add({"name": "x", "base_url": bad}, None)
    with pytest.raises(ValueError):
        apis.add({"name": "x", "base_url": "https://a.example.com", "headers": {"Host": "evil"}}, None)


def png(size=(40, 30)):
    out = io.BytesIO()
    Image.new("RGB", size, (200, 50, 50)).save(out, "PNG")
    return out.getvalue()


def test_files_are_private_and_names_are_safe(tmp_path):
    store = AssetStore(tmp_path)
    saved = store.save_bytes(USER, "../../evil.png", png())
    assert saved["name"] == "evil.png" and store.path(USER, saved["id"]).parent == tmp_path / USER
    with pytest.raises(KeyError):
        store.path("b" * 32, saved["id"])
    with pytest.raises(KeyError):
        store.path(USER, "../../x")
    assert safe_name("a<b>:c.txt") == "a_b_c.txt"


def test_image_edits_make_a_new_file(tmp_path):
    store = AssetStore(tmp_path)
    source = store.save_bytes(None, "red.png", png())
    made = store.edit(None, source["id"], "resize", {"width": 20})
    with Image.open(store.path(None, made["id"])) as img:
        assert img.size == (20, 15)
    assert store.path(None, source["id"]).exists()
    converted = store.edit(None, source["id"], "convert", {"format": "jpg"})
    assert converted["name"].endswith(".jpg")
    with pytest.raises(AssetError):
        store.edit(None, source["id"], "resize", {"width": 99999})
    with pytest.raises(AssetError):
        store.edit(None, source["id"], "unknown")


def test_media_edits_with_ffmpeg(tmp_path):
    import wave
    store = AssetStore(tmp_path)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * 16000)
    source = store.save_bytes(None, "tone.wav", buf.getvalue())
    trimmed = store.edit(None, source["id"], "trim", {"start": 0, "end": 1})
    with wave.open(str(store.path(None, trimmed["id"]))) as result:
        assert result.getnframes() == pytest.approx(8000, abs=200)
    assert not list((tmp_path / "host").glob("*.part*")), "no half-made files left behind"
    fake = store.save_bytes(None, "playlist.mp4", b"#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n")
    with pytest.raises(AssetError):
        store.edit(None, fake["id"], "trim", {"start": 0, "end": 1})


def test_generated_app_is_a_zip_without_escaping_paths(tmp_path):
    store = AssetStore(tmp_path)
    made = store.make_zip(USER, "snake", {"index.html": "<h1>hi</h1>", "js/game.js": "1"})
    with zipfile.ZipFile(store.path(USER, made["id"])) as z:
        assert sorted(z.namelist()) == ["index.html", "js/game.js"]
    with pytest.raises(AssetError):
        store.make_zip(USER, "bad", {"../evil.txt": "x"})


def test_background_choices_are_checked(tmp_path):
    prefs = Prefs(tmp_path)
    assert prefs.get(USER)["background"] == {"type": "default"}
    good = {"type": "gradient", "shape": "conic", "angle": 400, "stops": [{"color": "#112233", "at": 80}, {"color": "#445566", "at": 10}]}
    saved = prefs.update(USER, {"background": good, "plan": True, "thinking": "max"})
    assert saved["background"]["angle"] == 40 and saved["background"]["stops"][0]["at"] == 10
    assert Prefs(tmp_path).get(USER)["plan"] is True and prefs.get(None)["plan"] is False
    for bad in ({"type": "gradient", "stops": [{"color": "red;}", "at": 0}, {"color": "#000000", "at": 1}]},
                {"type": "gradient", "stops": [{"color": "#000000", "at": 0}]}, {"type": "image", "asset": "../x"}, {"type": "video"}):
        with pytest.raises(ValueError):
            clean_background(bad)


def test_arrow_picture_is_cropped_with_the_arrow_on_it():
    screen = Image.new("RGB", (2560, 1440), (10, 10, 10))
    result = compose(screen, (100, 100, 400, 300), (50, 50, 650, 450))
    with Image.open(io.BytesIO(base64.b64decode(result["data"]))) as img:
        assert img.size == (600, 400) == (result["width"], result["height"])
        assert img.convert("RGB").getpixel((250 - 50, 200 - 50))[0] > 200, "the arrow must be drawn on the picture"
    assert result["tip"] == [200, 150], "the point is given in the agent's 1280-wide screenshot scale"


def test_live_view_keeps_no_pictures_and_notices_changes():
    frames = iter([Image.new("RGB", (640, 360), (0, 0, 0)), Image.new("RGB", (640, 360), (0, 0, 0)),
                   Image.new("RGB", (640, 360), (255, 255, 255))])
    live = LiveView(grab=lambda: next(frames))
    live.observe()
    live.observe()
    assert not live.changed_since(0)
    live.observe()
    assert live.changed_since(0)
    kept = [v for v in vars(live).values() if isinstance(v, Image.Image)]
    assert not kept and len(live._last) == 64 * 36, "only a tiny fingerprint, never a picture"
    live.stop()
    assert live._last is None


def test_gate_runs_everyone_together_on_a_cloud_model():
    gate = ModelGate(lambda: False)
    running, peak = [0], [0]

    async def call():
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        await asyncio.sleep(0.02)
        running[0] -= 1
        return "ok"

    async def nothing():
        pass

    async def go():
        return await asyncio.gather(*(gate.run_user(call, nothing, nothing) for _ in range(3)))
    assert asyncio.run(go()) == ["ok"] * 3 and peak[0] == 3


def test_gate_host_goes_first_on_a_local_model_then_the_user_continues():
    gate = ModelGate(lambda: True)
    log = []

    async def user_call():
        log.append("user starts")
        await asyncio.sleep(0.15)
        log.append("user finishes")
        return "reply"

    async def wait():
        log.append("told to wait")

    async def resume():
        log.append("told it resumed")

    async def go():
        user = asyncio.create_task(gate.run_user(user_call, wait, resume))
        await asyncio.sleep(0.03)
        gate.host_started()
        log.append("host runs")
        await asyncio.sleep(0.25)
        log.append("host done")
        gate.host_finished()
        return await user

    assert asyncio.run(go()) == "reply"
    assert log == ["user starts", "host runs", "told to wait", "host done", "told it resumed", "user starts", "user finishes"]


def test_gate_stopping_a_waiting_user_really_stops():
    gate = ModelGate(lambda: True)

    async def nothing():
        pass

    async def call():
        return "never"

    async def go():
        gate.host_started()
        user = asyncio.create_task(gate.run_user(call, nothing, nothing))
        await asyncio.sleep(0.02)
        user.cancel()
        with pytest.raises(asyncio.CancelledError):
            await user
    asyncio.run(go())


@pytest.mark.parametrize("text, stops", [("Nova, stop", True), ("agent stop.", True), ("hey pixel stop now", True), ("stop", True),
                                         ("Stop!", True), ("don't stop the music", False), ("Nova, stop the timer", False),
                                         ("stop at the shop", False)])
def test_saying_a_name_then_stop(text, stops):
    from app import main
    assert main._is_stop(text) is stops


def test_plan_steps_are_read_from_model_text():
    from app.agent import parse_plan
    assert parse_plan("Sure:\n1. Open Blender\n2) Add a cup\n- Save") == ["Open Blender", "Add a cup", "Save"]
    assert parse_plan("Just do it") == []
    assert parse_plan("1. Check the current code\n2. Think about it\n3. Check the current code.\n4. Run the preview") == [
        "Check the current code", "Run the preview"]


def test_plan_is_only_answered_by_the_person_who_asked():
    from app import main
    agent = main.agent
    seen = []

    async def go():
        future = asyncio.get_running_loop().create_future()
        agent.pending_plans["p"] = {"future": future, "actor_id": USER, "payload": {"steps": ["a"], "chat_id": "wrong-chat"}}
        seen.append(agent.answer_plan("p", None, True))
        seen.append(agent.answer_plan("p", "b" * 32, True))
        seen.append(agent.answer_plan("p", USER, True))
        agent.pending_plans["p"]["payload"]["chat_id"] = agent._active_chat(USER)
        seen.append(agent.answer_plan("p", USER, True, ["edited", " "]))
        seen.append(await future)
        agent.pending_plans.pop("p")
    asyncio.run(go())
    assert seen == [False, False, False, True, ["edited"]]


def test_mic_listener_stops_when_told(monkeypatch):
    from app import micvoice
    if not micvoice.available():
        pytest.skip("no microphone packages")
    stop = threading.Event()
    stop.set()
    assert micvoice.listen(stop) == ""
