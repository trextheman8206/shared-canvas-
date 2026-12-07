import asyncio
import ctypes
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import appstream
from app.chats import PHONE_HOST


def test_parking_never_calls_foreground_restore(monkeypatch):
    win = Mock()
    win.GetSystemMetrics.return_value = -7680
    monkeypatch.setattr(appstream, "user", win, raising=False)
    monkeypatch.setattr(appstream, "WINDOWS", True)
    appstream.HiddenApp._hide_window(51, appstream.WS_EX_APPWINDOW)
    seq = win.method_calls
    assert [x.args[1] for x in seq if x[0] == "ShowWindow"] == [appstream.SW_HIDE, appstream.SW_SHOWNOACTIVATE]
    positions = [x.args for x in seq if x[0] == "SetWindowPos"]
    assert positions[0][2] + appstream.FRAME_WIDTH < -7680
    assert all(p[-1] & appstream.SWP_NOACTIVATE for p in positions)
    style = next(x.args[-1] for x in seq if x[0] == "SetWindowLongPtrW")
    assert style & appstream.WS_EX_NOACTIVATE and not style & appstream.WS_EX_APPWINDOW
    win.SetForegroundWindow.assert_not_called()


@pytest.mark.skipif(not hasattr(subprocess, "STARTUPINFO"), reason="Windows launch configuration")
def test_blender_starts_hidden_and_uses_offscreen_geometry(monkeypatch):
    monkeypatch.setattr(appstream, "user", Mock(GetSystemMetrics=Mock(return_value=0)))
    spawn = Mock(return_value=SimpleNamespace(pid=55))
    monkeypatch.setattr(appstream.subprocess, "Popen", spawn)
    app = appstream.BlenderApp("Blender", [r"C:\Apps\Blender\blender.exe", "scene.blend"], set())
    monkeypatch.setattr(app, "recover", lambda: False)
    app.start()
    args, kwargs = spawn.call_args
    assert args[0][1:3] == ["--window-geometry", str(appstream.OFF_SCREEN_X)]
    assert args[0][-1] == "scene.blend"
    assert kwargs["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert kwargs["startupinfo"].wShowWindow == appstream.SW_HIDE
    assert app.pid == 55


def test_blender_can_find_its_hidden_startup_window(monkeypatch):
    app = appstream.BlenderApp("Blender", ["blender"], set())
    windows = Mock(return_value=[55])
    monkeypatch.setattr(appstream, "windows_of", windows)
    monkeypatch.setattr(app, "family", lambda: {11})
    assert app._candidate_windows() == [55]
    windows.assert_called_once_with({11}, include_unshown=True)


def test_only_windows_ui_can_request_show_on_screen(monkeypatch):
    from app import main
    show, send = Mock(), AsyncMock()
    fake = SimpleNamespace(owner_of=lambda actor: actor, show_on_screen=show,
                           status=lambda owner, slug: {"installed": True})
    monkeypatch.setattr(main, "host_apps", fake)
    monkeypatch.setattr(main.hub, "send", send)

    async def check():
        await main._app_request("phone", "blender", "show", {}, PHONE_HOST)
        show.assert_not_called()
        assert send.await_args.args[1]["name"] == "app_note"
        await main._app_request("desktop", "blender", "show", {}, None)
        show.assert_called_once_with(None, "blender")
    asyncio.run(check())

