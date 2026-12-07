"""Locks, searching, private chats, phone tasks, model options, token history and borders."""
import json
import time
from pathlib import Path

import numpy as np
import pytest

from app.chats import ChatBook
from app.memory import MemoryStore
from app.profiles import Profiles


def test_built_in_agents_can_be_deleted_on_purpose_and_brought_back(tmp_path):
    """Built-ins used to be locked; now they can be deleted (and stay gone after a restart) and restored in one go."""
    book = Profiles(tmp_path / "agents.json")
    assert all(a["built_in"] for a in book.describe()["agents"])
    mine = book.upsert({"name": "Mine"})
    assert not next(a for a in book.describe()["agents"] if a["id"] == mine["id"])["built_in"]
    book.delete("ledger")
    assert "ledger" not in {a["id"] for a in Profiles(tmp_path / "agents.json").agents}  # deleted on purpose: stays gone
    with pytest.raises(ValueError):
        book.delete("no-such-agent")
    assert book.restore_built_in() == ["ledger"]
    book.delete(mine["id"])


def test_a_deleted_built_in_comes_back(tmp_path):
    path = tmp_path / "agents.json"
    path.write_text(json.dumps({"active": "nova", "agents": [{"id": "nova", "name": "Nova"}]}), "utf-8")
    assert {a["id"] for a in Profiles(path).agents} == {"nova", "ledger", "pixel", "mail"}


def test_what_built_ins_learned_is_locked_but_others_arent(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path)
    locked, free = store.remember("pixel", "Keep this"), store.remember("mine", "Not this")
    with pytest.raises(ValueError):
        store.delete("pixel", locked["id"])
    assert store.get("pixel", locked["id"])
    assert next(m for m in store.list() if m["id"] == locked["id"])["locked"] is True
    monkeypatch.setattr("send2trash.send2trash", lambda p: Path(p).unlink())
    store.delete("mine", free["id"])
    assert not store.get("mine", free["id"])
    store.delete("pixel", locked["id"], force=True)  # only ever for an empty recording


@pytest.fixture()
def book(tmp_path):
    return ChatBook(tmp_path)


def said(book, chat, *lines):
    messages = book.messages(chat)
    for i, line in enumerate(lines):
        messages.append({"role": "user" if i % 2 == 0 else "assistant", "content": line})
    book.save(chat)


def test_searching_names_folders_and_what_was_said(book):
    folder = book.add_folder("Work stuff")
    one = book.new("Holiday plans")["id"]
    two = book.new("Budget", folder["id"])["id"]
    said(book, one, "What about the volcano tour", "Sounds fun")
    book._messages.clear()  # as it would be after a restart
    assert [c["id"] for c in book.search("holiday")] == [one]
    assert [c["id"] for c in book.search("work")] == [two]
    found = book.search("volcano")
    assert found[0]["id"] == one and "volcano" in found[0]["snippet"]
    assert book.search("giraffes") == [] and book.search("") == []


def test_private_chats_go_after_24_hours_and_stay_out_of_search(book):
    private = book.new(private=True)["id"]
    said(book, private, "secret volcano")
    assert book.get(private)["title"] == "Private chat" and book.search("volcano") == []
    keeper = book.new("Normal")["id"]
    assert book.forget_old_private() == 0  # not yet
    book.get(private)["updated"] = time.time() - 25 * 3600
    assert book.forget_old_private() == 1
    with pytest.raises(KeyError):
        book.get(private)
    assert book.get(keeper) and not (book.folder / f"{private}.json").exists()


def test_a_private_chat_in_use_isnt_deleted(book):
    private = book.new(private=True)["id"]
    book.get(private)["updated"] = time.time() - 25 * 3600
    assert book.forget_old_private() == 0  # it's the open one


def test_a_chat_as_words_for_notebook(book):
    chat = book.new("x")["id"]
    said(book, chat, "Hello", "Hi there")
    book.messages(chat).append({"role": "tool", "content": "noise"})
    assert book.text_of(chat) == "Me: Hello\n\nAI: Hi there"


# -- phone ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("asked,left", [("Open Netflix and go on my profile", True), ("open netflix then play cyberpunk", True), ("Open Netflix on my phone", False), ("Open Netflix", False)])
def test_opening_an_app_isnt_the_end_if_they_asked_for_more(asked, left):
    from app.agent import device_work_left
    assert device_work_left(asked, ["open_app"]) == left
    assert not device_work_left(asked, ["open_app", "click", "click"])


