"""The voice keys and Voice Notes, without a microphone or a real keyboard."""
from datetime import datetime

import numpy as np
import pytest

from app import speech
from app.voice_keys import fix_name, tidy
from app.voice_notes import NoteStore, NoteTaker, Phrases, dates_in, label_of
from app.voiceprint import RATE, People, similar

TODAY = datetime(2026, 11, 12, 15, 0)


@pytest.fixture()
def store(tmp_path):
    return NoteStore(tmp_path)


def at(day, hour=14):
    return datetime(2026, 11, day, hour).timestamp()


@pytest.fixture()
def filled(store):
    note = store.create("Business chat")
    for t, who, text in [(at(7), "you", "So when do we launch the store?"), (at(7, 15), "person1", "Launch on the 20th, and send me the invoice on Friday."), (at(7, 16), "you", "Okay, sounds good."),
                         (at(9), "person1", "My dog ate my homework."), (at(11), "person2", "The price should be ten dollars.")]:
        store.add_line(note["id"], t, who, text, "speakers", [{"n": 1}, {"n": 2}])
    return store, note["id"]


def test_dates_people_ask_about():
    assert dates_in("what did he say on the 7th?", TODAY)[0].isoformat() == "2026-11-07"
    assert dates_in("yesterday", TODAY)[0].isoformat() == "2026-11-11"
    assert dates_in("what about November 3rd", TODAY)[0].isoformat() == "2026-11-03"
    assert dates_in("on the 20th", TODAY)[0].isoformat() == "2026-10-20"  # it hasn't happened this month yet
    assert dates_in("December 25", TODAY)[0].isoformat() == "2025-12-25"
    assert dates_in("last monday", TODAY)[0].isoformat() == "2026-11-09"
    assert dates_in("what did we decide", TODAY) == []
    assert dates_in("you may 3 times", TODAY)  # a real month word next to a number still reads as a date


def test_a_day_alone_brings_back_what_was_said_that_day(filled):
    store, _ = filled
    found = store.find("what did my friend say on the 7th?", today=TODAY)
    assert [l["text"] for l in found["lines"]] == ["Launch on the 20th, and send me the invoice on Friday."]  # the friend's, not mine


def test_more_detail_narrows_it_down(filled):
    store, _ = filled
    found = store.find("what did they say about the invoice?", today=TODAY)
    assert any("invoice" in l["text"] for l in found["lines"]) and not any("dog" in l["text"] for l in found["lines"])


def test_asking_what_i_said(filled):
    store, _ = filled
    found = store.find("what did i say on the 7th", today=TODAY)
    assert found["lines"] and all(l["label"] == "You" for l in found["lines"])


def test_a_named_person(filled):
    store, nid = filled
    store.name_person(nid, "person2", "Sam")
    found = store.find("what did Sam say about the price", today=TODAY)
    assert found["lines"] and all(l["label"] == "Sam" for l in found["lines"]) and "ten dollars" in found["lines"][0]["text"]
    assert store.view(nid)["people"][0]["label"] == "You"


def test_no_day_and_nothing_specific_gets_the_latest(filled):
    store, _ = filled
    found = store.find("what did someone else say?", today=TODAY)
    assert found["lines"] and all(l["label"] != "You" for l in found["lines"]) and "ten dollars" in found["lines"][-1]["text"]


def test_nothing_found_is_nothing(filled):
    store, _ = filled
    assert store.find("anything about giraffes", today=TODAY)["lines"] == []


def test_labels():
    assert label_of("you", {}) == "You" and label_of("person1", {}, 1) == "Person 1" and label_of("person2", {}, 2) == "Person 2" and label_of("person1", {"person1": "Sam"}, 2) == "Sam"


def test_notes_can_be_listed_renamed_and_deleted(store):
    one, two = store.create("One"), store.create()
    assert two["name"].startswith("Notes ") and {n["id"] for n in store.listing()} == {one["id"], two["id"]}
    store.rename(one["id"], "Renamed")
    assert store.meta(one["id"])["name"] == "Renamed"
    store.delete(two["id"])
    assert [n["id"] for n in store.listing()] == [one["id"]]


@pytest.mark.parametrize("bad", ["../../secret", "..", "nothex", "", "a" * 12 + "/.."])
def test_a_note_id_cant_leave_its_folder(store, bad):
    with pytest.raises(KeyError):
        store.meta(bad)
    with pytest.raises(KeyError):
        store.delete(bad)


def tone(seconds, level=0.1):
    return (np.sin(np.arange(int(RATE * seconds)) * 0.1) * level).astype(np.float32)


def test_phrases_are_cut_at_pauses():
    cutter = Phrases()
    got = []
    sound = [np.zeros(int(RATE * 0.1), dtype=np.float32)] * 10 + [tone(0.1)] * 15 + [np.zeros(int(RATE * 0.1), dtype=np.float32)] * 12
    for i, block in enumerate(sound):
        if found := cutter.feed(block, 100 + i * 0.1):
            got.append(found)
    assert len(got) == 1 and 1.5 < got[0][1].size / RATE < 3.5 and got[0][0] < 102


def test_a_click_isnt_a_phrase():
    cutter = Phrases()
    assert all(cutter.feed(b, 1.0) is None for b in [tone(0.1), tone(0.1)] + [np.zeros(int(RATE * 0.1), dtype=np.float32)] * 12)


