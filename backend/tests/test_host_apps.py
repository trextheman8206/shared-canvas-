"""Blender, Godot and Obsidian stay the host's, devices lend only what's switched on, and copies of models are real copies."""
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT.parent / "control_mesh"))

from app import obsidian_mcp  # noqa: E402
from app.blender import BlenderLink  # noqa: E402
from app.hostapps import HostApps  # noqa: E402
from app.tools import HOST_ONLY_TOOLS, ToolRegistry  # noqa: E402
from app.training import Trainer, TrainingError  # noqa: E402
from backend.devices import HOST, DeviceBook, Live, pools  # noqa: E402


def test_reopening_managed_obsidian_restores_the_existing_vault(tmp_path):
    manager = SimpleNamespace()
    apps = HostApps(manager, BlenderLink(manager), tmp_path)
    owner = "a" * 32
    profile = apps.folder(owner, "obsidian") / "profile"
    profile.mkdir()
    vault = apps._notes_of(owner)
    note = vault / "Existing.md"
    note.write_text("Saved note", "utf-8")
    listing = profile / "obsidian.json"
    listing.write_text(json.dumps({"vaults": {"existing": {"path": str(vault), "open": False}}, "theme": "dark"}), "utf-8")
    apps._reopen_managed_vault(owner, SimpleNamespace(command=[f"--user-data-dir={profile}"]))
    saved = json.loads(listing.read_text("utf-8"))
    assert saved["vaults"] == {"existing": {"path": str(vault), "open": True}}
    assert saved["theme"] == "dark"
    assert note.read_text("utf-8") == "Saved note"


@pytest.fixture()
def book(tmp_path):
    return DeviceBook(tmp_path / "devices.json")


def test_a_code_survives_another_screen_asking_for_a_new_one(book):
    first = book.new_code(HOST)
    second = book.new_code(HOST)
    assert book.pair(first, "Phone")[0]
    assert book.pair(second, "Other")[0]
    with pytest.raises(ValueError):
        book.pair(first, "Phone")  # still only works once


def test_codes_kept_are_limited(book):
    codes = [book.new_code(HOST) for _ in range(9)]
    assert sum(v[0] == HOST for v in book.codes.values()) <= 5 and codes[-1] in book.codes


def test_same_device_connecting_again_is_one_device(book):
    first_id, first_token = book.pair(book.new_code(HOST), "Phone")
    second_id, second_token = book.pair(book.new_code(HOST), "Phone")
    assert first_id == second_id and len(book.items) == 1
    assert book.by_token(first_token) is None and book.by_token(second_token)["id"] == first_id


def test_one_persons_device_isnt_merged_with_anothers(book):
    assert book.pair(book.new_code(HOST), "Phone")[0] != book.pair(book.new_code("sam"), "Phone")[0]


def live(stats):
    return Live(ws=None, stats=stats)


STATS = {"ram": {"total_mb": 8000, "used_mb": 2000}, "gpus": [{"memory_total_mb": 6000, "memory_used_mb": 1000}], "disk": {"total_mb": 100000, "used_mb": 50000}}


def test_pools_count_only_whats_lent(book):
    host_id, _ = book.pair(book.new_code(HOST), "Mine")
    user_id, _ = book.pair(book.new_code("sam"), "Theirs")
    book.live = {host_id: live(STATS), user_id: live(STATS)}
    laptop = {"ram": {"total_mb": 16000, "used_mb": 8000}, "gpus": [], "disk": {"total_mb": 500000, "used_mb": 1000}}
    assert pools(book, laptop)["ram"]["total_mb"] == 24000  # the host's own devices add everything; a user's nothing yet
    book.set(user_id, share={"ram": True})
    found = pools(book, laptop)
    assert found["ram"]["total_mb"] == 32000 and found["storage"]["total_mb"] == 600000 and found["vram"]["total_mb"] == 6000


