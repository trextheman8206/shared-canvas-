"""Switches for the AI's tools: only the person can change them, and the agent obeys them."""
from __future__ import annotations

import asyncio
import contextvars

import pytest
from fastapi.testclient import TestClient

from app import agent as agent_mod
from app import main, tool_switches
from app.gateway.base import ToolCall
from app.three_tools import CHECK_3D_TOOL
from app.tool_switches import GROUPS, ToolSwitches


@pytest.fixture()
def switches(tmp_path, monkeypatch):
    sw = ToolSwitches(tmp_path / "tool_switches.json")
    monkeypatch.setattr(tool_switches, "switches", sw)
    return sw


def test_everything_starts_on_and_switches_stick(switches, tmp_path):
    assert all(g["on"] for g in switches.state()) and len(switches.state()) == len(GROUPS)
    switches.set("3d", False)
    assert switches.off() == {"3d"}
    assert ToolSwitches(tmp_path / "tool_switches.json").off() == {"3d"}, "kept across restarts"
    switches.set("3d", True)
    assert switches.off() == set()
    with pytest.raises(KeyError):
        switches.set("everything", False)


def test_a_damaged_file_turns_nothing_back_on(switches):
    switches.set("web", False)
    assert switches.off() == {"web"}
    switches.path.write_text("{not json", "utf-8")
    assert switches.off() == {"web"}


@pytest.fixture()
def web(switches):
    return TestClient(main.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))


INTENT = {"X-Tool-Switch-Intent": "1"}


def test_the_person_can_switch_tools(web, switches):
    assert web.get("/api/tool-switches").json()["groups"][0]["id"] == "3d"
    out = web.post("/api/tool-switches", json={"id": "3d", "on": False}, headers=INTENT)
    assert out.status_code == 200 and switches.off() == {"3d"}
    assert next(g for g in out.json()["groups"] if g["id"] == "3d")["on"] is False


def test_the_ai_cannot(web, switches, monkeypatch):
    # The app's internal token is how the AI's helper programs (and the phone relay) talk to the app: refused.
    token = {"X-Internal-Token": "anything", **INTENT}
    assert web.post("/api/tool-switches", json={"id": "web", "on": False}, headers=token).status_code == 403
    assert web.get("/api/tool-switches", headers={"X-Internal-Token": "anything"}).status_code == 403
    # A plain request without the Settings switch's own header: refused.
    assert web.post("/api/tool-switches", json={"id": "web", "on": False}).status_code == 403
    # Another website: refused.
    assert web.post("/api/tool-switches", json={"id": "web", "on": False}, headers={"Origin": "https://evil.example", **INTENT}).status_code == 403
    # While the AI is driving the mouse and keyboard it could click the switch: refused until it stops.
    monkeypatch.setattr(type(main.agent), "busy", property(lambda self: True))
    monkeypatch.setattr(type(main.agent), "mode", property(lambda self: "auto"))
    monkeypatch.setattr(main.agent, "_turn_uses_computer", True)
    assert web.post("/api/tool-switches", json={"id": "web", "on": False}, headers=INTENT).status_code == 409
    assert switches.off() == set()


def _bare_agent(tools: list[dict]):
    a = agent_mod.Agent.__new__(agent_mod.Agent)
    a.profile = {}
    a._actor_context = contextvars.ContextVar("actor", default=None)
    a._turn_context = contextvars.ContextVar("turn", default=None)
    a._all_tools = lambda: tools
    return a


def test_the_agent_never_offers_or_runs_a_switched_off_tool(switches):
    tools = [CHECK_3D_TOOL, {"name": "web_search", "parameters": {}}, {"name": "ask_user", "parameters": {}}]
    a = _bare_agent(tools)
    assert {t["name"] for t in a._tools()} == {"check_3d", "web_search", "ask_user"}
    switches.set("3d", False)
    switches.set("web", False)
    assert {t["name"] for t in a._tools()} == {"ask_user"}, "asking the person is never switched off"
    refused, _ = asyncio.run(a._execute(ToolCall("1", "check_3d", {"code": "THREE.Scene"})))
    assert refused["ok"] is False and "switched off" in refused["error"]
