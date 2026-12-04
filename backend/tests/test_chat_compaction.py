import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent import Agent
from app.chats import ChatStore
from app.commands import Commands
from app.gateway.base import Completion, estimate_tokens
from app.me import visible_messages


def setup_chat(tmp_path, actor=None):
    chats = ChatStore(tmp_path)
    book = chats.book(actor)
    chat_id = book.index["active"]
    originals = [{"role": "user" if i % 2 == 0 else "assistant",
                  "content": f"Message {i}. " + ("Approved setting. " * 90 if i < 6 else "Recent words.")}
                 for i in range(10)]
    book.messages(chat_id).extend(originals)
    book.save(chat_id)
    agent = SimpleNamespace(busy=False, user_busy=lambda _: False, _context=Agent._context, _telemetry=AsyncMock())
    gateway = SimpleNamespace(complete=AsyncMock(return_value=Completion(content="Birch is the approved project.")))
    commands = Commands(SimpleNamespace(chats=chats, agent=agent, gateway=gateway, tell=AsyncMock()))
    return commands, book, chat_id, originals


@pytest.mark.parametrize("actor", [None, "b" * 32])
def test_compaction_keeps_the_transcript_and_reduces_future_model_context(tmp_path, actor):
    commands, book, chat_id, originals = setup_chat(tmp_path, actor)
    info = asyncio.run(commands.compact_context(actor, chat_id))
    reopened = ChatStore(tmp_path).book(actor)
    saved = reopened.messages(chat_id)
    assert visible_messages(saved) == originals
    assert reopened.compaction(chat_id) == info
    assert info["kept"] == 4
    assert commands.ctx.gateway.complete.await_count == int(actor is None)
    prompt = Agent._context(saved)
    assert len(prompt) == 5 and prompt[-4:] == originals[-4:]
    assert prompt[0]["content"].startswith("[Background from earlier in this chat]")
    assert sum(estimate_tokens(m["content"]) for m in originals) - sum(
        estimate_tokens(m["content"]) for m in prompt
    ) == info["tokens_saved"] > 0
    assert reopened.text_of(chat_id) == book.text_of(chat_id)
    assert "Background from earlier" not in reopened.text_of(chat_id)


def test_compaction_discards_a_summary_if_the_chat_changes_during_the_request(tmp_path):
    commands, book, chat_id, originals = setup_chat(tmp_path)

    async def completion(*_):
        book.messages(chat_id).append({"role": "user", "content": "A new message arrived."})
        return Completion(content="Summary of the earlier messages.")

    commands.ctx.gateway.complete.side_effect = completion
    with pytest.raises(ValueError, match="changed during compaction"):
        asyncio.run(commands.compact_context(None, chat_id))
    assert book.compaction(chat_id) is None
    assert book.messages(chat_id)[:-1] == originals
    assert book.messages(chat_id)[-1]["content"] == "A new message arrived."


def test_subchat_snapshots_context_and_survives_its_parent(tmp_path):
    book = ChatStore(tmp_path).book(None)
    folder = book.add_folder("Ideas")
    parent = book.new("Parent", folder["id"], private=True)
    book.messages().append({"role": "user", "content": "The main idea is a garden."})
    book.save(parent["id"])
    child = book.new("Herbs", parent=parent["id"])
    book.messages().append({"role": "user", "content": "Which herbs can grow in shade?"})
    book.save(child["id"])

    restored = ChatStore(tmp_path).book(None)
    assert restored.get(child["id"])["parent"] == parent["id"]
    assert restored.get(child["id"])["folder"] == folder["id"]
    assert restored.get(child["id"])["private"]
    assert restored.messages(child["id"])[0] == restored.messages(parent["id"])[0]
    assert len(restored.messages(parent["id"])) == 1
    assert restored.search("Herbs") == []
    restored.delete(parent["id"])
    assert "parent" not in restored.get(child["id"])
    assert len(restored.messages(child["id"])) == 2
