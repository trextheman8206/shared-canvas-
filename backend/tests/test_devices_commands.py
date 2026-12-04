"""Connected computers and slash commands, through the real servers."""
import asyncio
import json

import websockets

from app.commands import describe_interval, parse_interval
from test_remote_users import HOST_NAME, host_client, next_where, open_ws, user_client


def fake_device_url(ws_base):
    return f"{ws_base}/ws/device"


async def attach(ws_base, token, models=None, stats=None, answer="Hello from the device"):
    """A pretend helper program: reports itself, answers chats and screen actions."""
    ws = await websockets.connect(fake_device_url(ws_base), additional_headers={"Authorization": f"Bearer {token}"})
    await ws.send(json.dumps({"type": "status", "stats": stats or {"ram": {"usage": 40, "used_mb": 3000, "total_mb": 8000}, "gpus": [{"name": "Big GPU", "usage": 5}]},
                              "models": models or [{"id": "org/Big/big.gguf", "name": "big", "size": 9_000_000_000, "mini": False, "vision": False}],
                              "runner": {"state": "idle"}, "info": {"os": "Windows"}}))
    seen = []

    async def serve():
        try:
            async for raw in ws:
                m = json.loads(raw)
                seen.append(m)
                if m["type"] == "chat":
                    for word in answer.split():
                        line = "data: " + json.dumps({"choices": [{"delta": {"content": word + " "}}]})
                        await ws.send(json.dumps({"type": "chunk", "id": m["id"], "line": line}))
                    await ws.send(json.dumps({"type": "done", "id": m["id"]}))
                elif m["type"] == "act":
                    await ws.send(json.dumps({"type": "act_result", "id": m["id"], "result": {"ok": True, "did": m["action"]["action"]}}))
        except websockets.ConnectionClosed:
            pass
    task = asyncio.create_task(serve())
    await asyncio.sleep(0.2)
    return ws, task, seen


def pair(client, name="Gaming PC"):
    code = client.post("/api/devices/code").json()
    assert code["setup"].endswith(f"/device/setup.bat?code={code['code']}")
    return code, client.post("/device/pair", json={"code": code["code"], "name": name})


def test_pairing_rules(stack):
    control, base, ws_base = stack
    user, _ = user_client(control, base, "pairer")
    code, paired = pair(user)
    assert paired.status_code == 200 and paired.json()["token"]
    assert user.post("/device/pair", json={"code": code["code"], "name": "again"}).status_code == 400, "a code works once"
    assert user.post("/device/pair", json={"code": "WRONGCOD", "name": "x"}).status_code == 400
    setup = user.get(f"/device/setup.bat?code={code['code']}")
    assert setup.status_code == 200 and "helper.py" in setup.text and "attachment" in setup.headers["content-disposition"]
    assert user.get("/device/setup.bat?code=bad&x").status_code == 422
    assert user.get("/device/files/helper.py").status_code == 200 and user.get("/device/files/users.sqlite3").status_code == 404
    device_id = paired.json()["device_id"]
    other, _ = user_client(control, base, "stranger")
    assert other.post(f"/api/devices/{device_id}", json={"shared": True}).status_code == 404, "only its owner"
    assert other.delete(f"/api/devices/{device_id}").status_code == 404
    assert device_id not in [d["id"] for d in other.get("/api/devices").json()["devices"]]
    assert user.delete(f"/api/devices/{device_id}").status_code == 200

    async def refused():
        try:
            await websockets.connect(fake_device_url(ws_base), additional_headers={"Authorization": "Bearer nonsense"})
        except websockets.exceptions.WebSocketException:
            return True
    assert asyncio.run(refused())


def test_host_sees_every_device_and_its_hardware(stack):
    control, base, ws_base = stack
    host = host_client(base)
    user, _ = user_client(control, base, "showoff")
    _, paired = pair(user, "Showoff PC")
    device_id, token = paired.json()["device_id"], paired.json()["token"]

    async def go():
        ws, task, _ = await attach(ws_base, token)
        rows = await asyncio.to_thread(lambda: host.get("/api/devices").json())
        await ws.close()
        await task
        await asyncio.sleep(0.2)
        after = await asyncio.to_thread(lambda: host.get("/api/devices").json())
        return rows, after
    rows, after = asyncio.run(go())
    assert rows["host"] and rows["devices"][0]["laptop"]
    row = next(d for d in rows["devices"] if d["id"] == device_id)
    assert row["online"] and row["owner"].startswith("showoff") and row["stats"]["ram"]["total_mb"] == 8000 and row["stats"]["gpus"][0]["name"] == "Big GPU"
    assert not next(d for d in after["devices"] if d["id"] == device_id)["online"]