def test_people_are_told_apart():
    people = People()
    a, b = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]
    assert [people.who(a), people.who(b), people.who(a), people.who(None), people.who([0.99, 0.05, 0])] == [1, 2, 1, 1, 1]
    assert similar(a, a) > 0.99 and similar(a, b) < 0.01


class FakeHearing:
    mine = [1.0]

    def __init__(self, me):
        self.me = me

    def clean(self, samples):
        return samples

    def print_of(self, samples):
        return [1.0, 0.0]

    def is_me(self, samples):
        return self.me


def writer(store, monkeypatch, me, words="hello there"):
    monkeypatch.setattr(speech, "transcribe_parts", lambda samples, hint="", careful=False: [(0.0, 1.0, words)])
    taker = NoteTaker(store, FakeHearing(me))
    taker.note_id = store.create()["id"]
    taker._people = People()
    return taker


def test_who_said_what(store, monkeypatch):
    taker = writer(store, monkeypatch, True)
    taker.write_down("mic", 1000.0, tone(1))
    taker.write_down("speakers", 1100.0, tone(1))
    taker.hearing.me = False
    taker.write_down("mic", 1200.0, tone(1))
    assert [l["who"] for l in store.lines(taker.note_id)] == ["you", "person1", "person1"]


def test_the_mic_hearing_the_speakers_isnt_written_twice(store, monkeypatch):
    taker = writer(store, monkeypatch, True)
    taker.write_down("speakers", 1000.0, tone(1))
    taker.write_down("mic", 1002.0, tone(1))
    assert len(store.lines(taker.note_id)) == 1
    taker.write_down("mic", 1100.0, tone(1))  # long after: that's you saying the same words
    assert len(store.lines(taker.note_id)) == 2


@pytest.mark.parametrize("said,stops", [("Wait, Nova, can you please stop real quick?", True), ("Nova, stop.", True), ("Hey Pixel, stop that", True), ("stop", True), ("Hold on, Ledger, stop what you're doing", True), ("Could you stop for a sec", True),
                                         ("Nova, stop the music on Spotify", False), ("Pixel, make a stop sign in Blender", False), ("Don't stop", False)])
def test_stopping_an_agent_by_voice(said, stops):
    from app.main import _is_stop
    assert _is_stop(said) == stops


@pytest.mark.parametrize("said,name,rest", [("Hey Nova, can you please open Blender", "Nova", "can you please open Blender"), ("Wait, Ledger, sort my files", "Ledger", "sort my files"), ("Pixel make a cup", "Pixel", "make a cup"), ("I told Nova yesterday", None, "I told Nova yesterday")])
def test_talking_to_an_agent_by_name(said, name, rest):
    from app.profiles import DEFAULT_AGENTS, addressed_agent
    agent, what = addressed_agent(said, DEFAULT_AGENTS)
    assert (agent["name"] if agent else None) == name and what == rest


def test_voice_notes_is_never_someone_elses(tmp_path):
    from pathlib import Path
    from app.chats import PHONE_HOST
    from app.tools import ToolRegistry
    registry = ToolRegistry(tmp_path / "tools", Path(__file__).resolve().parent.parent / "sample_tools")
    registry.granted = {"sample-voice_notes"}
    assert "sample-voice_notes" in {t["id"] for t in registry.list()} and "sample-voice_notes" in {t["id"] for t in registry.list(PHONE_HOST)}
    assert "sample-voice_notes" not in {t["id"] for t in registry.list("a" * 32)}


def test_if_none_of_it_seems_like_you_it_still_goes(monkeypatch, tmp_path):
    from app.voice_keys import VoiceKeys
    monkeypatch.setattr(speech, "transcribe_parts", lambda samples, hint="", careful=False: [(0.0, 1.0, "open blender"), (1.0, 2.0, "feed the dog")])
    hearing = FakeHearing(False)
    keys = VoiceKeys(hearing, None, None, None, None, lambda: ["Nova"], lambda name: True)
    assert keys.what_i_said(tone(2)) == "open blender feed the dog"
    answers = iter([True, False])
    hearing.is_me = lambda samples: next(answers)
    assert keys.what_i_said(tone(2)) == "open blender"  # my words kept, someone else's dropped


def test_dictation_drops_the_ums():
    assert tidy("um so I think uh we should go") == "So I think we should go"
    assert tidy("the umbrella is here") == "The umbrella is here"


def test_nearly_right_names_are_put_right():
    names = ["Nova", "Ledger", "Pixel"]
    assert fix_name("Hey Noba, open Blender", names) == "Hey Nova, open Blender"
    assert fix_name("Wait, Nova, stop", names) == "Wait, Nova, stop"
    assert fix_name("Open the ledger please", names) == "Open the ledger please"
    assert fix_name("Noah, do this", names) == "Nova, do this"


# -- the keys, with pretend key presses ---------------------------------------------------------------
@pytest.fixture()
def keys(monkeypatch):
    import app.voice_helper as helper
    told, tapped, down = [], [], {helper.VK_LCONTROL}
    monkeypatch.setattr(helper, "held", lambda vk: vk in down)
    monkeypatch.setattr(helper, "tell", lambda **m: told.append(m))
    k = helper.Keys()
    monkeypatch.setattr(k, "_tap", tapped.append)

    class Timer:
        def __init__(self, seconds, work, args):
            self.work, self.args, self.cancelled, self.daemon = work, args, False, True

        def start(self):
            k.fire = lambda: None if self.cancelled else self.work(*self.args)

        def cancel(self):
            self.cancelled = True
    monkeypatch.setattr(helper.threading, "Timer", Timer)
    return k, told, tapped, down, helper