# -- speed -----------------------------------------------------------------------------------------------
def test_short_questions_skip_thinking_on_medium_only():
    from app.gateway.openai_compat import skip_thinking
    short, long = [{"role": "user", "content": "What's 2+2?"}], [{"role": "user", "content": "x" * 300}]
    assert skip_thinking("off", long) and skip_thinking("low", long)
    assert skip_thinking("medium", short) and not skip_thinking("medium", long)
    assert not skip_thinking("high", short) and not skip_thinking("max", short)
    assert not skip_thinking("medium", [{"role": "tool", "content": "x"}])
    assert not skip_thinking("medium", [{"role": "user", "content": "Fix ```x```"}])


def test_slim_tools_keep_the_names_and_choices():
    from app.agent import _slim_tools
    slim = _slim_tools([{"name": "a", "description": "First sentence. Second one.", "parameters": {"type": "object", "properties": {"b": {"type": "string", "enum": ["x"], "description": "long words"}}, "required": ["b"]}}])[0]
    assert slim["name"] == "a" and slim["description"] == "First sentence" and slim["parameters"]["properties"]["b"] == {"type": "string", "enum": ["x"]} and slim["parameters"]["required"] == ["b"]


# -- models ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,family,version", [("Bonsai-27B-Q8_0", "Bonsai-27B", "Q8_0"), ("Bonsai-27B-Q1_0", "Bonsai-27B", "Q1_0"), ("Qwen3.5-4B-UD-Q4_K_XL", "Qwen3.5-4B-UD", "Q4_K_XL"), ("model.F16", "model", "F16"), ("Plain", "Plain", ""), ("Qwen3.8-27B-UD-IQ1_S", "Qwen3.8-27B-UD", "IQ1_S")])
def test_versions_of_a_model_group_together(name, family, version):
    from app.localai import split_version
    assert split_version(name) == (family, version)


def test_how_a_model_loads():
    from app.localai import load_flags
    assert load_flags({}, 16384) == ["-c", "16384", "--fit", "on"]
    assert load_flags({"gpu_layers": 12, "context": 4096, "memory": "ram"}, 16384) == ["-c", "4096", "-ngl", "12", "--load-mode", "none"]
    assert load_flags({"memory": "locked"}, 16384)[-2:] == ["--load-mode", "mlock"]
    import os
    assert load_flags({"memory": "fast_ssd"}, 16384)[-1] == ("mmap" if os.name == "nt" else "dio")  # Windows' DIO loader turns mmap off
    assert load_flags({"gpu_layers": 0}, 8192)[2:] == ["-ngl", "0"]


def test_reading_a_models_layers(tmp_path):
    import struct
    from app.localai import gguf_layer_count

    def text(s):
        return struct.pack("<Q", len(s)) + s.encode()
    body = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", 3)
    body += text("general.name") + struct.pack("<I", 8) + text("x")
    body += text("tokenizer.list") + struct.pack("<I", 9) + struct.pack("<I", 8) + struct.pack("<Q", 2) + text("a") + text("bc")
    body += text("qwen.block_count") + struct.pack("<I", 4) + struct.pack("<I", 33)
    path = tmp_path / "m.gguf"
    path.write_bytes(body)
    assert gguf_layer_count(str(path)) == 33
    bad = tmp_path / "bad.gguf"
    bad.write_bytes(b"nope")
    assert gguf_layer_count(str(bad)) == 0


def test_token_history_records_speed_and_task(tmp_path):
    from app.localai import Library, Runner, Runtime
    runner = Runner(tmp_path, Runtime(tmp_path), Library(tmp_path), None)
    runner.model = {"id": "m", "name": "Model"}
    runner.task = "Write a poem"
    runner.note_timings({"predicted_per_second": 87.0, "predicted_n": 50, "prompt_per_second": 500.0, "prompt_n": 20})
    row = runner.token_history()[-1]
    assert row["speed"] == 87.0 and row["task"] == "Write a poem" and row["model"] == "Model" and row["tokens"] == 50


# -- what's using each gauge -----------------------------------------------------------------------------
def test_top_users_names_things_and_sorts_them():
    from app.sysmon import top_users
    found = top_users()
    assert found["ram"] and found["ram"][0]["value"] >= found["ram"][-1]["value"]


