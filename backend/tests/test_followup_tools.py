import asyncio
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.agent import Agent, whiteboard_items
from app.gateway.base import Completion, ReplyStream, ToolCall, reply_stream
from app.gateway.context_usage import begin_context, finish_context
from app.hostapps import HostApps


@pytest.mark.parametrize("actor", [None, "a" * 32])
@pytest.mark.parametrize("applied", [False, True])
def test_sticky_reply_requires_state_confirmation(actor, applied):
    workspace = SimpleNamespace(manifest={"actions": {"add_sticky": {}}}, state={})
    history = []

    async def invoke(name, args):
        assert name == "add_sticky"
        assert args == {"items": ["Ideas", "Risks"]}
        if applied:
            workspace.state.update({"sticky:ideas": {"text": "Ideas"}, "sticky:risks": {"text": "Risks"}})
        return {"ids": ["sticky:ideas", "sticky:risks"]}

    open_board = AsyncMock(return_value=True)
    quiet = AsyncMock()
    agent = SimpleNamespace(
        profile={}, list_tools=lambda: [{"id": "sample-whiteboard"}],
        list_tools_for=lambda _: [{"id": "sample-whiteboard"}], canvas_for=lambda _: workspace,
        ws=workspace, open_tool=open_board, open_tool_for=open_board, invoke_action=invoke,
        invoke_for=lambda owner, name, args: invoke(name, args), _telemetry=quiet,
        _set_status=quiet, _broadcast_chat=quiet, _meta=lambda *_: {},
    )
    assert asyncio.run(Agent._add_whiteboard_stickies(agent, "Add stickies: Ideas, Risks", history, {"opts": {}}, actor))
    open_board.assert_awaited_once_with(*([actor] if actor else []), "sample-whiteboard")
    assert history[-1]["content"].startswith("Added 2 sticky notes") is applied


def test_literal_sticky_parser_leaves_other_work_to_the_model():
    assert whiteboard_items("Please add a sticky note that says Buy milk, eggs and fruit") == ["Buy milk, eggs and fruit"]
    assert whiteboard_items("Brainstorm three stickies about gardening") == []
    assert whiteboard_items("Add stickies: A, B and then switch to Kanban") == []


def test_model_sticky_creation_checks_count_before_applying_the_notes():
    model = AsyncMock(side_effect=[Completion(content='["Try a wick"]'),
                                   Completion(content='["Try a wick", "Use a drip tray"]')])
    agent = SimpleNamespace(_model=model, _context=Agent._context)
    text = "Brainstorm two ways to water herbs. Add each idea as a sticky on the Whiteboard."
    notes = asyncio.run(Agent._write_stickies(agent, text, [{"role": "user", "content": text}]))
    assert notes == ["Try a wick", "Use a drip tray"]
    assert model.await_count == 2
    assert model.await_args.args[-1] == []


def test_context_buckets_report_only_counts_and_provider_totals():
    async def run():
        stream = ReplyStream(AsyncMock())
        stream.on_context = AsyncMock()
        token = reply_stream.set(stream)
        try:
            data = await begin_context(
                [{"role": "system", "content": "private system instructions"},
                 {"role": "user", "content": "private chat", "images": [{"data": "private image"}]},
                 {"role": "assistant", "content": "", "tool_calls": [ToolCall("1", "invoke_action", {"id": "private id"})]},
                 {"role": "tool", "content": "private output"}],
                [{"name": "mcp__Godot__create_scene", "description": "private tools"}], "Bonsai", 16384, True,
            )
            await finish_context(data, 312, 40)
        finally:
            reply_stream.reset(token)
        first, last = (call.args[0] for call in stream.on_context.await_args_list)
        assert first["images"] == 1 and first["limit"] == 16384 and first["model"] == "Bonsai"
        assert first["counts"]["messages"] > 3
        assert first["counts"]["mcp"] > 0 and first["counts"]["tools"] == 0
        assert first["input"] is None
        assert last["input"] == 312 and last["generated"] == 40
        assert "private" not in str(last)

    asyncio.run(run())


def test_editor_idle_watch_cannot_freeze_an_active_agent_turn(tmp_path, monkeypatch):
    from app.blender import BlenderLink

    manager = SimpleNamespace(servers={})
    apps = HostApps(manager, BlenderLink(manager), tmp_path)
    key = ("", "blender")
    app = SimpleNamespace(running=lambda: True)
    idle = AsyncMock()
    monkeypatch.setattr(apps, "_close_when_left", idle)

    async def run():
        release_one = apps.hold_editors("", ["blender"])
        release_two = apps.hold_editors("", ["blender"])
        release_one()
        await apps._maybe_close_idle(key, app)
        idle.assert_not_awaited()
        release_two()
        await apps._maybe_close_idle(key, app)
        idle.assert_awaited_once_with(key, app)

    asyncio.run(run())


def test_only_writes_to_the_open_godot_project_request_a_rescan(tmp_path):
    from app.blender import BlenderLink

    manager = SimpleNamespace(servers={})
    apps = HostApps(manager, BlenderLink(manager), tmp_path)
    events = []
    project = tmp_path / "project"
    apps.apps[("", "godot")] = SimpleNamespace(
        command=["Godot", "--path", str(project)], application_focus=lambda state: events.append(state) or True,
    )

    async def run():
        async with apps.refresh_godot_after("", "mcp__Godot__get_project_info", {"projectPath": str(project)}):
            assert events == []
        async with apps.refresh_godot_after("", "mcp__Godot__create_scene", {"projectPath": str(tmp_path / "other")}):
            assert events == []
        async with apps.refresh_godot_after("", "mcp__Godot__create_scene", {"projectPath": str(project)}):
            assert events == [False]
        assert events == [False, True]

    asyncio.run(run())


@pytest.mark.parametrize("active", [False, True])
def test_a_phone_request_reserves_extra_model_capacity_only_when_work_overlaps(monkeypatch, active):
    from app.gateway.local import LocalProvider

    runner = SimpleNamespace(someone_else=Mock())
    monkeypatch.setattr(LocalProvider, "runner", runner)

    async def run_call(make_call, *args, **kwargs):
        return await make_call()

    agent = SimpleNamespace(
        _actor_context=ContextVar("actor", default="a" * 32),
        _turn_context=ContextVar("turn", default={}),
        gateway=SimpleNamespace(complete=AsyncMock(), one_at_a_time=lambda: True),
        gate=SimpleNamespace(active=active, run_user=run_call),
        _telemetry=AsyncMock(), _slim=lambda _: False,
    )
    asyncio.run(Agent._model(agent, "light", [], []))
    assert runner.someone_else.called is active
    agent.gateway.complete.assert_awaited_once()