def test_ctrl_v_passes_through_as_native_paste(keys):
    k, told, tapped, _, helper = keys
    assert k._handle(0x56, True) is False and k._handle(0x56, False) is False
    assert not tapped and not told


def test_holding_starts_and_letting_go_ends(keys):
    k, told, tapped, _, _ = keys
    k._handle(0x43, True)
    k.fire()
    assert k._handle(0x43, True) is True  # key repeat is swallowed
    k._handle(0x43, False)
    assert [t["event"] for t in told] == ["start", "end"] and told[0]["kind"] == "type" and not tapped


def test_each_key_does_its_own_thing(keys):
    k, told, _, _, _ = keys
    for vk in (0x43, 0x4E):
        k._handle(vk, True)
        k.fire()
        k._handle(vk, False)
    assert [t.get("kind") for t in told if t["event"] == "start"] == ["type", "notes"]


def test_letting_go_of_ctrl_first_ends_it_too(keys):
    k, told, _, down, helper = keys
    k._handle(0x43, True)
    k.fire()
    down.clear()
    k._handle(helper.VK_LCONTROL, False)
    assert k._handle(0x43, False) is True
    assert [t["event"] for t in told] == ["start", "end"]


def test_other_keys_and_combos_are_left_alone(keys):
    k, told, _, down, helper = keys
    assert k._handle(0x41, True) is False  # Ctrl+A
    down.add(helper.VK_SHIFT)
    assert k._handle(0x56, True) is False  # Ctrl+Shift+V
    down.clear()
    assert k._handle(0x56, True) is False  # V on its own
    assert not told


# -- deleting a dataset after training ------------------------------------------------------------------
@pytest.mark.parametrize("drop,fails,kept", [(True, False, False), (False, False, True), (True, True, True)])
def test_a_dataset_only_goes_after_training_worked_and_if_you_said_so(tmp_path, drop, fails, kept):
    import asyncio
    from app.training import Trainer
    trainer = Trainer.__new__(Trainer)
    trainer.root = tmp_path
    trainer.job, trainer.models_changed, trainer.process = {}, None, None

    async def tell(_):
        return None

    async def nothing(*a, **k):
        return None

    async def work(*a, **k):
        if fails:
            raise RuntimeError("it broke")
    trainer.notify = tell
    trainer.ensure_ready = trainer.free_memory = trainer._convert = nothing
    trainer._work = work
    data = tmp_path / "datasets" / "mine.jsonl"
    data.parent.mkdir()
    data.write_text('{"text": "hi"}', "utf-8")
    asyncio.run(trainer._train("base", data, "out", 10, 1e-4, "Q4_K_M", drop))
    assert data.exists() == kept
    assert trainer.job["state"] == ("error" if fails else "done")
    assert ("deleted" in trainer.job["note"]) == (drop and not fails)


# -- making datasets and uploading them -----------------------------------------------------------------
@pytest.fixture()
def maker(tmp_path):
    from app.training import Trainer
    trainer = Trainer.__new__(Trainer)
    trainer.root, trainer.models_dir = tmp_path, tmp_path / "models"
    return trainer


def test_making_a_text_dataset(maker):
    from app.training import TrainingError
    made = maker.make_dataset("blender help!", "Blender tool", "text")
    assert made["mine"] and made["for"] == "Blender tool" and made["rows"] == 0 and made["path"] == "blender-help.jsonl"
    with pytest.raises(TrainingError):
        maker.make_dataset("blender help!")
    maker.add_text_row(made["path"], "How do I add a cube?", "Press Shift+A.")
    assert maker.dataset_rows(made["path"])[0]["answer"] == "Press Shift+A."
    with pytest.raises(TrainingError):
        maker.add_text_row(made["path"], "only one box", "")
    maker.remove_row(made["path"], 0)
    assert maker.dataset_rows(made["path"]) == []


def test_what_it_writes_is_what_training_reads(maker):
    from app.train_worker import to_chat
    made = maker.make_dataset("x")
    maker.add_text_row(made["path"], "Hi", "Hello")
    import json as j
    row = j.loads((maker.root / "datasets" / made["path"]).read_text("utf-8"))
    assert to_chat(row) == [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]


@pytest.mark.parametrize("kind,word,name", [("image", "image", "a.png"), ("voice", "audio", "a.wav"), ("video", "video", "a.mp4")])
def test_making_a_dataset_of_files(maker, kind, word, name):
    from app.training import TrainingError
    made = maker.make_dataset(f"mine-{kind}", "", kind)
    assert made["kinds"] == [word]  # so From scratch offers it for that kind before it has any rows
    maker.add_media_row(made["path"], name, b"data", "a thing")
    described = maker.local_datasets()[0]
    assert word in described["kinds"] and described["rows"] == 1
    for bad, words in (("a.exe", "a thing"), (name, "")):
        with pytest.raises(TrainingError):
            maker.add_media_row(made["path"], bad, b"data", words)
    stored = next((maker.root / "datasets" / f"mine-{kind}_files").iterdir())
    maker.remove_row(made["path"], 0)
    assert not stored.exists()