def test_lending_stops_when_the_time_is_up(book):
    user_id, _ = book.pair(book.new_code("sam"), "Theirs")
    book.set(user_id, share={"ram": True}, share_until=time.time() - 1)
    assert not book.lending(book.items[user_id])["ram"]
    book.set(user_id, share_until=time.time() + 60)
    assert book.lending(book.items[user_id])["ram"]


def test_users_dont_get_the_hosts_apps_until_allowed(tmp_path):
    registry = ToolRegistry(tmp_path / "tools", ROOT / "sample_tools")
    assert HOST_ONLY_TOOLS == {"sample-blender", "sample-godot", "sample-obsidian", "sample-pen"}
    assert not HOST_ONLY_TOOLS & {t["id"] for t in registry.list("sam")}
    assert HOST_ONLY_TOOLS <= {t["id"] for t in registry.list()}
    registry.granted = {"sample-godot"}
    assert not {t["id"] for t in registry.list("sam")} & HOST_ONLY_TOOLS  # a host setting cannot expose native apps to guests


def test_the_apps_say_they_are_mcp_and_have_no_prompt_box(tmp_path):
    registry = ToolRegistry(tmp_path / "tools", ROOT / "sample_tools")
    for tool in HOST_ONLY_TOOLS:
        assert registry.get(tool)["kind"] == "mcp"
        html = registry.html(tool)
        assert "/*CW_APP_VIEW*/" not in html and "app_frame" in html and 'id="ask"' not in html
    assert registry.get("sample-notes")["kind"] == "html"


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    home = tmp_path / "vault"
    home.mkdir()
    (home / "Ideas.md").write_text("A cup in Blender", "utf-8")
    (home / ".obsidian").mkdir()
    (home / ".obsidian" / "app.json").write_text("{}", "utf-8")
    (tmp_path / "obsidian").mkdir()
    (tmp_path / "obsidian" / "obsidian.json").write_text(json.dumps({"vaults": {"a": {"path": str(home), "open": True}}}), "utf-8")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    return home


def test_obsidian_notes(vault):
    assert "Ideas.md" in obsidian_mcp.call("list_notes", {})
    assert "Ideas.md" in obsidian_mcp.call("search_notes", {"words": "blender cup"})
    assert obsidian_mcp.call("read_note", {"note": "Ideas"}) == "A cup in Blender"
    obsidian_mcp.call("write_note", {"note": "New/Plan", "text": "one"})
    obsidian_mcp.call("append_note", {"note": "New/Plan.md", "text": "two"})
    assert (vault / "New" / "Plan.md").read_text("utf-8") == "one\ntwo"


@pytest.mark.parametrize("note", ["../outside", "..\\outside", ".obsidian/app", "C:/Windows/evil"])
def test_obsidian_stays_in_the_vault(vault, note):
    with pytest.raises(ValueError):
        obsidian_mcp.call("write_note", {"note": note, "text": "x"})


@pytest.fixture()
def trainer(tmp_path):
    return _trainer(tmp_path)


def _trainer(tmp_path):
    made = Trainer.__new__(Trainer)
    made.models_dir = tmp_path / "models"
    return made


def test_a_copy_takes_no_room_and_has_its_own_instructions(tmp_path, trainer):
    source = tmp_path / "bonsai-27b.gguf"
    source.write_bytes(b"model")
    trainer.copy_model({"path": str(source)}, "bonsai blender!", "Build things in Blender.")
    copy = tmp_path / "models" / "bonsai-blender" / "bonsai-blender.gguf"
    assert copy.read_bytes() == b"model" and copy.samefile(source)
    assert trainer.instructions_for("bonsai-blender/bonsai-blender.gguf") == "Build things in Blender."
    assert trainer.instructions_for("something-else.gguf") == ""
    with pytest.raises(TrainingError):
        trainer.copy_model({"path": str(source)}, "bonsai blender", "again")


