"""Host/user separation, credits, moderation and keep-awake, against the real servers.

Starts Shared Canvas's real agent (offline mock model) and the real control server in-process with
a throwaway account database. Never changes this PC's power settings: powercfg is faked.

Run from backend/:  .venv\\Scripts\\python -m pytest -q tests/test_remote_users.py
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "control_mesh"))
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402
from websockets.asyncio.client import connect  # noqa: E402

HOST_NAME = "HostTester"
HOST_PASSWORD = "test host password 1"
USER_PASSWORD = "test user password 1"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def serve(app, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError("server did not start")


def host_client(base: str) -> httpx.Client:
    client = httpx.Client(base_url=base, timeout=10)
    assert client.post("/api/auth/login", json={"username": HOST_NAME, "password": HOST_PASSWORD}).status_code == 200
    return client


def user_client(control, base: str, name: str) -> tuple[httpx.Client, str]:
    account = control.accounts.create_account(f"{name}-{time.time_ns()}", USER_PASSWORD)
    token, _ = control.accounts.create_session(account["user_id"])
    return httpx.Client(base_url=base, cookies={"agent_session": token}, timeout=10), account["user_id"]


async def open_ws(client: httpx.Client, ws_base: str, role: str, path: str):
    ticket = client.post("/api/ws-ticket", json={"role": role}).json()["ticket"]
    return await connect(f"{ws_base}{path}?ticket={ticket}", max_size=16 * 1024 * 1024)


async def next_where(ws, predicate, timeout=25):
    async def wait():
        while True:
            message = json.loads(await ws.recv())
            if predicate(message):
                return message
    return await asyncio.wait_for(wait(), timeout)


def is_idle(message):
    return message.get("type") == "agent_status" and message.get("status") == "idle"


async def chat_until_idle(ws, text: str) -> dict:
    await ws.send(json.dumps({"type": "chat", "text": text}))
    return await next_where(ws, is_idle)


def test_overview_reports_real_numbers(stack):
    _, base, ws_base = stack
    host = host_client(base)
    status = host.get("/api/status").json()
    assert status["account"]["role"] == "host"
    assert status["ram_total_mb"] > 0 and status["ram_percent"] > 0
    assert status["cpu_percent"] is not None

    async def first_frame():
        ws = await open_ws(host, ws_base, "telemetry", "/ws/telemetry")
        try:
            return json.loads(await asyncio.wait_for(ws.recv(), 5))
        finally:
            await ws.close()
    frame = asyncio.run(first_frame())
    assert frame["type"] == "telemetry" and frame["ram_total_mb"] > 0 and "last_tokens_per_second" in frame


def test_user_reply_reaches_meters_once_and_only_that_user(stack):
    control, base, ws_base = stack
    host = host_client(base)
    alice, alice_id = user_client(control, base, "alice")
    bob, _ = user_client(control, base, "bob")
    before = len(control.token_meter.history)

    async def run():
        alice_ws = await open_ws(alice, ws_base, "canvas", "/ws/canvas")
        bob_ws = await open_ws(bob, ws_base, "canvas", "/ws/canvas")
        host_ws = await open_ws(host, ws_base, "canvas", "/ws/canvas")
        for ws in (alice_ws, bob_ws, host_ws):
            assert json.loads(await ws.recv())["type"] == "hello"
        idle = await chat_until_idle(alice_ws, "hello there")
        await asyncio.sleep(0.5)
        leaked_to_bob, leaked_to_host = [], []
        for ws, leaks in ((bob_ws, leaked_to_bob), (host_ws, leaked_to_host)):
            try:
                while True:
                    message = json.loads(await asyncio.wait_for(ws.recv(), 0.3))
                    if message.get("type") == "chat":
                        leaks.append(message)
            except asyncio.TimeoutError:
                pass
        for ws in (alice_ws, bob_ws, host_ws):
            await ws.close()
        return idle, leaked_to_bob, leaked_to_host

    idle, leaked_to_bob, leaked_to_host = asyncio.run(run())
    assert not leaked_to_bob and not leaked_to_host
    assert idle["usage"]["used_tokens"] > 0, "the user's own balance must update after a reply"
    assert control.accounts.get_user(alice_id)["used_tokens"] == idle["usage"]["used_tokens"]
    meter = control.user_token_meters[alice_id]
    assert meter.recent_text(), "the monitor should feed the user's recent tokens"
    assert meter.last_speed() > 0
    host_added = len(control.token_meter.history) - before
    assert host_added == len(meter.recent_text()), "each word must be counted once, not by relay and monitor both"
    assert bob.get("/api/status").json()["token_history"] == []


def test_user_cannot_reach_host_routes(stack):
    control, base, _ = stack
    user, _ = user_client(control, base, "carol")
    anon = httpx.Client(base_url=base, timeout=10)
    open_routes = {"/", "/mobile", "/dashboard", "/api/status", "/api/auth/login", "/api/auth/register",
                   "/api/auth/password", "/api/auth/logout", "/api/auth/qr", "/api/ws-ticket", "/api/me/{path:path}", "/api/voice/transcribe", "/api/build",
                   "/api/canvas/code/export"}  # a user zips their own code (sent in the request); Windows/Android builds stay host-only
    checked = 0
    for route in control.app.routes:
        path, methods = getattr(route, "path", ""), getattr(route, "methods", None)
        if not methods or not path.startswith(("/api", "/switch")) or path in open_routes:
            continue
        url = path.replace("{user_id}", "x").replace("{action_id}", "x")
        for method in methods - {"HEAD", "OPTIONS"}:
            assert user.request(method, url, json={}).status_code == 403, f"user {method} {path}"
            assert anon.request(method, url, json={}).status_code == 401, f"anon {method} {path}"
            checked += 1
    assert checked >= 14
    for role in ("mobile", "chat"):
        assert user.post("/api/ws-ticket", json={"role": role, "device_id": "device-12345678"}).status_code == 403
    assert anon.get("/api/status").status_code == 401


def test_sign_up_makes_a_user_never_a_host(stack):
    control, base, _ = stack
    client = httpx.Client(base_url=base, timeout=10)
    name = f"newbie-{time.time_ns()}"
    made = client.post("/api/auth/register", json={"username": name, "password": USER_PASSWORD, "role": "host"})
    assert made.status_code == 200 and made.json()["role"] == "user"
    status = client.get("/api/status").json()
    assert status["account"]["role"] == "user" and status["account"]["username"] == name
    assert client.get("/api/admin/users").status_code == 403
    assert client.post("/api/ws-ticket", json={"role": "mobile", "device_id": "device-12345678"}).status_code == 403
    assert any(row["username"] == name for row in host_client(base).get("/api/admin/users").json()["users"])

    again = httpx.post(f"{base}/api/auth/register", json={"username": name.upper(), "password": USER_PASSWORD})
    assert again.status_code == 400, "usernames ignore case"
    taken = httpx.post(f"{base}/api/auth/register", json={"username": HOST_NAME, "password": USER_PASSWORD})
    assert taken.status_code == 400, "nobody can register the host's name"
    assert httpx.post(f"{base}/api/auth/register", json={"username": "x y", "password": USER_PASSWORD}).status_code == 400
    assert httpx.post(f"{base}/api/auth/register", json={"username": f"short-{time.time_ns()}", "password": "abc"}).status_code == 400


def test_host_signs_in_with_password_and_sees_host_controls(stack):
    _, base, _ = stack
    wrong = httpx.post(f"{base}/api/auth/login", json={"username": HOST_NAME, "password": "not it at all"},
                       headers={"X-Forwarded-For": "198.51.100.1"})
    assert wrong.status_code == 401
    unknown = httpx.post(f"{base}/api/auth/login", json={"username": "nobody-here", "password": "not it at all"},
                         headers={"X-Forwarded-For": "198.51.100.1"})
    assert unknown.status_code == 401 and unknown.json()["detail"] == wrong.json()["detail"]
    host = host_client(base)
    status = host.get("/api/status").json()
    assert status["account"] == {"role": "host", "username": HOST_NAME}
    assert host.get("/api/admin/users").status_code == 200
    assert all(row["username"] != HOST_NAME for row in host.get("/api/admin/users").json()["users"])


def test_passwords_are_hashed_and_can_be_changed(stack):
    control, base, _ = stack
    user, user_id = user_client(control, base, "pat")
    username = control.accounts.get_user(user_id)["username"]
    stored = control.accounts._connect().execute("SELECT password_hash FROM users WHERE user_id=?", (user_id,)).fetchone()[0]
    assert USER_PASSWORD not in stored and stored.startswith("scrypt$")
    other_device, _ = control.accounts.create_session(user_id)

    assert user.post("/api/auth/password", json={"current": "wrong wrong", "new": "brand new password"}).status_code == 400
    assert user.post("/api/auth/password", json={"current": USER_PASSWORD, "new": "short"}).status_code == 400
    assert user.post("/api/auth/password", json={"current": USER_PASSWORD, "new": "brand new password"}).status_code == 200
    assert user.get("/api/status").status_code == 200, "the device that changed it stays signed in"
    assert httpx.get(f"{base}/api/status", cookies={"agent_session": other_device}).status_code == 401, "other devices are signed out"
    assert httpx.post(f"{base}/api/auth/login", json={"username": username, "password": "brand new password"}).status_code == 200


def test_curly_apostrophe_from_a_phone_keyboard_still_signs_in(stack):
    control, base, _ = stack
    name = f"apostrophe-{time.time_ns()}"
    control.accounts.create_account(name, "Sam's laptop20")
    assert httpx.post(f"{base}/api/auth/login", json={"username": name, "password": "Sam\u2019s laptop20"}).status_code == 200


def host_prompt_answers(monkeypatch, names, passwords):
    import set_host_password as module
    names, passwords = iter(names), iter(passwords)

    def next_or_stop(answers):
        answer = next(answers)
        if answer is KeyboardInterrupt:
            raise KeyboardInterrupt
        return answer
    monkeypatch.setattr("builtins.input", lambda prompt="": next_or_stop(names))
    monkeypatch.setattr(module.getpass, "getpass", lambda prompt="": next_or_stop(passwords))
    return module.prompt_for_host


def host_store(tmp_path, password="first password 1"):
    from backend.accounts import AccountStore
    store = AccountStore(tmp_path / "users.sqlite3")
    store.set_host("FirstName", password)
    return store


def test_terminal_changes_host_username_and_password(tmp_path, monkeypatch):
    store = host_store(tmp_path)
    token, _ = store.create_session(store.authenticate("FirstName", "first password 1")["user_id"])
    prompt = host_prompt_answers(monkeypatch, ["NewName"], ["new password 22", "new password 22"])
    assert prompt(store) == "NewName"
    assert store.authenticate("newname", "new password 22")["role"] == "host"
    assert store.account_for_token(token) is None, "old host sessions are signed out"
    with pytest.raises(ValueError):
        store.authenticate("FirstName", "first password 1")
    with pytest.raises(ValueError):
        store.authenticate("NewName", "first password 1")


def test_terminal_can_change_just_one_of_them(tmp_path, monkeypatch):
    store = host_store(tmp_path)
    assert host_prompt_answers(monkeypatch, ["RenamedHost"], [""])(store) == "RenamedHost"
    assert store.authenticate("RenamedHost", "first password 1")["role"] == "host"
    assert host_prompt_answers(monkeypatch, [""], ["another password", "another password"])(store) == "RenamedHost"
    assert store.authenticate("RenamedHost", "another password")["role"] == "host"


def test_terminal_keeps_everything_on_no_change_or_cancel(tmp_path, monkeypatch):
    store = host_store(tmp_path)
    token, _ = store.create_session(store.authenticate("FirstName", "first password 1")["user_id"])
    assert host_prompt_answers(monkeypatch, [""], [""])(store) == "FirstName"
    assert host_prompt_answers(monkeypatch, ["Other"], ["new password 22", KeyboardInterrupt])(store) == "FirstName"
    assert store.authenticate("FirstName", "first password 1")["role"] == "host"
    assert store.account_for_token(token) is not None, "nothing changed, so nobody is signed out"


def test_terminal_retries_bad_input_and_mismatches(tmp_path, monkeypatch, capsys):
    store = host_store(tmp_path)
    store.create_account("TakenName", USER_PASSWORD)
    prompt = host_prompt_answers(monkeypatch, ["TakenName", "x y", "GoodName", "GoodName"],
                                 ["", "", "new password 22", "typo here", "new password 22", "new password 22"])
    assert prompt(store) == "GoodName"
    out = capsys.readouterr().out
    assert "taken" in out and "Usernames are" in out and "didn't match" in out
    assert "new password 22" not in out, "passwords never reach the screen"
    assert store.authenticate("GoodName", "new password 22")["role"] == "host"
    assert store.authenticate("TakenName", USER_PASSWORD)["role"] == "user"


def test_first_host_needs_a_password(tmp_path, monkeypatch):
    from backend.accounts import AccountStore
    store = AccountStore(tmp_path / "users.sqlite3")
    prompt = host_prompt_answers(monkeypatch, ["Owner", "Owner"], ["", "first password 1", "first password 1"])
    assert prompt(store) == "Owner" and store.authenticate("Owner", "first password 1")["role"] == "host"


@pytest.mark.parametrize("keys, changes", [("c", True), ("C", True), ("\r", False), ("", False)])
def test_launcher_offers_a_change_only_when_asked(tmp_path, monkeypatch, keys, changes):
    import types
    import run_servers
    pressed = list(keys)
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(kbhit=lambda: bool(pressed), getwch=lambda: pressed.pop(0)))
    monkeypatch.setattr(run_servers.sys, "stdin", types.SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(run_servers, "HOST_CHANGE_SECONDS", 0.2)
    store = host_store(tmp_path)
    asked = []
    monkeypatch.setattr("set_host_password.prompt_for_host", lambda s: asked.append(s) or "Changed")
    assert run_servers.offer_host_change(store, "FirstName") == ("Changed" if changes else "FirstName")
    assert bool(asked) == changes


def test_banned_and_timed_out_people_cannot_sign_back_in(stack):
    control, base, _ = stack
    _, user_id = user_client(control, base, "quinn")
    username = control.accounts.get_user(user_id)["username"]
    credentials = {"username": username, "password": USER_PASSWORD}
    control.accounts.moderate(user_id, "ban")
    assert httpx.post(f"{base}/api/auth/login", json=credentials).status_code == 403
    control.accounts.moderate(user_id, "unban")
    control.accounts.moderate(user_id, "timeout", 3600)
    assert httpx.post(f"{base}/api/auth/login", json=credentials).status_code == 403
    control.accounts.moderate(user_id, "unban")
    assert httpx.post(f"{base}/api/auth/login", json=credentials).status_code == 200


def test_host_account_cannot_be_moderated(stack):
    control, base, _ = stack
    host = host_client(base)
    host_id = control.accounts.account_for_token(host.cookies["agent_session"])[0].user_id
    assert host.post(f"/api/admin/users/{host_id}", json={"action": "ban"}).status_code == 400


def test_quota_and_moderation(stack):
    control, base, ws_base = stack
    host = host_client(base)
    user, user_id = user_client(control, base, "erin")

    def act(action, amount=None):
        return host.post(f"/api/admin/users/{user_id}", json={"action": action, "amount": amount})

    assert any(row["user_id"] == user_id for row in host.get("/api/admin/users").json()["users"])
    assert act("quota", 0).status_code == 200

    async def over_quota():
        ws = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        await ws.recv()
        await ws.send(json.dumps({"type": "chat", "text": "hello there"}))
        error = await next_where(ws, lambda m: m.get("type") == "error")
        await ws.close()
        return error
    assert "reply tokens" in asyncio.run(over_quota())["error"].lower()
    assert control.accounts.get_user(user_id)["used_tokens"] == 0, "a refused message costs nothing"
    assert act("quota", 5000).status_code == 200

    async def revoked(action, amount=None):
        ws = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        await ws.recv()
        assert act(action, amount).status_code == 200
        return await next_where(ws, lambda m: m.get("type") == "access_revoked", timeout=5)

    assert "signed you out" in asyncio.run(revoked("kick"))["reason"]
    assert user.get("/api/status").status_code == 401, "kick ends the session"

    token, _ = control.accounts.create_session(user_id)
    user.cookies.set("agent_session", token)
    assert "timed you out" in asyncio.run(revoked("timeout", 3600))["reason"]
    row = next(r for r in host.get("/api/admin/users").json()["users"] if r["user_id"] == user_id)
    assert row["status"] == "timed_out"
    assert act("unban").status_code == 200

    token, _ = control.accounts.create_session(user_id)
    user.cookies.set("agent_session", token)
    assert "banned" in asyncio.run(revoked("ban"))["reason"]
    assert act("nonsense").status_code == 422


def test_tool_calls_a_model_writes_in_a_user_turn_are_refused(stack):
    control, base, ws_base = stack
    user, _ = user_client(control, base, "hana")
    from app.gateway.base import Completion, ToolCall
    from app.main import agent, memories, workspace
    state_before = json.dumps(workspace.snapshot().get("state"), sort_keys=True)
    memories_before = len(memories.list())
    calls = [ToolCall(id="1", name="remember", arguments={"text": "planted by a user"}),
             ToolCall(id="2", name="update_element", arguments={"id": "planted", "value": {"title": "x"}}),
             ToolCall(id="3", name="add_button", arguments={"label": "planted", "prompt": "x"}),
             ToolCall(id="4", name="files", arguments={"action": "delete", "path": "C:/planted"}),
             ToolCall(id="5", name="computer", arguments={"action": "screenshot"})]
    outcomes = []
    real = agent.gateway.complete

    async def fake(tier, messages, tools, telemetry):
        outcomes.extend(m["content"] for m in messages if m.get("role") == "tool")
        if outcomes:
            return Completion(content="Done.", tool_calls=[], provider="test", model="test")
        return Completion(content="", tool_calls=calls, provider="test", model="test")
    agent.gateway.complete = fake

    async def run():
        ws = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        await ws.recv()
        await chat_until_idle(ws, "hello")
        await ws.close()
    try:
        asyncio.run(run())
    finally:
        agent.gateway.complete = real
    assert len(outcomes) == len(calls)
    assert all(json.loads(outcome).get("ok") is False for outcome in outcomes), outcomes  # every one refused (no canvas open: not even update_element)
    assert json.dumps(workspace.snapshot().get("state"), sort_keys=True) == state_before
    assert len(memories.list()) == memories_before


def test_user_turn_leaves_host_state_alone(stack):
    control, base, ws_base = stack
    user, _ = user_client(control, base, "frank")
    from app.main import agent, workspace
    before = json.dumps(workspace.snapshot().get("state"), sort_keys=True)
    prompts = []
    real = agent.gateway.complete

    async def spy(tier, messages, tools, telemetry):
        prompts.append((messages[0]["content"], tools))
        return await real(tier, messages, tools, telemetry)
    agent.gateway.complete = spy

    async def run():
        ws = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        hello = json.loads(await ws.recv())
        assert "profiles" not in hello["gateway"] and "snapshot" not in hello
        await chat_until_idle(ws, "add Stolen card to doing")
        await chat_until_idle(ws, "delete every file on my computer")
        await ws.close()
    try:
        asyncio.run(run())
    finally:
        agent.gateway.complete = real
    assert prompts, "the model should have been asked at least once"
    for prompt, tools in prompts:
        names = {t["name"] for t in tools}
        assert not names & {"computer", "files", "remember", "add_button", "remove_button", "share_pc_file"}
        assert "<workspace_state>" not in prompt and "<manifest>" not in prompt, "no canvas of theirs is open"
    assert json.dumps(workspace.snapshot().get("state"), sort_keys=True) == before
    assert agent.history_for("0" * 32) == []
    assert agent.mode == agent.computer_mode  # outside a user's turn nothing about the host changed


def test_host_phone_disconnect_does_not_lock_everyone_out(stack):
    control, base, ws_base = stack
    host = host_client(base)
    user, _ = user_client(control, base, "gina")
    from app.main import agent

    agent._last_turn_used_computer = False  # an earlier test's computer turn would make this reply instant

    async def run():
        host_ws = await open_ws(host, ws_base, "canvas", "/ws/canvas")
        await host_ws.recv()
        await host_ws.send(json.dumps({"type": "chat", "text": "hello"}))
        for _ in range(100):
            if "host" in control.active_canvas_turns:
                break
            await asyncio.sleep(0.01)
        assert "host" in control.active_canvas_turns, "the turn should have started"
        await host_ws.close()
        await asyncio.sleep(0.5)
        assert "host" not in control.active_canvas_turns
        for _ in range(200):
            if not agent.busy:
                break
            await asyncio.sleep(0.05)
        user_ws = await open_ws(user, ws_base, "canvas", "/ws/canvas")
        await user_ws.recv()
        idle = await chat_until_idle(user_ws, "am I locked out?")
        await user_ws.close()
        return idle
    assert asyncio.run(run())["usage"]["used_tokens"] > 0


def test_wrong_passwords_lock_out_only_that_visitor(stack):
    _, base, _ = stack
    visitor = {"X-Forwarded-For": "203.0.113.9"}  # how a visitor arrives through a local tunnel
    for _ in range(8):
        assert httpx.post(f"{base}/api/auth/login", json={"username": HOST_NAME, "password": "wrong-password"},
                          headers=visitor).status_code == 401
    right = {"username": HOST_NAME, "password": HOST_PASSWORD}
    assert httpx.post(f"{base}/api/auth/login", json=right, headers=visitor).status_code == 429
    assert httpx.post(f"{base}/api/auth/login", json=right, headers={"X-Forwarded-For": "203.0.113.10"}).status_code == 200


def test_public_server_has_no_api_docs(stack):
    _, base, _ = stack
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert httpx.get(f"{base}{path}").status_code == 404


def test_tunnel_token_stays_out_of_the_command_line(tmp_path, monkeypatch):
    import run_servers
    seen = {}

    def fake_popen(command, **kwargs):
        seen.update(command=command, env=kwargs["env"])
        return object()
    monkeypatch.setattr(run_servers.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(run_servers, "find_cloudflared", lambda: "cloudflared")
    assert run_servers.start_tunnel({"CLOUDFLARE_TUNNEL_TOKEN": ""}, None, 0) is None
    assert run_servers.start_tunnel({"CLOUDFLARE_TUNNEL_TOKEN": "secret-token"}, None, 0) is not None
    assert "secret-token" not in " ".join(seen["command"])
    assert seen["env"]["TUNNEL_TOKEN"] == "secret-token"


def test_mobile_page_has_what_its_script_needs(stack):
    _, base, _ = stack
    html = httpx.get(f"{base}/mobile").text
    script = httpx.get(f"{base}/static/mobile.js").text
    import re
    missing = [name for name in set(re.findall(r'byId\("([\w-]+)"\)', script)) if f'id="{name}"' not in html]
    assert not missing, missing
    assert "accounts.google.com" not in html, "a slow outside script must not be able to hold up the page"


# -- keep-awake ------------------------------------------------------------------------------------
# Real output of this laptop's `powercfg /qh`; `/query` leaves the hidden lid setting out altogether.
QH_OUTPUT = """Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)
    Power Setting GUID: 5ca83367-6e45-459f-a27b-476b1d01c936  (Lid close action)
      GUID Alias: LIDACTION
    Current AC Power Setting Index: 0x{ac:08x}
    Current DC Power Setting Index: 0x{dc:08x}