def test_a_file_cant_be_written_outside_its_folder(maker):
    made = maker.make_dataset("pics", "", "image")
    maker.add_media_row(made["path"], "../../evil.png", b"data", "words")
    assert all(p.parent.name == "pics_files" for p in (maker.root / "datasets" / "pics_files").iterdir())
    assert not (maker.root / "evil.png").exists()


def test_importing_keeps_only_what_can_be_trained_on(maker):
    from app.training import TrainingError
    made = maker.make_dataset("x")
    assert maker.import_rows(made["path"], "a.csv", b"question,answer\nHi,Hello\n") == 1
    assert maker.import_rows(made["path"], "a.jsonl", b'{"prompt": "a", "response": "b"}\n{"nothing": 1}\nnot json\n') == 2
    with pytest.raises(TrainingError):
        maker.import_rows(made["path"], "a.jsonl", b'{"nothing": 1}\n')
    with pytest.raises(TrainingError):
        maker.import_rows(made["path"], "a.exe", b"")


def test_a_downloaded_dataset_cant_be_changed_or_uploaded(maker):
    from app.training import TrainingError
    folder = maker.root / "datasets"
    folder.mkdir()
    (folder / "theirs.jsonl").write_text("{}", "utf-8")
    with pytest.raises(TrainingError):
        maker.add_text_row("theirs.jsonl", "a", "b")
    with pytest.raises(TrainingError):
        maker.add_text_row("../../secret.jsonl", "a", "b")


class FakeHub:
    def __init__(self):
        self.calls, self.seen = [], {}

    def whoami(self):
        return {"name": "me"}

    def create_repo(self, **k):
        self.calls.append(("create", k))

    def upload_folder(self, **k):
        self.calls.append(("folder", k))
        from pathlib import Path as P
        self.seen = {str(p.relative_to(k["folder_path"])).replace("\\", "/"): p.read_bytes() for p in P(k["folder_path"]).rglob("*") if p.is_file()}

    def upload_file(self, **k):
        self.calls.append(("file", k))


def upload(monkeypatch, source, kind="dataset", **options):
    import asyncio
    from app.publish import Publisher
    hub = FakeHub()
    monkeypatch.setenv("HF_TOKEN", "hf_secret")
    publisher = Publisher(lambda token: hub)

    async def go():
        publisher.start(kind, "thing", "my-thing", options.get("private", True), source, options.get("checked", False))
        await publisher.task
    asyncio.run(go())
    return publisher, hub


def test_upload_is_private_when_asked_and_has_no_paths_from_this_computer(maker, monkeypatch):
    import json as j
    made = maker.make_dataset("pics", "", "image")
    maker.add_media_row(made["path"], "a.png", b"picture", "a cat")
    publisher, hub = upload(monkeypatch, maker.root / "datasets" / made["path"])
    assert publisher.job["state"] == "done" and publisher.job["url"] == "https://huggingface.co/datasets/me/my-thing" and "privately" in publisher.job["note"]
    assert hub.calls[0][1]["private"] is True and hub.calls[0][1]["repo_type"] == "dataset" and hub.calls[0][1]["repo_id"] == "me/my-thing"
    row = j.loads(hub.seen["data.jsonl"])
    assert row["image"].startswith("files/") and hub.seen[row["image"]] == b"picture" and str(maker.root) not in hub.seen["data.jsonl"].decode() and "README.md" in hub.seen


@pytest.mark.parametrize("words", ["my password: hunter2", "4242 4242 4242 4242", "sk-abcdefghijklmnopqrstuvwx"])
def test_something_private_stops_the_upload_until_youve_checked(maker, monkeypatch, words):
    import asyncio
    from app.publish import Publisher
    made = maker.make_dataset("x")
    maker.add_text_row(made["path"], "what's it?", words)
    monkeypatch.setenv("HF_TOKEN", "hf_secret")
    path = maker.root / "datasets" / made["path"]

    async def refused():
        Publisher(lambda t: FakeHub()).start("dataset", "x", "x", True, path)
    with pytest.raises(ValueError, match="row 1"):
        asyncio.run(refused())
    assert upload(monkeypatch, path, checked=True)[0].job["state"] == "done"


def test_upload_needs_a_key_and_a_proper_name(tmp_path, monkeypatch):
    import asyncio
    from app.publish import Publisher
    source = tmp_path / "a.gguf"
    source.write_bytes(b"x")

    async def attempt(repo):
        Publisher(lambda t: FakeHub()).start("text", "a", repo, True, source)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    with pytest.raises(ValueError, match="key"):
        asyncio.run(attempt("good"))
    monkeypatch.setenv("HF_TOKEN", "hf_secret")
    for bad in ("../evil", "a/b", "", "x" * 200):
        with pytest.raises(ValueError):
            asyncio.run(attempt(bad))


def test_the_key_never_shows_in_an_error(monkeypatch):
    from app.publish import Publisher
    monkeypatch.setenv("HF_TOKEN", "hf_secret")
    assert "hf_secret" not in Publisher.explain(RuntimeError("bad request with hf_secret in it"))