def test_big_or_unknown_models_say_why_they_cant_be_retrained(trainer):
    rows = trainer.your_models([
        {"id": "a", "name": "Bonsai-27B-Q4", "size": 9 * 1073741824, "source": "LM Studio", "path": "x.gguf"},
        {"id": "b", "name": "SmolLM3-3B-Q4", "size": 2 * 1073741824, "source": "app", "path": "y.gguf"},
        {"id": "c", "name": "tiny", "size": 1, "source": "app", "path": "z.gguf", "mini": True}])
    assert [r["id"] for r in rows] == ["a", "b"]
    assert not rows[0]["retrain_from"] and "Too big" in rows[0]["why_not"] and rows[0]["copyable"]
    assert rows[1]["retrain_from"] == "HuggingFaceTB/SmolLM3-3B"


def test_the_ai_has_to_ask_before_making_things():
    source = Path(ROOT / "app" / "agent.py").read_text("utf-8")
    block = source[source.index('if call.name in ("create_tool", "add_button", "remove_button")'):]
    assert block.index("self._approve") < block.index("self._execute_ai_space"), "asks first, whatever mode it's in"
    assert "self.mode" not in block[:block.index("self._approve")]


def test_the_phone_is_the_same_person_on_both_servers():
    from app.chats import PHONE_HOST
    import re as _re
    from backend import devices
    assert devices.PHONE_HOST == PHONE_HOST
    control = (ROOT.parent / "control_mesh" / "backend" / "main.py").read_text("utf-8")
    assert _re.search(r'^PHONE_HOST = "([a-f0-9]{32})"', control, _re.M).group(1) == PHONE_HOST


def test_the_hosts_phone_gets_the_apps_a_user_doesnt(tmp_path):
    from app.chats import PHONE_HOST
    registry = ToolRegistry(tmp_path / "tools", ROOT / "sample_tools")
    assert HOST_ONLY_TOOLS <= {t["id"] for t in registry.list(PHONE_HOST)}


def test_nothing_on_the_phone_page_calls_itself():
    """`window.sendPrompt = () => sendPrompt()` replaced the send function with one that called itself forever."""
    import re as _re
    page = (ROOT.parent / "control_mesh" / "frontend" / "mobile.js").read_text("utf-8")
    assert not [m for m in _re.finditer(r"^window\.(\w+) = .*=>\s*(\w+)\(", page, _re.M) if m.group(1) == m.group(2)]


def people(tmp_path):
    from app.blender import BlenderLink
    from app.hostapps import HostApps
    mcp = SimpleNamespace(servers={})
    return HostApps(mcp, BlenderLink(mcp), tmp_path)


def test_everyone_has_their_own_folder_and_the_ai_stays_in_it(tmp_path):
    apps = people(tmp_path)
    one, two = "a" * 32, "b" * 32
    game = apps._new_game(one)
    assert (game / "project.godot").exists() and apps.folder(one, "godot") != apps.folder(two, "godot")
    assert [c["path"] for c in apps.choices(two, "godot")] == ["new"]  # nobody sees anyone else's
    assert not apps.path_problem(one, {"projectPath": str(game), "scenePath": "scenes/a.tscn"})
    assert apps.path_problem(one, {"projectPath": str(apps.folder(two, "godot"))})
    assert apps.path_problem(one, {"projectPath": str(game), "scenePath": "../../../../../secret"})
    assert apps.path_problem(one, {"directory": "C:/Windows"})


def test_native_editors_are_exclusive_to_the_host_even_with_legacy_shares(tmp_path):
    from app.chats import PHONE_HOST
    apps = people(tmp_path)
    assert apps.allowed_for(None) == apps.allowed_for(PHONE_HOST) == {"blender", "godot", "obsidian", "pen"}
    assert apps.allowed_for("c" * 32) == set()
    apps.granted = lambda: {"sample-godot", "sample-pen"}
    assert apps.allowed_for("c" * 32) == set()  # Legacy shares cannot expose the Windows host.


