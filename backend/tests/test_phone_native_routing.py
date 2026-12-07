import asyncio
from unittest.mock import AsyncMock

import pytest

from app.agent import owned_android_devices, phone_open_request
from app.chats import PHONE_HOST


def test_native_request_not_confused_with_web_or_windows():
    assert phone_open_request("Can you open up Netflix on my phone?") == "Netflix"
    assert phone_open_request("go to Netflix") == "Netflix"
    assert phone_open_request("Open the Netflix website") is None
    assert phone_open_request("Open Netflix on my PC") is None


def test_action_candidates_must_be_owned_online_android_devices():
    desktop = {"id":"pc","name":"Phone Workstation","mine":True,"online":True,"info":{"os":"Windows"}}
    phone = {"id":"redmi","name":"Redmi","mine":True,"online":True,"info":{"os":"Android"}}
    guest = {**phone,"id":"guest","mine":False}
    offline = {**phone,"id":"offline","online":False}
    assert owned_android_devices([desktop, phone, guest, offline]) == [phone]


@pytest.mark.parametrize("paired", [True, False])
def test_netflix_launch_returns_native_result_or_pairing_help_not_web_link(monkeypatch, paired):
    from app import agent as code
    from app.main import agent as a
    desktop = {"id":"windows","name":"Desk","online":True,"mine":True,"info":{"os":"Windows"}}
    phone = {"id":"redmi","name":"Redmi","online":True,"mine":True,"info":{"os":"Android"}}
    call = AsyncMock(return_value={"ok":True,"app":"com.netflix.mediaclient"})
    monkeypatch.setattr(code, "list_devices", AsyncMock(return_value=[desktop, phone] if paired else [desktop]))
    monkeypatch.setattr(code, "device_act", call)
    monkeypatch.setattr(a, "ensure_agent_model", None)
    monkeypatch.setattr(a, "host_apps", None)
    monkeypatch.setattr(a, "save_chat", lambda *x: None)
    monkeypatch.setattr(a, "_pause_active_plan", AsyncMock())
    emit = AsyncMock()
    monkeypatch.setattr(a, "_broadcast_chat", emit)
    monkeypatch.setattr(a, "_set_status", AsyncMock())
    token = a._actor_context.set(PHONE_HOST)
    try:
        h = [{"role":"user","content":"Open Netflix"}]
        asyncio.run(a._run_user("Open Netflix", h, {"opts":{},"chat_id":None,"attached":[]}))
    finally:
        a._actor_context.reset(token)
    assert h[-1]["role"] == "assistant"
    assert "https://" not in h[-1]["content"]
    if paired:
        call.assert_awaited_once_with("redmi", PHONE_HOST, {"action":"open_app","name":"Netflix","observe":False})
        assert "Opened Netflix on your phone." == h[-1]["content"]
    else:
        call.assert_not_called()
        assert "Android Accessibility" in h[-1]["content"]