def test_user_runs_chats_on_their_own_device_at_no_cost(stack):
    control, base, ws_base = stack
    user, user_id = user_client(control, base, "bigmodel")
    _, paired = pair(user)
    device_id, token = paired.json()["device_id"], paired.json()["token"]
    host = host_client(base)
    assert host.post(f"/api/admin/users/{user_id}", json={"action": "quota", "amount": 0}).status_code == 200

    async def go():
        ws, task, seen = await attach(ws_base, token)
        chat = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        await chat.recv()
        await chat.send(json.dumps({"type": "chat", "text": "hello"}))
        refused = await next_where(chat, lambda m: m.get("type") == "error", timeout=10)
        await asyncio.to_thread(lambda: user.post("/api/me/prefs", json={"compute": f"{device_id}::org/Big/big.gguf"}))
        await chat.send(json.dumps({"type": "chat", "text": "hello"}))
        reply = await next_where(chat, lambda m: m.get("type") == "chat" and m.get("role") in ("assistant", "system"), timeout=20)
        await chat.close()
        await ws.close()
        await task
        return refused, reply, seen
    refused, reply, seen = asyncio.run(go())
    assert "reply tokens" in refused["error"]
    assert reply["role"] == "assistant" and "Hello from the device" in reply["text"], reply
    job = next(m for m in seen if m["type"] == "chat")
    assert job["model"] == "org/Big/big.gguf"
    assert control.accounts.get_user(user_id)["used_tokens"] == 0, "their own computer: nothing off the host's limit"
    user.post("/api/me/prefs", json={"compute": ""})


def test_someone_elses_device_needs_sharing_and_screen_control_never_shares(stack):
    control, base, ws_base = stack
    owner, _ = user_client(control, base, "lender")
    borrower, borrower_id = user_client(control, base, "borrower")
    _, paired = pair(owner)
    device_id, token = paired.json()["device_id"], paired.json()["token"]
    internal = {"X-Internal-Token": "test-internal-token"}

    async def go():
        ws, task, seen = await attach(ws_base, token)
        asked = {"X-Actor": borrower_id, **internal}
        body = {"model": f"{device_id}::org/Big/big.gguf", "messages": [{"role": "user", "content": "hi"}]}
        denied = await asyncio.to_thread(lambda: owner.post(f"/internal/devices/{device_id}/v1/chat/completions", json=body, headers=asked))
        await asyncio.to_thread(lambda: owner.post(f"/api/devices/{device_id}", json={"shared": True}))
        allowed = await asyncio.to_thread(lambda: owner.post(f"/internal/devices/{device_id}/v1/chat/completions", json=body, headers=asked))
        act = await asyncio.to_thread(lambda: owner.post(f"/internal/devices/{device_id}/act", json={"action": "screenshot"}, headers=asked))
        mine = await asyncio.to_thread(lambda: owner.post(f"/internal/devices/{device_id}/act", json={"action": "screenshot"},
                                                         headers={"X-Actor": control.accounts.get_user_by_name("lender")["user_id"] if False else _owner_id, **internal}))
        no_token = await asyncio.to_thread(lambda: owner.post(f"/internal/devices/{device_id}/act", json={"action": "screenshot"}, headers={"X-Actor": _owner_id}))
        await ws.close()
        await task
        return denied, allowed, act, mine, no_token, seen
    _owner_id = control.book_owner(device_id) if hasattr(control, "book_owner") else control.device_book.items[device_id]["owner"]
    denied, allowed, act, mine, no_token, seen = asyncio.run(go())
    assert denied.status_code == 403
    assert allowed.status_code == 200 and "Hello" in allowed.text
    assert act.status_code == 403, "sharing power never shares the screen"
    assert mine.json() == {"ok": True, "did": "screenshot"}
    assert no_token.status_code == 403
    assert sum(m["type"] == "act" for m in seen) == 1