def test_the_window_takes_the_shape_of_the_screen():
    from app.hostapps import fit_window
    wide, tall = fit_window(1600, 900), fit_window(400, 800)
    assert wide[0] > wide[1] and tall[1] > tall[0]
    assert abs(wide[0] / wide[1] - 16 / 9) < 0.02


def test_a_summary_reads_through_the_whole_of_it():
    from app.notebooks import SUMMARY_PIECE, SUMMARY_PIECES, sample_text
    text = "a" * 100_000 + "END"
    sample = sample_text(text)
    assert sample.endswith("END") and len(sample) < SUMMARY_PIECES * SUMMARY_PIECE + 40
    assert sample_text("short") == "short"


def test_replies_are_compressed_unless_turned_off(tmp_path):
    from app.prefs import Prefs
    prefs = Prefs(tmp_path)
    assert prefs.get(None)["compress"] is True
    assert prefs.update(None, {"compress": False})["compress"] is False


@pytest.mark.parametrize("text,job", [("Why is the sky blue?", False), ("what's the capital of France", False), ("explain how a rocket works", False),
                                      ("build me a landing page", True), ("make a game in godot and add a player", True), ("write a detailed report on rockets", True)])
def test_a_plan_is_for_jobs_not_questions(text, job):
    from app.agent import is_a_job
    assert is_a_job(text) is job


def test_godot_opens_a_projects_real_scene(tmp_path):
    from app.hostapps import first_scene
    (tmp_path / "project.godot").write_text('[application]\n', "utf-8")
    assert first_scene(tmp_path) == ""
    (tmp_path / "levels").mkdir()
    (tmp_path / "levels" / "two.tscn").write_text("", "utf-8")
    (tmp_path / "world.tscn").write_text("", "utf-8")
    assert first_scene(tmp_path) == "res://world.tscn"
    (tmp_path / "project.godot").write_text('[application]\nrun/main_scene="res://levels/two.tscn"\n', "utf-8")
    assert first_scene(tmp_path) == "res://levels/two.tscn"


@pytest.mark.parametrize("name,quant", [("model-Q4_K_M.gguf", "Q4_K_M"), ("Qwen3.8-27B-UD-IQ1_S.gguf", "IQ1_S"), ("x.Q8_0.gguf", "Q8_0"), ("my-f16.gguf", "F16"), ("plain.gguf", "")])
def test_quantization_is_read_from_the_name(name, quant):
    from app.studio import quant_of
    assert quant_of(name) == quant


def test_two_users_share_a_local_model_and_a_third_waits():
    import asyncio
    from app.gate import ModelGate

    async def go():
        gate = ModelGate(lambda: True, slots=2)
        running, peak = 0, 0

        async def work():
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.02)
            running -= 1
            return "done"

        async def nothing():
            pass
        results = await asyncio.gather(*(gate.run_user(work, nothing, nothing) for _ in range(5)))
        return results, peak
    results, peak = asyncio.run(go())
    assert results == ["done"] * 5 and peak == 2


def test_a_pythons_mistake_comes_with_its_line_and_nothing_runs(tmp_path):
    from app.snippets import check_python
    marker = tmp_path / "ran"
    assert check_python(f"open({str(marker)!r}, 'w')") == [] and not marker.exists()
    found = check_python("x = 1\ndef broken(:\n  pass\n")
    assert found[0]["line"] == 2


def test_lessons_come_back_when_they_fit(tmp_path):
    from app.snippets import CodeLessons, SNIPPETS, get_snippet
    lessons = CodeLessons(tmp_path)
    lessons.add(None, "In html: score is not defined. Fixed: let score = 0 added.")
    lessons.add(None, "In html: canvas context was null.")
    lessons.add("a" * 32, "Someone else's lesson")
    assert lessons.relevant(None, "make a game with a score")[0].startswith("In html: score")
    assert "Someone else's lesson" not in lessons.relevant(None, "lesson")
    assert get_snippet("snake")["ok"] and not get_snippet("nope")["ok"] and len(SNIPPETS) >= 12