def test_adding_rows_through_the_real_routes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app import studio
    from app.publish import Publisher
    from app.training import Trainer, TrainingError
    trainer = Trainer.__new__(Trainer)
    trainer.root, trainer.models_dir, trainer.job, trainer.dataset_note = tmp_path, tmp_path / "models", {}, ""

    async def write_text(messages):
        return 'Here you go\n{"ask": "one", "answer": "two"}\nnot json\n{"ask": "", "answer": "x"}'
    app = FastAPI()
    app.include_router(studio.build_router(SimpleNamespace(shop=SimpleNamespace(), trainer=trainer, downloads=None, library=None, media=None, TrainingError=TrainingError, setup_gb=1, publisher=Publisher(), write_text=write_text)))
    client = TestClient(app)
    made = client.post("/api/studio/dataset_make", json={"name": "words"}).json()
    assert client.post("/api/studio/dataset_row", data={"name": made["path"], "ask": "a", "answer": "b"}).json() == {"rows": 1}
    assert client.post("/api/studio/dataset_row", data={"name": made["path"], "import": "1"}, files={"file": ("x.csv", b"question,answer\nq,r\n")}).json() == {"rows": 2}
    assert client.post("/api/studio/dataset_ai", json={"name": made["path"], "about": "cats"}).json() == {"added": 1}
    assert len(client.get("/api/studio/dataset_rows", params={"name": made["path"]}).json()) == 3
    assert client.delete("/api/studio/dataset_row", params={"name": made["path"], "index": 0}).status_code == 200
    pics = client.post("/api/studio/dataset_make", json={"name": "pics", "kind": "image"}).json()
    assert client.post("/api/studio/dataset_row", data={"name": pics["path"], "words": "a cat"}, files={"file": ("a.png", b"png")}).json() == {"rows": 1}
    assert client.post("/api/studio/dataset_row", data={"name": pics["path"], "words": "a cat"}, files={"file": ("a.exe", b"x")}).status_code == 400
    assert client.post("/api/studio/publish", json={"kind": "image", "id": "their-model", "repo": "x"}).status_code == 400  # only what you made


# -- tapping Ctrl+C twice ---------------------------------------------------------------------------------
def tap(k, vk=0x43):
    k._handle(vk, True)
    k._handle(vk, False)


def test_two_taps_of_ctrl_c_start_talking_and_one_more_stops(keys):
    k, told, tapped, _, _ = keys
    tap(k)
    assert tapped == [0x43] and told == [{"event": "tap", "kind": "type"}]  # the first is still a normal copy
    tap(k)
    assert told[-1] == {"event": "start", "kind": "type", "hands_free": True} and tapped == [0x43]  # the second copies nothing
    assert k._handle(0x41, True) is False  # you can use other shortcuts meanwhile
    assert k._handle(0x43, True) is True and k._handle(0x43, False) is True
    assert told[-1] == {"event": "end", "kind": "type"} and tapped == [0x43] and not k.hands_free


def test_two_slow_taps_are_two_copies(keys, monkeypatch):
    k, told, tapped, _, helper = keys
    tap(k)
    k.last_tap -= helper.DOUBLE_TAP_SECONDS + 0.1
    tap(k)
    assert tapped == [0x43, 0x43] and [t["event"] for t in told] == ["tap", "tap"]


def test_escape_cancels_hands_free(keys):
    k, told, _, _, helper = keys
    tap(k), tap(k)
    assert k._handle(helper.VK_ESC, True) is True and told[-1]["event"] == "cancel" and not k.hands_free
    assert k._handle(helper.VK_ESC, True) is False  # back to being an ordinary key


def test_double_tap_is_only_ctrl_c(keys):
    k, told, tapped, _, _ = keys
    for _ in range(2):
        assert not k._handle(0x56, True) and not k._handle(0x56, False)
    assert not tapped and not told


# -- hearing while you talk ---------------------------------------------------------------------------------
def test_words_are_heard_at_each_pause_and_in_order():
    from app.voice_keys import LiveWords
    heard = []

    def hear(samples, earlier):
        heard.append(earlier)
        return [f"part{len(heard)}"], [f"part{len(heard)}"]
    live = LiveWords(hear)
    quiet = np.zeros(RATE // 10, dtype=np.float32)
    for _ in range(3):
        for block in [quiet] * 3 + [tone(0.1)] * 8 + [quiet] * 8:
            live.feed(block)
    assert live.finish() == "part1 part2 part3"
    assert heard[0] == "" and heard[2] == "part1 part2"


def test_a_very_quiet_microphone_still_gets_heard():
    from app.voice_keys import LiveWords
    live = LiveWords(lambda samples, earlier: (["soft"], ["soft"]))
    for _ in range(20):
        live.feed(tone(0.1, level=0.001))
    assert live.finish() == "soft"


def test_nothing_of_yours_keeps_it_all_but_a_mix_drops_the_others():
    from app.voice_keys import LiveWords
    quiet = np.zeros(RATE // 10, dtype=np.float32)
    answers = iter([([], ["sibling"]), (["me"], ["me"])])
    live = LiveWords(lambda samples, earlier: next(answers))
    for _ in range(2):
        for block in [tone(0.1)] * 8 + [quiet] * 8:
            live.feed(block)
    assert live.finish() == "me"
    live = LiveWords(lambda samples, earlier: ([], ["mis-heard me"]))
    for block in [tone(0.1)] * 8 + [quiet] * 8:
        live.feed(block)
    assert live.finish() == "mis-heard me"


def test_a_long_speech_isnt_cut_off():
    from app.voice_keys import LONGEST_SECONDS
    assert LONGEST_SECONDS >= 30 * 60


# -- names ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said,name", [("Hi, my name is Sam.", "Sam"), ("My name's Sam and I do sales.", "Sam"), ("You can call me Alex.", "Alex"), ("This is Maria speaking.", "Maria"), ("Hello, I'm Jordan.", "Jordan"), ("I'm Priya, by the way.", "Priya"),
                                       ("I'm tired.", ""), ("I'm going home.", ""), ("I think my name is on the list", ""), ("this is great", ""), ("I'm sorry.", ""), ("Call me later.", "") , ("I'm not sure.", "")])
