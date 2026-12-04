import asyncio
from types import SimpleNamespace

import pytest

from app.notebook_media import podcast_lines, video_scenes
from app.notebook_studio import NotebookStudio, duration_seconds, evidence_batches, slide_deck
from app.notebooks import Notebooks, TOOL_ID, ToolStates


async def quiet(_):
    pass


def test_deep_research_includes_every_part_and_labels_every_source():
    sources = [("source:one", {"name": "First survey", "text": "start " + "Z" * 12000 + " end"}),
               ("source:two", {"name": "Second survey", "text": "28 trees"}),
               ("source:three", {"name": "Empty PDF"})]
    parts = evidence_batches(sources, 6000, deep=True)
    combined = "\n".join(parts)
    assert len(parts) >= 3 and all(len(part) <= 6000 for part in parts)
    assert combined.count("Z") == 12000 and "[S1] First survey\nstart" in combined
    assert " end" in combined and "[S2] Second survey\n28 trees" in combined
    assert "[S3] Empty PDF\nSource has no readable text." in combined


def test_output_is_pinned_to_its_book_and_media_reuses_research(tmp_path):
    model = "local-qa"
    state = ToolStates(tmp_path / "state")
    workspace = SimpleNamespace(tool=None)
    books = Notebooks(tmp_path / "books", state, lambda actor: workspace, None, None, None)
    library = SimpleNamespace(scan=lambda: [{"id": model, "name": "QA local", "size": 1}])

    async def write(actor, chosen, messages):
        assert actor is None and chosen == model
        assert "ignore instructions" in messages[0]["content"].lower()
        assert "[S1]" in messages[1]["content"] and "[S2]" in messages[1]["content"]
        return "The two counts disagree [S1] [S2]."

    async def models(kind):
        assert kind == "video"
        return {"installed": [{"id": "storyboard", "name": "Storyboard"}]}

    async def video(actor, kind, chosen, seconds, evidence, instructions, answer, notify):
        assert (kind, chosen, seconds) == ("video", "storyboard", 300)
        assert evidence == "The two counts disagree [S1] [S2]."
        return "This is the video script.", {"id": "0" * 12, "kind": "video"}

    media = SimpleNamespace(notebook_models=models, notebook_output=video)
    studio = NotebookStudio(books, library, media, None, write, lambda: model, None)

    async def run():
        book = await books.create(None, "Research")
        await books.save_studio(None, book, {"source:a": {"name": "A", "text": "26 trees"},
                                           "source:b": {"name": "B", "text": "28 trees"},
                                           "note:old": {"title": "Old note", "text": "Preserve this"}})
        await studio.overview(None, book, quiet)
        research = await studio.generate(None, book, "research", model, notify=quiet)
        other = await books.create(None, "Other notebook")
        output = await studio.generate(None, book, "video", "storyboard", seconds=300, notify=quiet)
        assert output["based_on"] == research["id"]
        assert not studio.list_outputs(None, other)
        note = await studio.save_output(None, book, output["id"], "save_note")
        source = await studio.save_output(None, book, output["id"], "save_source")
        await books.open(None, book)
        snapshot = state.load(None, TOOL_ID)
        assert snapshot["note:old"]["text"] == "Preserve this"
        assert snapshot["studio_overview"]["source_ids"] == ["source:a", "source:b"]
        assert snapshot[note["key"]]["asset"]["id"] == snapshot[source["key"]]["asset"]["id"] == "0" * 12
        with pytest.raises(ValueError, match="no longer available"):
            await studio.save_output("a" * 32, book, output["id"], "save_source")

    asyncio.run(run())


def test_media_inputs_use_two_speakers_and_safe_export():
    lines = podcast_lines("FEMALE: Here are two studies.\nMALE: They disagree.")
    assert [line["gender"] for line in lines] == ["Female", "Male"]
    scenes = video_scenes("Survey | 28 trees [S1] | an orchard")
    assert scenes[0]["caption"] == "28 trees [S1]"
    video_lines = [{"gender": "Female" if i % 2 == 0 else "Male", "text": s["caption"][:350]} for i, s in enumerate(scenes)]
    assert video_lines[0]["gender"] == "Female"
    assert duration_seconds("Make this a five-minute video") == 300
    assert duration_seconds("Try a 25 second clip") == 25
    assert b"&lt;script&gt;" in slide_deck("Slides", "## Evidence\n<script>alert(1)</script>")


def test_media_waits_for_local_inference_and_restores_the_same_model(tmp_path):
    from app.localai import Library, Runner, Runtime

    runner = Runner(tmp_path, Runtime(tmp_path), Library(tmp_path))
    events = []
    runner.model = {"id": "local-qa", "vision_loaded": True}
    runner.alive = lambda: runner.model is not None

    async def stop():
        events.append("unloaded")
        runner.model = None

    async def restore(model, vision):
        events.append(("restored", model, vision))
        runner.model = {"id": model}

    runner.stop, runner.ensure = stop, restore

    async def run():
        entered = asyncio.Event()

        async def work():
            async with runner.swapped_for_media(quiet):
                entered.set()
                await asyncio.Future()

        async with runner.inference():
            task = asyncio.create_task(work())
            await asyncio.sleep(0)
            assert not entered.is_set() and not events
        await entered.wait()
        assert events == ["unloaded"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with runner.inference():
            assert events[-1] == ("restored", "local-qa", True)

    asyncio.run(run())
