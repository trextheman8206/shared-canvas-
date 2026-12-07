import asyncio
import io
import zipfile
from unittest.mock import AsyncMock

import httpx
import pytest

from app.code_project import CodeHistory, compare_project, source_zip
from app.state import Workspace


def _workspace(store):
    ws = Workspace()
    ws.code_history = store
    ws.load_tool({"id": "sample-code", "builtin": True})
    ws.adopt({}, {"code": "<h1>Before</h1>", "language": "html",
                  "assets": {"logo": {"code": "old asset", "status": "checking"}}})
    return ws


def test_ai_checkpoints_before_every_source_edit_and_ignores_status_only(tmp_path):
    store = CodeHistory(tmp_path / "history.sqlite3")
    ws = _workspace(store)
    ws.apply({"assets": {"logo": {"code": "old asset", "status": "ok"}}}, "ai")
    assert store.list(None) == []
    ws.apply({"code": "<h1>Broken</h1>", "assets": {"logo": {"code": "new asset"}}}, "ai")
    reopened = CodeHistory(tmp_path / "history.sqlite3")
    entry, = reopened.list(None)
    old = reopened.read(None, entry["id"])
    assert old["assets"]["logo"]["code"] == "old asset"
    assert old["code"] == "<h1>Before</h1>"
    assert reopened.read("other user", entry["id"]) is None
    diff = compare_project(old, ws.state)
    assert "-old asset" in diff and "+new asset" in diff
    assert "-<h1>Before</h1>" in diff and "+<h1>Broken</h1>" in diff


def test_restore_checkpoints_the_replaced_version(tmp_path, monkeypatch):
    from app import main
    store = CodeHistory(tmp_path / "history.sqlite3")
    ws = _workspace(store)
    ws.apply({"code": "<h1>Broken</h1>"}, "action")
    entry, = store.list(None)
    monkeypatch.setattr(main, "workspace", ws)
    monkeypatch.setattr(main, "code_history", store)
    monkeypatch.setattr(main, "tell", AsyncMock())
    sent = AsyncMock()
    monkeypatch.setattr(main.hub, "send", sent)
    asyncio.run(main._code_history_request({"op": "restore", "input": {"id": entry["id"]}}, None, "c"))
    assert ws.state["code"] == "<h1>Before</h1>"
    assert store.read(None, store.list(None)[0]["id"])["code"] == "<h1>Broken</h1>"
    assert sent.call_args.args[1]["args"]["notice"].startswith("Version restored")


def test_zip_keeps_bundle_and_separate_source_files():
    with zipfile.ZipFile(io.BytesIO(source_zip("raw", "html", "<b>bundled</b>", {"logo": "sprite"}))) as z:
        assert z.testzip() is None
        assert z.read("index.html") == b"<b>bundled</b>"
        assert z.read("src/main.html") == b"raw" and z.read("src/assets/logo.js") == b"sprite"
    with pytest.raises(ValueError, match="invalid asset"):
        source_zip("", "html", "", {"../secret": "content"})


def test_windows_app_export_routes_serve_real_formats(monkeypatch):
    from app import main, signin
    from app.code_native_export import _sdk_parts, NativeExportError
    from os import name as os_name
    monkeypatch.setattr(signin, "REQUIRED", False)
    html = "<!doctype html><title>Export fixture</title><h1>Fixture only</h1>"

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as client:
            async def build(target):
                response = await client.post("/api/code/export", json={
                    "target": target, "main": html, "html": html, "title": "Fixture", "language": "html"})
                assert response.status_code == 200, response.text
                assert response.headers["Content-Disposition"] == f'attachment; filename="Fixture.{target}"'
                return response.content
            assert (await build("zip")).startswith(b"PK")
            if os_name == "nt":
                assert (await build("exe")).startswith(b"MZ")
            try:
                _sdk_parts()
            except NativeExportError:
                return
            with zipfile.ZipFile(io.BytesIO(await build("apk"))) as z:
                assert z.read("assets/index.html").decode() == html
            invalid = await client.post("/api/code/export", json={"target": "apk", "language": "python"})
            assert invalid.status_code == 400
    asyncio.run(check())