def test_hearing_introductions(said, name):
    from app.voice_notes import name_in
    assert name_in(said) == name


def test_a_name_replaces_the_label_on_every_line(store, monkeypatch):
    taker = writer(store, monkeypatch, False, "Nice to meet you all.")
    taker.write_down("speakers", 1000.0, tone(1))
    monkeypatch.setattr(speech, "transcribe_parts", lambda samples, hint="", careful=False: [(0.0, 1.0, "My name is Sam.")])
    taker.write_down("speakers", 1010.0, tone(1))
    view = store.view(taker.note_id)
    assert [l["label"] for l in view["lines"]] == ["Sam", "Sam"]


def test_your_name_carries_over_to_new_notes(store, monkeypatch):
    taker = writer(store, monkeypatch, True, "My name is Sam.")
    taker.write_down("mic", 1000.0, tone(1))
    assert store.view(taker.note_id)["lines"][0]["label"] == "Sam"
    new = store.create()
    store.add_line(new["id"], 2000.0, "you", "Hello", "mic")
    assert store.view(new["id"])["lines"][0]["label"] == "Sam"


def test_a_name_you_typed_beats_one_it_heard(store, monkeypatch):
    taker = writer(store, monkeypatch, False, "My name is Bob.")
    store.add_line(taker.note_id, 999.0, "person1", "hi", "speakers")
    store.name_person(taker.note_id, "person1", "Robert")
    taker.write_down("speakers", 1000.0, tone(1))
    assert {l["label"] for l in store.view(taker.note_id)["lines"]} == {"Robert"}


def test_sixteen_voices_stay_sixteen_people():
    people = People()
    rng = np.random.default_rng(1)
    voices = [rng.normal(size=192).tolist() for _ in range(16)]
    assert [people.who(v) for v in voices] == list(range(1, 17))
    assert [people.who(v) for v in reversed(voices)] == list(range(16, 0, -1))


# -- the character ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("figure", ["hologram", "fox"])
@pytest.mark.parametrize("mode", ["idle", "walk", "climb", "jump", "held"])
def test_every_look_draws_in_every_pose_at_the_right_size(figure, mode):
    from app import hologram
    from app.holo3d import clean_look
    for size in (0.5, 1.0, 2.5):
        look = clean_look({"figure": figure, "size": size, "top": "hoodie", "bottom": "pants", "shoes": "shoes", "hat": "cap"})
        img = hologram.render({"mode": mode, "phase": 0.3, "facing": 1, "lift": 0.0, "beam": 1.0, "point": None, "tapping": False}, 1.0, look)
        assert img.size == (int(hologram.BOX_W * size), int(hologram.BOX_H * size))
        assert img.getbbox()


def test_a_bad_look_cant_get_in():
    from app.holo3d import DEFAULT_LOOK, clean_look
    look = clean_look({"figure": "<script>", "size": 900, "top_color": "red;", "hat": "crown", "extra": "x"})
    assert look["figure"] == "hologram" and look["size"] == 2.5 and look["top_color"] == DEFAULT_LOOK["top_color"] and look["hat"] == "none" and "extra" not in look
    assert clean_look("nonsense") == DEFAULT_LOOK


# -- with the app's window closed ---------------------------------------------------------------------------
def closed_keys(monkeypatch, closed=True):
    from app.voice_keys import VoiceKeys
    shown, sent = [], []
    keys = VoiceKeys(FakeHearing(True), SimpleTaker(), None, None, None, lambda: ["Nova"], lambda name: "hologram" if name == "character" else True, lambda text, s: sent.append(text), lambda: None, None, lambda: closed)
    monkeypatch.setattr(keys, "_show", lambda text, *a, **k: shown.append(text))
    monkeypatch.setattr(keys, "_send", lambda **k: sent.append(k))
    return keys, shown, sent


class SimpleTaker:
    running = False
    note_id = None


def test_a_closed_app_wont_talk_to_the_ai_or_show_a_character(monkeypatch):
    keys, shown, sent = closed_keys(monkeypatch)
    keys.begin("talk")
    assert shown == ["The app is closed"] and not keys._recording and not keys._uses_character("talk")


def test_an_open_app_uses_the_character(monkeypatch):
    keys, _, _ = closed_keys(monkeypatch, closed=False)
    assert keys._uses_character("talk") and not keys._uses_character("type")


def test_the_box_offers_open_and_quit_only_when_closed(monkeypatch):
    for closed, wanted in ((True, True), (False, False)):
        keys, _, sent = closed_keys(monkeypatch, closed)
        keys._send_buttons()
        ids = [i["id"] for i in sent[-1]["items"]]
        assert ("quit" in ids) == wanted and ("open" in ids) == wanted and "notes" in ids and "copy" in ids