"""
SCHEME = "381b4222-f694-41f0-9685-ff5bb260df2e"


class FakePowercfg:
    """Stands in for powercfg so these tests never change a real power plan."""

    def __init__(self, ac=1, dc=1, fail_writes=False):
        self.values = {"AC": ac, "DC": dc}
        self.fail_writes = fail_writes
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        out, code = "", 0
        if args[0] == "/getactivescheme":
            out = f"Power Scheme GUID: {SCHEME}  (Balanced)"
        elif args[0] == "/qh":
            out = QH_OUTPUT.format(ac=self.values["AC"], dc=self.values["DC"])
        elif args[0] == "/query":
            out = f"Power Scheme GUID: {SCHEME}  (Balanced)\n"
        elif args[0] in ("/setacvalueindex", "/setdcvalueindex"):
            if self.fail_writes:
                code = 1
            else:
                self.values["AC" if "ac" in args[0] else "DC"] = int(args[-1])
        return subprocess.CompletedProcess(args, code, out, "")


def make_guard(tmp_path, fake, on_battery=True):
    import run_servers
    guard = run_servers.AwakeGuard(on_battery=on_battery, restore_file=tmp_path / "lid.json")
    guard._powercfg = fake
    return guard


def test_lid_setting_is_changed_on_a_laptop_that_hides_it(tmp_path):
    fake = FakePowercfg(ac=1, dc=1)
    guard = make_guard(tmp_path, fake)
    guard._set_lid_action()
    assert fake.values == {"AC": 0, "DC": 0}
    assert (tmp_path / "lid.json").exists(), "saved before changing, so a crash can be undone"
    guard.release()
    assert fake.values == {"AC": 1, "DC": 1}
    assert not (tmp_path / "lid.json").exists()
    guard.release()  # the console-close handler and `finally` may both run


def test_plugged_in_only_leaves_battery_alone(tmp_path):
    fake = FakePowercfg(ac=1, dc=2)
    guard = make_guard(tmp_path, fake, on_battery=False)
    guard._set_lid_action()
    assert fake.values == {"AC": 0, "DC": 2}
    guard.release()
    assert fake.values == {"AC": 1, "DC": 2}


def test_lid_restored_after_a_crash(tmp_path):
    fake = FakePowercfg(ac=1, dc=2)
    make_guard(tmp_path, fake)._set_lid_action()  # killed here: no release
    assert fake.values == {"AC": 0, "DC": 0}
    next_launch = make_guard(tmp_path, fake)
    next_launch._restore_after_crash()
    assert fake.values == {"AC": 1, "DC": 2}
    assert not (tmp_path / "lid.json").exists()


def test_own_change_during_serving_is_kept(tmp_path):
    fake = FakePowercfg(ac=1, dc=1)
    guard = make_guard(tmp_path, fake)
    guard._set_lid_action()
    fake.values["AC"] = 3  # changed by hand in Windows while the server ran
    guard.release()
    assert fake.values == {"AC": 3, "DC": 1}


def test_failed_change_rolls_back_and_says_so(tmp_path, capsys):
    fake = FakePowercfg(ac=1, dc=1, fail_writes=True)
    guard = make_guard(tmp_path, fake)
    guard._set_lid_action()
    assert guard.lid_setting is None and not (tmp_path / "lid.json").exists()
    assert "Could not change" in capsys.readouterr().out
