import asyncio
import contextvars
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.agent import Agent
from app.chats import PHONE_HOST
from app.gateway.base import Completion, ProviderError, ToolCall
from app.gateway.router import ModelGateway, MockProvider, plain_chat_only
from app.people import EVERYONE, People


def test_chat_only_is_per_user_and_reversible(tmp_path):
    book = People(tmp_path / "people.json")
    assert book.rule("guest-one")["chat_only"] is False
    with pytest.raises(ValueError):
        book.set_rule(EVERYONE, {"chat_only": True})
    with pytest.raises(ValueError):
        book.set_rule("guest-one", {"chat_only": "false"})
    book.set_rule("guest-one", {"chat_only": True, "helpers": 2})
    book = People(book.path)
    assert book.rule("guest-one")["chat_only"] is True
    assert book.rule("guest-other")["chat_only"] is False
    assert book.set_rule("guest-one", {"chat_only": False})["helpers"] == 2
    assert book.rule("guest-one")["chat_only"] is False


def test_chat_only_turn_never_enters_action_paths(monkeypatch, tmp_path):
    book = People(tmp_path / "people.json")
    book.set_rule("guest-one", {"chat_only": True})
    agent = Agent.__new__(Agent)
    agent.team = SimpleNamespace(people=book)
    agent._actor_context = contextvars.ContextVar("actor", default="guest-one")
    agent.prefs = None
    agent.user_tasks = {}
    agent.gateway = SimpleNamespace(classify=lambda text: "light")
    agent._start_stream = Mock()
    agent._set_status = AsyncMock()
    agent._broadcast_chat = AsyncMock()
    agent._meta = lambda provider, model: {"provider": provider, "model": model}
    agent.save_chat = Mock()
    agent._pause_active_plan = AsyncMock(side_effect=AssertionError("plan path entered"))
    agent.list_tools_for = Mock(side_effect=AssertionError("canvas tools loaded"))
    agent._load_images = Mock(side_effect=AssertionError("attachments loaded"))
    agent._prepare_canvas = AsyncMock(side_effect=AssertionError("canvas accessed"))
    monkeypatch.setattr("app.agent.list_devices", AsyncMock(side_effect=AssertionError("devices read")))
    monkeypatch.setattr("app.agent.device_act", AsyncMock(side_effect=AssertionError("device action")))
    monkeypatch.setattr("app.agent.web.run_tool", AsyncMock(side_effect=AssertionError("browser tool")))

    async def model(tier, messages, tools):
        assert plain_chat_only.get()
        assert tools == []
        assert [m["role"] for m in messages] == ["system", "user"]
        return Completion(content="I can only answer in chat.", provider="mock", model="test")

    agent._model = AsyncMock(side_effect=model)
    history = [{"role": "user", "content": "Open my phone, search this site, and use a canvas tool."}]
    asyncio.run(agent._run_user(history[-1]["content"], history, {"opts": {"reply_limit": 50}, "chat_id": "chat"}))
    agent._model.assert_awaited_once()
    agent._start_stream.assert_called_once()
    assert agent._start_stream.call_args.args[1] == 50
    assert history[-1]["content"] == "I can only answer in chat."
    assert not plain_chat_only.get()
    assert not agent._chat_only("guest-other")
    assert not agent._chat_only(None)
    assert not agent._chat_only(PHONE_HOST)
    for tool in ("my_device", "open_on_phone", "read_web", "write_code", "teamwork"):
        response = asyncio.run(agent._execute_user(ToolCall(id="old", name=tool, arguments={}), "guest-one", None))
        assert response == {"ok": False, "error": "Chat Only does not allow tools."}


def test_chat_only_gateway_does_not_start_unapproved_adapters():
    router = ModelGateway.__new__(ModelGateway)
    unapproved = Mock()
    safe = MockProvider("safe", {})
    router.providers = {"unapproved": unapproved, "safe": safe}
    router.selection = {"kind": "model", "profile": "default", "provider": "unapproved"}
    router.profiles = {"default": {"light": ["unapproved", "safe"]}}
    router._run_chain = AsyncMock()
    token = plain_chat_only.set(True)
    try:
        with pytest.raises(ProviderError, match="cannot use the selected"):
            asyncio.run(router.complete("light", [], [], AsyncMock()))
        router.selection["kind"] = "profile"
        asyncio.run(router.complete("light", [], [{"name": "bad"}], AsyncMock()))
    finally:
        plain_chat_only.reset(token)
    chain, _, _, tools, _ = router._run_chain.await_args.args
    assert chain == [("safe", safe)]
    assert tools == []
    unapproved.assert_not_called()
