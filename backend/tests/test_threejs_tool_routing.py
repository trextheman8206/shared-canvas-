import asyncio
from unittest.mock import AsyncMock, Mock

from app.agent import ToolCall, code_canvas_target
from app.hostapps import HostApps

TOOLS = [{"id": "sample-code", "name": "Code"}, {"id": "sample-blender", "name": "Blender"}]


def test_three_js_goes_to_code_even_if_blender_is_on_screen():
    for text in ("make me something 3D in three.js", "Build a WebGL mesh scene",
                 "fix that Three JS tree without using Blender", "create a 3D render in threejs"):
        assert code_canvas_target(text, "", TOOLS, None)["id"] == "sample-code"
        assert "blender" not in HostApps.wanted_by(None, text, "sample-blender")


def test_only_explicit_or_active_blender_uses_blender():
    assert "blender" not in HostApps.wanted_by(None, "make a 3D scene and mesh", "sample-code")
    assert "blender" in HostApps.wanted_by(None, "Open Blender and make a 3D scene", "sample-code")
    assert "blender" in HostApps.wanted_by(None, "fix this model", "sample-blender")
    assert "blender" not in HostApps.wanted_by(None, "make a mesh, do not open Blender", "sample-blender")
    assert code_canvas_target("Use Blender to make assets for my three.js game", "", TOOLS, None)["id"] == "sample-blender"
    assert code_canvas_target("make me something 3D", "html:sample-blender", TOOLS, None)["id"] == "sample-blender"


def test_bad_tool_calls_are_blocked_before_launch_even_with_a_plan(monkeypatch):
    from app.main import agent
    apps = Mock(open=AsyncMock(), hands=AsyncMock())
    monkeypatch.setattr(agent, "host_apps", apps)
    switch = AsyncMock()
    monkeypatch.setattr(agent, "open_tool", switch)
    good = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(agent, "_write_code", good)
    token = agent._turn_context.set({"canvas_target": TOOLS[0], "plan_active": True})
    try:
        async def run():
            for name, args in (("computer", {"action": "open_app", "name": "Blender.exe"}),
                               ("app_hands", {"app": "blender", "action": "look"}),
                               ("open_canvas_tool", {"tool": "sample-blender"}),
                               ("mcp__Blender__get_scene_info", {})):
                call = ToolCall(id="test", name=name, arguments=args)
                assert (await agent._execute(call))[0]["ok"] is False
                assert (await agent._execute_user(call, "developer-fixture", None))["ok"] is False
            assert (await agent._execute_computer({"action": "open_app", "name": "Blender"}))[0]["ok"] is False
            assert (await agent._execute(ToolCall(id="good", name="write_code", arguments={})))[0]["ok"]
        # Refusal runs before any app host, phone canvas or other physical side effect.
        asyncio.run(run())
    finally:
        agent._turn_context.reset(token)
    apps.open.assert_not_called()
    apps.hands.assert_not_called()
    switch.assert_not_called()
    good.assert_awaited_once()

