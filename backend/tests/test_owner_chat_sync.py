import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.assets import AssetStore
from app.chats import ChatBook, ChatStore, PHONE_HOST
from app.hub import Hub


def test_host_devices_share_one_book_and_phone_history_is_imported_once(tmp_path):
    legacy = ChatBook(tmp_path / PHONE_HOST)
    old = legacy.new("Phone conversation")
    legacy.messages(old["id"]).append({"role": "user", "content": "Old phone text"})
    legacy.save(old["id"])
    chats = ChatStore(tmp_path)
    pc = chats.book(None)
    assert pc is chats.book(PHONE_HOST)
    assert pc.get(old["id"])["title"] == "Phone conversation"
    assert pc.messages(old["id"])[0]["content"] == "Old phone text"
    created = pc.new("Made on PC")
    chats.book(PHONE_HOST).messages(created["id"]).append({"role":"user","content":"Reply from phone"})
    pc.save(created["id"])
    other = chats.book("a" * 32)
    assert not any(c["id"] == created["id"] for c in other.describe()["chats"])
    reopened = ChatStore(tmp_path).book(PHONE_HOST)
    assert reopened.messages(created["id"])[0]["content"] == "Reply from phone"
    assert sum(c["id"] == old["id"] for c in reopened.describe()["chats"]) == 1
    assert (tmp_path / PHONE_HOST / f'{old["id"]}.json').exists()


def test_only_same_owner_can_resolve_synced_chat_attachments(tmp_path):
    assets = AssetStore(tmp_path)
    phone = assets.save_bytes(PHONE_HOST, "hello.txt", b"phone")
    desktop = assets.save_bytes(None, "desktop.txt", b"pc")
    assert assets.path(None, phone["id"]).read_bytes() == b"phone"
    assert assets.path(PHONE_HOST, desktop["id"]).read_bytes() == b"pc"
    for asset in (phone, desktop):
        with pytest.raises(KeyError):
            assets.get("a" * 32, asset["id"])


def test_owner_chat_events_cross_devices_but_tool_state_does_not():
    class Session:
        def __init__(self):
            self.messages = []
        async def accept(self):
            pass
        async def send_text(self, text):
            self.messages.append(json.loads(text))

    async def run():
        hub = Hub()
        owner, phone, guest = Session(), Session(), Session()
        await hub.connect(owner)
        await hub.connect(phone, PHONE_HOST)
        await hub.connect(guest, "a" * 32)
        for source in (None, PHONE_HOST):
            await hub.broadcast({"type":"chat","chat_id":"same","text":"message",**({"actor_id":source} if source else {})})
        assert [m.get("actor_id") for m in owner.messages] == [None, None]
        assert [m.get("actor_id") for m in phone.messages] == [None, PHONE_HOST]
        assert guest.messages == []
        await hub.to_actor(PHONE_HOST, {"type":"chats","chats":{"active":"same"}})
        assert owner.messages[-1]["type"] == phone.messages[-1]["type"] == "chats"
        await hub.to_actor(PHONE_HOST, {"type":"patch","patch":{"secret":"phone workspace"}})
        assert owner.messages[-1]["type"] == "chats" and phone.messages[-1]["type"] == "patch"
        assert guest.messages == []
    asyncio.run(run())


def test_cross_device_retry_does_not_dispatch_twice(monkeypatch):
    from app import main
    dispatch = AsyncMock()
    sent = AsyncMock()
    monkeypatch.setattr(main, "handle_chat_text", dispatch)
    monkeypatch.setattr(main.hub, "send", sent)
    async def run():
        data = {"type":"chat","message_id":"host-retry-on-other-device","text":"hello"}
        await main._receive_chat("desktop", data, None)
        await main._receive_chat("phone", data, PHONE_HOST)
        assert dispatch.await_count == 1
        assert [x.args[1]["ok"] for x in sent.await_args_list] == [True, True]
    asyncio.run(run())



def test_untrusted_socket_cannot_claim_owner_phone(monkeypatch):
    from app import main, signin
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setattr(signin, "REQUIRED", False)
    monkeypatch.setenv("CW_INTERNAL_TOKEN", "chat-sync-test-only")
    with pytest.raises(WebSocketDisconnect) as denied:
        with TestClient(main.app).websocket_connect(f"/ws?actor_id={PHONE_HOST}"):
            pass
    assert denied.value.code == 4403
    with TestClient(main.app).websocket_connect(f"/ws?actor_id={PHONE_HOST}",
            headers={"x-internal-token":"chat-sync-test-only"}) as socket:
        hello = socket.receive_json()
        assert hello["type"] == "hello"
        assert hello["chats"]["active"] == main.chats.book(None).describe()["active"]