def test_the_shortcut_carries_the_apps_name(tmp_path):
    import importlib.util
    from pathlib import Path as P
    spec = importlib.util.spec_from_file_location("app_shortcut", P(__file__).resolve().parents[2] / "app_shortcut.py")
    shortcut = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shortcut)
    link = tmp_path / "Test.lnk"
    shortcut.write(link, r"C:\Windows\notepad.exe", "", r"C:\Windows", r"C:\Windows\notepad.exe")
    assert link.exists() and shortcut.read_id(link) == shortcut.APP_ID


# -- remembering who's who -----------------------------------------------------------------------------------
class VoiceHearing(FakeHearing):
    def __init__(self, voice):
        super().__init__(False)
        self.voice = voice

    def print_of(self, samples):
        return self.voice


def test_a_named_voice_is_known_in_the_next_note_and_can_be_forgotten(store, monkeypatch):
    sam, other = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]
    monkeypatch.setattr(speech, "transcribe_parts", lambda samples, hint="", careful=False: [(0.0, 1.0, "My name is Sam.")])
    taker = NoteTaker(store, VoiceHearing(sam))
    taker.note_id, taker._people = store.create()["id"], People()
    taker.write_down("speakers", 1000.0, tone(1))
    monkeypatch.setattr(speech, "transcribe_parts", lambda samples, hint="", careful=False: [(0.0, 1.0, "Hello again.")])
    taker = NoteTaker(store, VoiceHearing(sam))
    taker.note_id, taker._people = store.create()["id"], People()
    taker.write_down("speakers", 2000.0, tone(1))
    assert store.view(taker.note_id)["lines"][0]["label"] == "Sam"
    taker = NoteTaker(store, VoiceHearing(other))
    taker.note_id, taker._people = store.create()["id"], People()
    taker.write_down("speakers", 3000.0, tone(1))
    assert store.view(taker.note_id)["lines"][0]["label"] == "Person 1"  # nobody who introduced themselves stays a number
    store.forget_voices()
    assert store.voice_name(sam) == "" and not store.known_voices()


# -- the character ---------------------------------------------------------------------------------------------
def test_what_the_character_can_reach():
    from app.hologram import Platform, can_reach
    ledge = Platform(100, 500, 400)
    assert can_reach(ledge, (300, 350), 100)  # just above its feet
    assert can_reach(ledge, (300, 430), 100)  # a taskbar button under its feet
    assert not can_reach(ledge, (300, 100), 100)  # far above
    assert not can_reach(ledge, (300, 700), 100)  # far below
    assert not can_reach(ledge, (1000, 400), 100)  # another part of the screen


def test_dropping_lands_on_a_surface_and_falls(monkeypatch):
    from app import hologram
    actor = hologram.Actor(x=300.0, y=100.0)
    actor.ledge = hologram.Platform(0, 1000, 800)
    actor.hold(300.0, 100.0)
    box = hologram.Platform(200, 600, 500, "Prompt box")
    actor.drop(box)
    assert actor.mode == "fall" and actor.ledge is box
    for i in range(100):
        actor.update(0.05, i * 0.05)
    assert actor.y == 500 and actor.mode == "idle" and actor.home[1] is box  # it fell, and stayed


def test_the_ai_cursor_does_it_when_the_character_cant(monkeypatch):
    from app.computer import Computer
    from app.overlay import NullOverlay
    computer = Computer.__new__(Computer)
    computer.overlay = NullOverlay()
    assert computer._character_taps(5, 5) is False


@pytest.mark.parametrize("said,wanted", [("Open YouTube on my phone", "YouTube"), ("can you please open netflix on my phone", "netflix"), ("open the camera on my android", "the camera")])
def test_opening_things_on_the_phone_from_the_laptop(said, wanted):
    from app.agent import ON_DEVICE, open_app_request
    assert ON_DEVICE.search(said)
    found = open_app_request(ON_DEVICE.sub("", said).strip(" ,.!?"))
    assert found and wanted.replace("the ", "") in found


# -- changing shortcuts ------------------------------------------------------------------------------------
def test_shortcuts_turn_into_what_windows_understands():
    from app import shortcuts
    assert shortcuts.parse("ctrl+v") == (["ctrl"], 0x56)
    assert shortcuts.parse("Ctrl+Shift+D") == (["ctrl", "shift"], 0x44)
    assert shortcuts.parse("win+alt+f5") == (["alt", "win"], 0x74)
    assert shortcuts.parse("f9") == ([], 0x78)
    assert shortcuts.parse("ctrl+;")[1] == 0xBA
    assert shortcuts.label("ctrl+shift+d") == "Ctrl + Shift + D"


@pytest.mark.parametrize("bad", ["v", "shift", "ctrl+", "ctrl+v+c", "ctrl+nonsense", "space", ""])
def test_what_cant_be_a_shortcut(bad):
    from app import shortcuts
    with pytest.raises(ValueError):
        shortcuts.parse(bad)


@pytest.mark.parametrize("change", [{"talk": "alt+f4"}, {"arrow": "win+l"}, {"type": "ctrl+v"}, {"fullscreen": "ctrl+c"}, {"talk": "alt+v", "type": "ctrl+v"}])
def test_shortcuts_that_clash_or_belong_to_windows_are_refused(change):
    from app import shortcuts
    with pytest.raises(ValueError):
        shortcuts.clean(change)


def test_a_partial_change_keeps_the_others():
    from app import shortcuts
    assert shortcuts.clean({"talk": "Ctrl+Shift+T", "junk": "x"}) == {**shortcuts.DEFAULTS, "talk": "ctrl+shift+t"}
    assert shortcuts.clean({}) == shortcuts.DEFAULTS