def test_slash_commands_for_a_user(stack):
    control, base, ws_base = stack
    user, user_id = user_client(control, base, "slasher")
    host = host_client(base)
    assert host.post(f"/api/admin/users/{user_id}", json={"action": "quota", "amount": 0}).status_code == 200

    async def say(chat, text):
        await chat.send(json.dumps({"type": "chat", "text": text}))
        return await next_where(chat, lambda m: m.get("type") == "chat" and m.get("role") == "notice", timeout=10)

    async def go():
        chat = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        await chat.recv()
        out = {"help": await say(chat, "/help"), "god": await say(chat, "/god on"), "usage": await say(chat, "/usage"),
               "memory": await say(chat, "/memory my dog is Rex"), "recall": await say(chat, "/memory"), "nope": await say(chat, "/flarp"),
               "think": await say(chat, "/think high"), "short": await say(chat, "/loop 5s hi")}
        await chat.close()
        return out
    out = asyncio.run(go())
    assert "/loop" in out["help"]["text"] and "/god" not in out["help"]["text"], "users aren't offered /god"
    assert "Only the host" in out["god"]["text"]
    assert "0 of your 0" in out["usage"]["text"], "works even with no tokens left"
    assert "Rex" in out["memory"]["text"] and "Rex" in out["recall"]["text"]
    assert "no /flarp" in out["nope"]["text"]
    assert "high" in out["think"]["text"]
    assert "every 60 seconds" in out["short"]["text"]
    assert [c["name"] for c in user.get("/api/me/commands").json()].count("god") == 0
    assert not any(c["name"] == "god" for c in host.get("/api/me/commands").json())  # the host's phone doesn't control the laptop
    # one person's memory isn't anyone else's
    other, _ = user_client(control, base, "slasher2")

    async def other_recall():
        chat = await open_ws(other, ws_base, "canvas", "/ws/canvas")
        await chat.recv()
        note = await say(chat, "/memory")
        await chat.close()
        return note
    assert "Rex" not in asyncio.run(other_recall())["text"]


def test_loop_sends_prompts_and_a_user_loop_counts_against_them(stack):
    from app.main import commands
    control, base, ws_base = stack
    user, user_id = user_client(control, base, "looper")
    host = host_client(base)
    assert host.post(f"/api/admin/users/{user_id}", json={"action": "quota", "amount": 1000}).status_code == 200
    from app import commands as commands_module
    commands_module.MIN_LOOP_SECONDS["user"] = 1

    async def go():
        chat = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        await chat.recv()
        await chat.send(json.dumps({"type": "chat", "text": "/loop 1s say hi"}))
        replies = []
        while len(replies) < 2:
            m = await next_where(chat, lambda m: m.get("type") == "chat" and m.get("role") == "assistant", timeout=25)
            replies.append(m)
        await chat.send(json.dumps({"type": "chat", "text": "/loop list"}))
        listed = await next_where(chat, lambda m: m.get("type") == "chat" and m.get("role") == "notice" and "Loops" in m.get("text", ""), timeout=10)
        await chat.close()
        return replies, listed
    try:
        replies, listed = asyncio.run(go())
    finally:
        commands_module.MIN_LOOP_SECONDS["user"] = 60
    assert len(replies) == 2 and "say hi" in listed["text"]
    assert control.accounts.get_user(user_id)["used_tokens"] > 0
    import time
    time.sleep(0.5)
    assert not [l for l in commands.loops.values() if l.actor == user_id], "a user's loop ends when they leave"


def test_interval_words():
    assert parse_interval("5m check the news") == (300, "check the news")
    assert parse_interval("2 hours later") == (7200, "later") or parse_interval("2 hrs later") == (7200, "later")
    assert parse_interval("check the news") == (None, "check the news")
    assert describe_interval(3600) == "1h" and describe_interval(90) == "90s"


def test_system_readings_and_temperature_setting(stack):
    control, base, _ = stack
    from app.main import monitor
    before = monitor.miles
    monitor.add_tokens(5)
    assert monitor.read()["tokens"]["total"] == before + 5
    host = host_client(base)
    stats = host.get("/api/devices").json()["devices"][0]["stats"]
    assert "ram" in stats and "cpu" in stats and "gpus" in stats
    assert host.post("/api/me/prefs", json={"temp_unit": "F"}).json()["temp_unit"] == "F"
    assert host.post("/api/me/prefs", json={"temp_unit": "K"}).status_code == 400
    host.post("/api/me/prefs", json={"temp_unit": "C"})
    assert host.post("/api/me/prefs", json={"compute": "../evil"}).status_code == 400
