"""Agent memory: each agent has its own folder of lessons and notes (text only, no screenshots or
videos); older demo folders migrate into shared/; lessons become "The user showed me how to…"
memories and training examples."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.memory import (MemoryStore, append_training_example, apply_summary, owner_of,  # noqa: E402
                        summary_request)


def test_memory():
    root = Path(tempfile.mkdtemp())
    # an old-style demo folder (with a screenshot) from before this version
    old = root / "step-ins" / "open-netflix-ab12"
    (old / "frames").mkdir(parents=True)
    (old / "frames" / "01.jpg").write_bytes(b"jpg")
    (old / "memory.json").write_text(json.dumps({"id": "open-netflix-ab12", "source": "step-ins", "title": "Open Netflix",
                                                 "steps": ["Click Netflix on the taskbar"], "frames": ["01.jpg"],
                                                 "status": "ready"}), "utf-8")
    store = MemoryStore(root)
    shared = store.list("shared")
    assert len(shared) == 1 and "frames" not in shared[0] and shared[0]["summary"].startswith("The user showed me")
    assert old.exists()  # the old folder is left alone

    nova, ledger = owner_of({"name": "Nova"}), owner_of({"name": "Ledger"})
    assert (nova, ledger, owner_of(None)) == ("nova", "ledger", "shared")
    lesson = store.create(nova, "lesson", "Find a show on Netflix", context="find Cyberpunk on Netflix",
                          raw_steps=['click Button "Search" in "Netflix"', 'type "Cyberpunk"', "press enter"])
    assert (root / "nova" / f"{lesson['id']}.json").exists()
    assert not any((root / "nova").glob("*.jpg"))  # text only

    # summarizing: the model's JSON (with the first-person summary), or a fallback
    mem = apply_summary(dict(lesson), json.dumps({"title": "Search Netflix", "summary": "The user showed me how to find a show on Netflix.",
                                                  "applies_to": "finding a title in any streaming app (e.g. Netflix)",
                                                  "steps": ["Click Search", "Type the title", "Press Enter"],
                                                  "tags": ["netflix", "search"]}))
    assert mem["summary"] == "The user showed me how to find a show on Netflix." and mem["status"] == "ready"
    store.save(mem)
    bare = apply_summary(dict(lesson, summary=""), "not json")
    assert bare["summary"] == "The user showed me how to: find Cyberpunk on Netflix." and bare["steps"] == lesson["raw_steps"]
    assert "first-person" in summary_request(lesson)[0]["content"] and "Cyberpunk" in summary_request(lesson)[1]["content"]

    # notes the agent keeps
    note = store.remember(nova, "Jamie's favourite show is Cyberpunk: Edgerunners")
    assert note["kind"] == "note" and note["status"] == "ready"
    store.remember(ledger, "Invoices go in Documents/Invoices")

    # recall: Nova sees its own lessons + notes + shared, never Ledger's
    got = store.recall("search netflix for my favourite show", nova)
    ids = [m["id"] for m in got]
    assert mem["id"] in ids and note["id"] in ids, got
    assert not any(m["owner"] == "ledger" for m in store.recall("invoices documents netflix", nova))
    assert any(m["owner"] == "shared" for m in store.recall("open netflix taskbar", nova))
    block = MemoryStore.prompt_block(got)
    assert "The user showed me how to find a show on Netflix." in block and "favourite show is Cyberpunk" in block

    # every finished lesson is also a training example
    path = append_training_example(root / "training", mem)
    example = json.loads(path.read_text("utf-8").splitlines()[-1])
    assert example["agent"] == "nova" and example["steps"] == ["Click Search", "Type the title", "Press Enter"]
    print("agent memory: all checks pass")


if __name__ == "__main__":
    test_memory()