def test_settings_refuse_a_bad_shortcut_and_keep_a_good_one(tmp_path):
    from app import shortcuts
    from app.settings import Settings
    box = Settings(tmp_path / "s.json")
    with pytest.raises(ValueError):
        box.update({"shortcuts": {"talk": "alt+f4"}})
    assert box.get("shortcuts")["talk"] == "ctrl+v"
    box.update({"shortcuts": {"talk": "f9"}})
    assert Settings(tmp_path / "s.json").get("shortcuts") == {**shortcuts.DEFAULTS, "talk": "f9"}


def test_a_changed_shortcut_replaces_the_old_one(keys):
    k, told, tapped, down, helper = keys
    k.set_bindings([{"kind": "talk", "vk": 0x4A, "mods": ["ctrl", "shift"]}, {"kind": "type", "vk": 0x77, "mods": []}, {"kind": "notes", "vk": 0x4E, "mods": ["ctrl"]}])
    assert k._handle(0x56, True) is False  # Ctrl+V is back to being only a paste
    assert k._handle(0x4A, True) is False  # Ctrl+J isn't it: Shift's needed too
    down.add(helper.VK_SHIFT)
    assert k._handle(0x4A, True) is True
    k.fire()
    k._handle(0x4A, False)
    assert [t.get("kind") for t in told] == ["talk", "talk"]
    down.clear()
    told.clear()
    tap(k, 0x77), tap(k, 0x77)  # an F key on its own, with its double tap
    assert told[-1] == {"event": "start", "kind": "type", "hands_free": True}
    assert k._handle(0x77, True) is True and told[-1]["event"] == "end"


def test_letting_go_of_any_of_its_keys_ends_it(keys):
    k, told, _, down, helper = keys
    k.set_bindings([{"kind": "talk", "vk": 0x4A, "mods": ["alt"]}])
    down.clear(); down.add(helper.VK_MENU)
    k._handle(0x4A, True)
    k.fire()
    down.clear()
    k._handle(0xA4, False)
    assert [t["event"] for t in told] == ["start", "end"] and k._handle(0x4A, False) is True


def test_keys_step_aside_while_choosing_new_ones(keys):
    k, told, tapped, _, _ = keys
    k.paused = True
    assert k._handle(0x56, True) is False and k._handle(0x56, False) is False and not told and not tapped


def test_a_dropped_character_falls_at_once_with_nothing_found_yet():
    from app import hologram
    actor = hologram.Actor(x=300.0, y=100.0)
    actor.ledge = hologram.Platform(0, 1000, 800)
    actor.hold(300.0, 100.0)
    actor.drop(hologram.Platform(0, 1000, 800))
    actor.update(0.05, 0.05)
    assert actor.mode == "fall" and actor.y > 100  # already moving, one frame later


def test_a_surface_found_in_the_air_only_counts_if_its_still_below():
    from app.hologram import Platform, lands_sooner
    floor = Platform(0, 1000, 800)
    assert lands_sooner(100, floor, Platform(0, 500, 400))
    assert not lands_sooner(500, floor, Platform(0, 500, 400))  # it's already fallen past it
    assert not lands_sooner(100, floor, Platform(0, 500, 900))  # the floor comes first
    assert not lands_sooner(100, floor, None)


def test_looking_for_a_surface_gives_up_quickly(monkeypatch):
    import time
    import uiautomation as auto
    from app import hologram

    def slow(x, y):
        time.sleep(0.2)
        return None
    monkeypatch.setattr(auto, "ControlFromPoint", slow)
    started = time.monotonic()
    assert hologram.element_ledge(100, 100, 1000, stop_y=900, seconds=0.3) is None
    assert time.monotonic() - started < 1.0

def test_desktop_dictation_binds_only_ctrl_c_even_with_old_preferences(monkeypatch):
    keys, _, sent = closed_keys(monkeypatch)
    monkeypatch.setattr(keys, "setting", lambda name: {"shortcuts": {"type": "alt+c", "talk": "ctrl+v"}, "voice_pill": True}.get(name))
    keys.apply_keys()
    bindings = {item["kind"]: (item["vk"], item["mods"]) for item in sent[-1]["items"]}
    assert bindings == {"type": (0x43, ["ctrl"]), "notes": (0x4E, ["ctrl"])}
    keys.apply_style()
    assert next(order for order in sent if order["do"] == "style")["pill"] is False


def test_desktop_quick_copy_and_hold_dictation(monkeypatch):
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows keyboard helper")
    from app import voice_helper
    helper = voice_helper.Keys()
    events, forwarded = [], []
    monkeypatch.setattr(voice_helper, "tell", lambda **e: events.append(e))
    monkeypatch.setattr(helper, "_tap", forwarded.append)
    monkeypatch.setattr(helper, "_mods_match", lambda vk: True)
    assert not helper._handle(0x56, True)
    assert not helper._handle(0x56, False)
    helper._released_quickly(0x43)
    assert forwarded == [0x43]
    assert not any(e["event"] == "start" for e in events)
    helper.waiting = 0x43
    helper._held_long_enough(0x43)
    assert events[-1] == {"event": "start", "kind": "type"}
    assert helper._handle(0x43, False)
    assert events[-1] == {"event": "end", "kind": "type"}
