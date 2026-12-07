import asyncio
from unittest.mock import AsyncMock, Mock
from types import SimpleNamespace

from app.chats import PHONE_HOST
from app.guest_access import guest_tool_denied

GUEST = "a" * 32


def test_guest_role_blocks_host_controls_but_allows_own_device_and_web():
    assert all(guest_tool_denied(k) for k in (
        "computer", "terminal", "app_hands", "blender_code", "run_python", "check_rust", "mcp__Tool__action"
    ))
    assert not any(guest_tool_denied(k) for k in ("my_device", "web_search", "read_code", "write_code", "open_on_phone"))


def test_guest_instruction_cannot_call_windows_or_run_a_script(monkeypatch):
    from app import agent as module, main
    from app.gateway.base import ToolCall
    computer = AsyncMock()
    terminal = AsyncMock()
    coding = AsyncMock()
    monkeypatch.setattr(main.agent, "_execute_computer", computer)
    monkeypatch.setattr(main.agent, "terminal", terminal)
    monkeypatch.setattr(module, "execute_coding_tool", coding)
    async def run():
        for name, args in (("computer", {"action":"open_app","name":"YouTube"}),
                           ("terminal", {}), ("run_python", {}), ("check_rust", {}), ("app_hands", {})):
            got = await main.agent._execute_user(ToolCall(id="x",name=name,arguments=args),GUEST,None)
            assert got["ok"] is False and "owner" in got["error"]
    asyncio.run(run())
    computer.assert_not_called()
    terminal.assert_not_called()
    coding.assert_not_called()


def test_code_editor_cannot_dispatch_guest_native_checks(monkeypatch):
    from app import main
    action = Mock()
    send = AsyncMock()
    monkeypatch.setattr(main.coding_tools, "run_python_code", action)
    monkeypatch.setattr(main.coding_tools, "check_rust_code", action)
    monkeypatch.setattr(main.hub, "send", send)
    async def run():
        for lang in ("python", "rust"):
            handled = await main.built_in_tool_request({"name":"code_check","language":lang},
                {"id":"sample-code","builtin":True}, GUEST, "guest")
            assert handled and send.await_args.args[1]["args"]["ok"] is False
    asyncio.run(run())
    action.assert_not_called()


def test_guest_without_server_identity_cannot_open_desktop_socket(monkeypatch):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    import pytest
    from app import main, signin
    monkeypatch.setattr(signin, "REQUIRED", False)
    monkeypatch.setenv("CW_INTERNAL_TOKEN", "guest-isolation-test-only")
    with pytest.raises(WebSocketDisconnect) as denied:
        with TestClient(main.app).websocket_connect(f"/ws?actor_id={GUEST}"):
            pass
    assert denied.value.code == 4403


def test_only_the_receiving_client_can_complete_its_tool_action(monkeypatch):
    from app import main
    async def run():
        future = asyncio.get_running_loop().create_future()
        monkeypatch.setitem(main.pending_actions,"fixture",future)
        monkeypatch.setitem(main.pending_action_clients,"fixture","desktop")
        msg = {"type":"action_result","call_id":"fixture","ok":True,"result":{"proof":"fixture"}}
        await main.handle("guest", msg, GUEST)
        assert not future.done()
        await main.handle("desktop", msg)
        assert (await future)["proof"] == "fixture"
    asyncio.run(run())


def test_guest_can_still_control_their_own_android(monkeypatch):
    from app import agent as module, main
    from app.gateway.base import ToolCall
    act = AsyncMock(return_value={"ok":True,"app":"fixture"})
    monkeypatch.setattr(module, "device_act", act)
    monkeypatch.setattr(main.agent, "_set_status", AsyncMock())
    monkeypatch.setattr(main.agent, "_telemetry", AsyncMock())
    async def run():
        token = main.agent._turn_context.set({"my_devices":[{"id":"own-phone","name":"Own phone"}]})
        try:
            answer = await main.agent._execute_user(ToolCall(id="fixture",name="my_device",
                arguments={"action":"open_app","name":"Fixture"}), GUEST, None)
            assert answer["ok"]
            act.assert_awaited_once()
            assert act.await_args.args[:2] == ("own-phone",GUEST)
        finally:
            main.agent._turn_context.reset(token)
    asyncio.run(run())