# -- borders ---------------------------------------------------------------------------------------------
def test_the_edges_are_cut_on_the_diagonal_so_corners_join():
    from app.overlay import EDGE, _edge_mask
    mask = np.asarray(_edge_mask(300, 2.3))
    assert mask.shape == (EDGE, 300)
    assert mask[0, 150] > 200 and mask[EDGE - 1, 150] < 5  # bright at the edge, gone inward
    assert mask[30, 5] == 0 and mask[30, 294] == 0  # past the diagonal at both ends
    assert mask[5, 30] > 0


@pytest.mark.parametrize("draw", ["_digits_tile", "_circuit_tile"])
def test_pattern_tiles_draw_something(draw):
    from app import overlay
    tile = getattr(overlay, draw)(400, 70, (0, 255, 90), 1)
    assert tile.size == (400, 70) and tile.getchannel("A").getbbox()


def test_going_between_apps_gets_told_how():
    from app.agent import between_apps_note
    assert "glb" in between_apps_note("use blender and make a cup and then put that cup in godot")
    assert between_apps_note("make a cup in blender") == ""


def test_a_phone_task_that_only_opened_the_app_is_not_finished():
    from app.agent import device_work_left
    assert device_work_left("open netflix and go on my profile", ["open_app"])
    assert device_work_left("open netflix, go on my profile", ["open_app"])
    assert not device_work_left("open netflix", ["open_app"])
    assert not device_work_left("open netflix and go on my profile", ["open_app", "click"])


def test_dictation_drops_the_mistakes_you_correct_out_loud():
    from app.corrections import fix
    assert fix("Make the app run so efficiently. It runs at 15. Oh, wait. No, actually I meant to say 50.") == "Make the app run so efficiently. It runs at 50."
    assert fix("Send it to John, sorry, I meant Mike.") == "Send it to Mike."
    assert fix("Go to the store, no wait, I mean the park.") == "Go to the park."
    assert fix("I want pizza. Scratch that, I want tacos.") == "I want tacos."
    assert fix("Set the RAM to 15, no, 50 percent.") == "Set the RAM to 50 percent."
    for ordinary in ("Wait for me at the door.", "Sorry I'm late, I mean it.", "I meant it when I said thanks.", "No I don't want that."):
        assert fix(ordinary) == ordinary


def test_mcp_and_api_sort_themselves():
    from app.connectors import detect
    assert detect("npx -y @modelcontextprotocol/server-filesystem C:\\x")["servers"][0]["name"] == "filesystem"
    assert detect("https://api.github.com")["kind"] == "api"
    got = detect('{"mcpServers": {"memory": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-memory"]}}}')
    assert got["kind"] == "mcp" and got["servers"][0]["name"] == "memory"
    import pytest
    with pytest.raises(ValueError):
        detect("https://example.com/mcp")


def test_windows_and_this_app_cant_be_closed_from_the_gauges():
    from app.sysmon import closable
    assert not closable("Windows: background services") and not closable("Shared Canvas: window") and not closable("MsMpEng")
    assert closable("Discord") and closable("Microsoft Edge")


def test_flipbook_and_pen_are_in_the_tool_list(tmp_path):
    from pathlib import Path
    tools = Path(__file__).resolve().parent.parent / "sample_tools"
    flip = (tools / "animate.html").read_text("utf-8")
    assert "CW.ready(MANIFEST" in flip and "makeGif" in flip and "MediaRecorder" in flip
    from app.hostapps import SPECS
    assert SPECS["pen"].tool_id == "sample-pen" and (tools / "pen.html").exists()
    assert not SPECS["pen"].wanted.search("design a pen holder")  # talking about pens doesn't open the app


def test_leaving_an_app_pauses_it_then_closes_it():
    from app import hostapps
    assert hostapps.LEAVE_SECONDS < hostapps.CLOSE_SECONDS <= 120


def test_one_person_isnt_split_into_several_and_two_stay_two():
    import numpy as np
    from app.voiceprint import People
    rng = np.random.default_rng(1)
    a, b = rng.normal(size=192), rng.normal(size=192)
    near = lambda v: (v + rng.normal(scale=0.9, size=192)).tolist()  # the same voice, noisier, like short phrases
    people = People([])
    seen = [people.who(near(a), 2.0) for _ in range(6)] + [people.who(near(b), 2.0) for _ in range(4)]
    mapping = people.merge()
    assert len({mapping[n] for n in seen}) == 2
