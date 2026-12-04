"""Tests for backend/app/coding_tools.py, Python/Rust verification, and Agent tool wiring."""
from __future__ import annotations

import shutil
from types import SimpleNamespace

import pytest

from app import agent, coding_tools, code_verify, improve, isolation
from app.state import Workspace


def _code_workspace(code: str = "", language: str = "html", assets: dict | None = None, active_file: str = "main") -> Workspace:
    ws = Workspace()
    ws.tool = {"id": "sample-code", "name": "Code", "builtin": True}
    ws.state = {
        "code": code,
        "language": language,
        "active_file": active_file,
        "assets": assets or {},
    }
    return ws


@pytest.mark.asyncio
async def test_inspect_read_search_and_asset_kit():
    ws = _code_workspace(
        code="<!doctype html><html><body><script>\nfunction heroMove() { return 1; }\n</script></body></html>",
        assets={
            "knight": {
                "kind": "character",
                "mode": "3d",
                "status": "verified",
                "meshes": 42,
                "score": 100,
                "code": 'window.ASSETS = window.ASSETS || {};\nwindow.ASSETS["knight"] = { create(THREE) { return new THREE.Group(); } };\n',
            }
        },
    )
    insp = await coding_tools.execute_coding_tool("inspect_project", {}, ws)
    assert insp["ok"] is True
    assert insp["main"]["language"] == "html"
    assert "heroMove" in insp["main"]["symbols"]
    assert insp["assets"][0]["slug"] == "knight"

    rd = await coding_tools.execute_coding_tool("read_code_lines", {"file": "assets/knight.js", "start_line": 1, "end_line": 2}, ws)
    assert rd["ok"] is True
    assert "2| " in rd["content"] and "knight" in rd["content"]

    srch = await coding_tools.execute_coding_tool("search_code", {"pattern": "heroMove|ASSETS"}, ws)
    assert srch["ok"] is True
    assert len(srch["matches"]) >= 2

    kit = await coding_tools.execute_coding_tool("list_asset_kit", {"category": "character"}, ws)
    assert kit["ok"] is True
    assert "K.sculptCuirass(THREE, steelMat, goldMat)" in kit["helpers"]["character"]


@pytest.mark.asyncio
async def test_run_python_and_patch_rollback():
    ok_res = await coding_tools.execute_coding_tool("run_python", {"code": "x = 21 * 2\nprint(x)", "tests": "assert x == 42"}, None)
    assert ok_res["ok"] is True and "42" in ok_res["stdout"]

    err_res = await coding_tools.execute_coding_tool("run_python", {"code": "a = 1\nb = 1 / 0"}, None)
    assert err_res["ok"] is False
    assert err_res["errors"][0]["line"] == 2

    ws = _code_workspace(code="def add(a, b):\n    return a + b\n", language="python")
    committed = []

    async def fake_patch(ch):
        committed.append(ch)
        return True

    bad_patch = await coding_tools.execute_coding_tool(
        "patch_code",
        {"file": "main", "changes": [{"line": 2, "replace": "    return a +"}]},
        ws,
        patch_cb=fake_patch,
    )
    assert bad_patch["ok"] is False and bad_patch.get("rolled_back") is True
    assert committed == []

    good_patch = await coding_tools.execute_coding_tool(
        "patch_code",
        {"file": "main", "changes": [{"line": 2, "replace": "    return a + b + 0"}]},
        ws,
        patch_cb=fake_patch,
    )
    assert good_patch["ok"] is True and good_patch["edited_lines"] == [2]
    assert len(committed) == 1


