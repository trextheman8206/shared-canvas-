"""The Rust harness (harness-rs/, installed in tools/sc-harness/): added to the MCP servers once, and usable through the
app's own MCP client. Skipped when it hasn't been built."""
import asyncio
import json

import pytest

from app import main
from app.mcp_client import MCPManager
from app.settings import Settings

pytestmark = pytest.mark.skipif(not main.HARNESS_EXE.exists(), reason="sc-harness isn't built (cargo build --release in harness-rs)")


def test_it_is_offered_once_and_stays_removed(tmp_path, monkeypatch):
    s = Settings(tmp_path / "settings.json")
    monkeypatch.setattr(main, "settings", s)
    monkeypatch.setattr(main, "HARNESS_WORKSPACE", tmp_path / "work")
    main._offer_rust_harness()
    server = next(x for x in s.get("mcp_servers") if x["name"] == "rust-tools")
    assert server["args"] == ["mcp", "--root", str(tmp_path / "work")] and server["when"] and "--allow-shell" not in server["args"]
    s.update({"mcp_servers": []})  # the person removes it
    main._offer_rust_harness()
    assert s.get("mcp_servers") == []
    assert json.loads((tmp_path / "settings.json").read_text("utf-8"))["rust_harness_offered"] is True


def test_its_tools_work_through_the_apps_mcp_client(tmp_path):
    (tmp_path / "plan.md").write_text("Ship on Friday\n", "utf-8")
    m = MCPManager()
    m._configure([{"name": "rust", "command": str(main.HARNESS_EXE), "args": ["mcp", "--root", str(tmp_path)], "enabled": True}])
    try:
        names = {s["name"] for s in m.tool_specs()}
        assert "mcp__rust__search" in names and "mcp__rust__shell" not in names  # commands are off unless allowed
        assert "plan.md:1:" in asyncio.run(m.call("mcp__rust__search", {"pattern": "Friday"}))
        asyncio.run(m.call("mcp__rust__write_file", {"path": "out/hello.txt", "content": "hi"}))
        assert (tmp_path / "out" / "hello.txt").read_text("utf-8") == "hi"
        with pytest.raises(RuntimeError, match="outside the workspace"):
            asyncio.run(m.call("mcp__rust__read_file", {"path": "../../escape.txt"}))
    finally:
        m.shutdown()