@pytest.mark.asyncio
async def test_check_rust_real_compiler():
    if not shutil.which("rustc"):
        pytest.skip("rustc not installed")
    good = """pub fn mul(a: i32, b: i32) -> i32 { a * b }
#[cfg(test)]
mod tests {
    #[test]
    fn works() { assert_eq!(super::mul(6, 7), 42); }
}"""
    res = await coding_tools.execute_coding_tool("check_rust", {"code": good, "mode": "test"}, None)
    assert res["ok"] is True, res
    assert "1 passed" in res["output"]

    bad = "pub fn bad() -> i32 {\n    let x: i32 = \"nope\";\n    x\n}"
    err = await coding_tools.execute_coding_tool("check_rust", {"code": bad, "mode": "check"}, None)
    assert err["ok"] is False
    assert err["errors"] and err["errors"][0]["line"] == 2


@pytest.mark.asyncio
async def test_run_js_check_and_verify_categorize():
    bad_html = "<!doctype html><html><body><script>const x = ;</script></body></html>"
    res = await coding_tools.execute_coding_tool("run_js_check", {"code": bad_html}, _code_workspace())
    assert res["ok"] is False and res["errors"]

    missing_three = "<!doctype html><html><body><script>const s = new THREE.Scene();</script></body></html>"
    res2 = await coding_tools.execute_coding_tool("run_js_check", {"code": missing_three}, _code_workspace())
    assert res2["ok"] is False and any("three.min.js" in e["message"] for e in res2["errors"])

    assert code_verify.categorize("build a knight", 'window.ASSETS["knight"] = { create(THREE){} };') == "threejs-asset"
    assert code_verify.categorize("write python", "def fib(n: int) -> int:\n    return n") == "python"
    assert code_verify.categorize("write rust", "pub struct KV { x: i32 }\nfn main() {}") == "rust"

    py_ok = code_verify.verify_python("def sq(n):\n    return n * n\nassert sq(4) == 16")
    assert py_ok["ok"] is True
    py_bad = code_verify.verify_python("assert 1 == 2")
    assert py_bad["ok"] is False


def test_isolation_and_agent_expose_coding_tools():
    assert coding_tools.CODING_TOOL_NAMES.issubset(isolation.TOOLS)
    ws = _code_workspace()
    ag = agent.Agent.__new__(agent.Agent)
    ag.ws = ws
    ag.open_tool = None
    ag.open_tool_for = None
    ag.notebook_studio = None
    ag.add_user_tool = None
    ag.user_mcp = None
    ag.host_apps = None
    ag.profile = {"computer": False}
    ag.computer_mode = "off"
    ag._turn_uses_computer = False
    ag.memories = None
    ag.ai_space = None
    ag.mcp = None
    ag.apis = None
    ag.tasks = None
    ag.media = None
    ag.voice_notes = None
    ag.terminal = None
    ag.schedule = None
    ag.gmail_actions = None
    ag.memory_graph = None
    ag.screen_memory = None
    ag.send_to_device = None
    ag.automation = None
    ag.smart_home = None
    ag.recommend = None
    ag.picture_fix = None
    ag.clipboard = None
    ag.housekeeping = None
    ag.assets = None
    ag.team = None
    ag.prefs = None
    ag.gateway = SimpleNamespace(selection={})
    ag.current_request = "write a python script and check it"
    ag._turn_purpose = "coding"
    ag._turn_context = SimpleNamespace(get=lambda: {"canvas_target": {"id": "sample-code"}})
    ag._actor_context = SimpleNamespace(get=lambda: None)
    names = {t["name"] for t in ag._all_tools()}
    assert coding_tools.CODING_TOOL_NAMES.issubset(names)

    user_names = {t["name"] for t in ag._user_tools(agent.PHONE_HOST, ws, "write rust", {"canvas_target": {"id": "sample-code"}}, [])}
    assert coding_tools.CODING_TOOL_NAMES.issubset(user_names)

    assert improve.ImprovementLoop.code_richness_score("python", "task", "def a() -> int:\n    assert True\n") >= 2
    assert improve.ImprovementLoop.code_richness_score("rust", "task", "pub struct S;\nimpl S {}\n#[test]\nfn t(){}") >= 3
