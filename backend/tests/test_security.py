"""Signing in, the firewall, and what the AI always has to ask about."""
import os
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "control_mesh"))

from app import safety, signin  # noqa: E402
from backend.firewall import Firewall  # noqa: E402


@pytest.fixture()
def guarded(monkeypatch):
    monkeypatch.setattr(signin, "REQUIRED", True)
    signin.sessions.end_all()
    signin.sessions.wrong.clear()
    app = FastAPI()
    app.add_middleware(signin.SignInRequired)

    async def right(name, password):
        return (name, password) == ("host", "the password")
    app.include_router(signin.build_router(right, Path(signin.__file__).with_name("signin.html")))

    @app.get("/api/secret")
    async def secret():
        return {"ok": True}

    @app.get("/")
    async def home():
        return PlainTextResponse("the app")

    @app.websocket("/ws")
    async def ws(socket):
        await socket.accept()
        await socket.close()
    return TestClient(app, follow_redirects=False)


def test_nothing_gets_in_without_signing_in(guarded):
    assert guarded.get("/api/secret").status_code == 401
    assert guarded.get("/").status_code == 303 and guarded.get("/").headers["location"] == "/signin"
    assert guarded.get("/signin").status_code == 200
    with pytest.raises(Exception), guarded.websocket_connect("/ws"):
        pass


def test_a_made_up_cookie_or_token_is_no_use(guarded, monkeypatch):
    monkeypatch.setenv("CW_INTERNAL_TOKEN", "the-real-one")
    assert guarded.get("/api/secret", cookies={signin.COOKIE: "made-up"}).status_code == 401
    assert guarded.get("/api/secret", headers={"X-Internal-Token": "wrong"}).status_code == 401
    assert guarded.get("/api/secret", headers={"X-Internal-Token": "the-real-one"}).status_code == 200
    monkeypatch.setenv("CW_INTERNAL_TOKEN", "")
    assert guarded.get("/api/secret", headers={"X-Internal-Token": ""}).status_code == 401  # no secret set must not mean open


def test_signing_in_and_out(guarded):
    assert guarded.post("/api/auth/signin", json={"username": "host", "password": "nope"}).status_code == 401
    reply = guarded.post("/api/auth/signin", json={"username": "host", "password": "the password"})
    assert reply.status_code == 200
    assert "httponly" in reply.headers["set-cookie"].lower() and "samesite=strict" in reply.headers["set-cookie"].lower() and "max-age" not in reply.headers["set-cookie"].lower()
    assert guarded.get("/api/secret").status_code == 200
    guarded.post("/api/auth/signout")
    assert guarded.get("/api/secret").status_code == 401


def test_guessing_gets_locked_out(guarded):
    for _ in range(signin.MAX_WRONG):
        guarded.post("/api/auth/signin", json={"username": "host", "password": "nope"})
    assert guarded.post("/api/auth/signin", json={"username": "host", "password": "the password"}).status_code == 429


def test_expired_session_stops_working():
    box = signin.Sessions()
    token = box.new()
    assert box.valid(token)
    box.live[signin._fingerprint(token)] = 0
    assert not box.valid(token)


# -- firewall ---------------------------------------------------------------------------------------
@pytest.fixture()
def wall(tmp_path, monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_TUNNEL_TOKEN", raising=False)
    return Firewall(tmp_path / "firewall.json")


@pytest.mark.parametrize("address,allowed", [("127.0.0.1", True), ("::1", True), ("100.101.102.103", True), ("192.168.0.20", True), ("10.1.2.3", True),
                                              ("8.8.8.8", False), ("100.128.0.1", False), ("2001:4860:4860::8888", False), ("nonsense", False)])
def test_who_can_connect(wall, address, allowed):
    assert (wall.check(address, "/") is None) == allowed


def test_internet_visitors_only_come_through_a_tunnel_you_set_up(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_TUNNEL_TOKEN", "x")
    assert Firewall(tmp_path / "with.json").check("8.8.8.8", "/") is None


def test_home_network_can_be_turned_off(wall):
    wall.change({"home_network": False})
    assert wall.check("192.168.0.20", "/") and wall.check("100.101.102.103", "/") is None


def test_blocking_and_letting_back_in(wall):
    wall.change({"block": "192.168.0.20"})
    assert wall.check("192.168.0.20", "/")
    wall.change({"unblock": "192.168.0.20"})
    assert wall.check("192.168.0.20", "/") is None
    with pytest.raises(ValueError):
        wall.change({"block": "127.0.0.1"})
    with pytest.raises(ValueError):
        wall.change({"block": "not an address"})


def test_settings_survive_a_restart(tmp_path):
    Firewall(tmp_path / "f.json").change({"home_network": False, "block": "10.0.0.9"})
    again = Firewall(tmp_path / "f.json")
    assert again.settings["home_network"] is False and "10.0.0.9" in again.settings["blocked"]


def test_guessing_and_flooding_get_shut_out_then_it_ends(wall):
    for _ in range(30):
        wall.refused_by_app("192.168.0.20", "/api/auth/login", now=100.0)
    assert wall.check("192.168.0.20", "/", now=101.0)
    assert wall.check("192.168.0.20", "/", now=100.0 + 601) is None
    for i in range(1801):
        wall.check("192.168.0.21", "/", now=200.0)
    assert wall.check("192.168.0.21", "/", now=201.0)
    assert wall.describe()["log"]


def test_this_computer_is_never_shut_out(wall):
    for _ in range(100):
        wall.refused_by_app("127.0.0.1", "/")
    assert wall.check("127.0.0.1", "/") is None


# -- always asks ------------------------------------------------------------------------------------
@pytest.mark.parametrize("action,args,window,aimed", [
    ("open_app", {"name": "Windows PowerShell"}, "", ""),
    ("open_app", {"name": "Ubuntu"}, "", ""),
    ("open_app", {"name": "wsl"}, "", ""),
    ("open_app", {"name": "Command Prompt"}, "", ""),
    ("open_app", {"name": "Windows Security"}, "", ""),
    ("key", {"keys": "win+r"}, "", ""),
    ("key", {"keys": "enter"}, "Windows PowerShell", ""),
    ("type", {"text": "dir"}, "Administrator: Command Prompt", ""),
    ("type", {"text": "ls"}, "jamie@laptop: ~ - Ubuntu", ""),
    ("type", {"text": "4242 4242 4242 4242"}, "Notepad", ""),
    ("type", {"text": "my password: hunter2"}, "Notepad", ""),
    ("type", {"text": "hello"}, "Sign in", "Password"),
    ("type", {"text": "123"}, "Checkout - Amazon", ""),
    ("type", {"text": "rm -rf /\n"}, "Some app", ""),
    ("click", {"x": 1, "y": 1}, "Amazon", "Buy Now"),
    ("click", {"x": 1, "y": 1}, "Amazon", "Place your order"),
    ("click", {"x": 1, "y": 1}, "Steam", "Purchase"),
    ("click", {"x": 1, "y": 1}, "Payment details", "Continue"),
    ("click", {"x": 1, "y": 1}, "Gmail", "Send"),
    ("click", {"x": 1, "y": 1}, "Settings", "Delete account"),
    ("click", {"x": 1, "y": 1}, "Setup", "Install"),
    ("open_url", {"url": "file:///C:/evil.bat"}, "", ""),
])
def test_important_things_always_ask(action, args, window, aimed):
    assert safety.check_computer(action, args, window, aimed)


@pytest.mark.parametrize("action,args,window,aimed", [
    ("open_app", {"name": "Blender"}, "", ""),
    ("open_app", {"name": "Netflix"}, "", ""),
    ("open_url", {"url": "https://www.youtube.com/results?search_query=cyberpunk"}, "", ""),
    ("type", {"text": "cyberpunk"}, "YouTube - Microsoft Edge", "Search"),
    ("key", {"keys": "enter"}, "YouTube - Microsoft Edge", ""),
    ("click", {"x": 1, "y": 1}, "Blender", "File"),
    ("click", {"x": 1, "y": 1}, "YouTube", "Your profile"),
    ("scroll", {"direction": "down"}, "YouTube", ""),
    ("screenshot", {}, "", ""),
    ("type", {"text": "my phone is 555 1234"}, "Notepad", ""),
])
def test_everyday_things_dont(action, args, window, aimed):
    assert safety.check_computer(action, args, window, aimed) is None


def test_card_check_ignores_ordinary_long_numbers():
    assert safety.has_card_number("4242424242424242") and not safety.has_card_number("1234567890123456")


@pytest.mark.parametrize("action,args,asks", [("open", {"path": "C:/x/setup.exe"}, True), ("write_text", {"path": "C:/x/run.bat"}, True), ("move", {"source": "a.txt", "destination": "b.ps1"}, True),
                                               ("open", {"path": "C:/x/photo.png"}, False), ("write_text", {"path": "C:/x/notes.txt"}, False)])
def test_files_that_run_things(action, args, asks):
    assert bool(safety.check_file(action, args)) == asks


def test_making_a_cup_is_fine_but_reaching_out_of_blender_isnt():
    assert safety.check_tool("mcp__Blender__execute_blender_code", {"code": "import bpy\nbpy.ops.mesh.primitive_cylinder_add()"}) is None
    assert safety.check_tool("mcp__Blender__execute_blender_code", {"code": "import subprocess; subprocess.run('del /s C:')"})
    assert safety.check_tool("mcp__Files__run_command", {"cmd": "ls"})
    assert safety.check_tool("mcp__Weather__get_forecast", {"city": "Paris"}) is None


# -- through both real servers ------------------------------------------------------------------------
def test_the_host_can_sign_in_on_the_laptop_and_nobody_else_can(stack):
    """Sign-in on the canvas server asks the control server, which holds the accounts."""
    import asyncio
    import os

    import httpx
    from test_remote_users import HOST_NAME, HOST_PASSWORD
    from app.main import _is_the_host
    control, base, _ = stack
    control.accounts.create_account("JustAUser", "a-long-enough-password")
    assert asyncio.run(_is_the_host(HOST_NAME, HOST_PASSWORD)) is True
    assert asyncio.run(_is_the_host(HOST_NAME, "wrong")) is False
    assert asyncio.run(_is_the_host("JustAUser", "a-long-enough-password")) is False  # a real account, but not the host's
    assert httpx.post(f"{base}/internal/check-host", json={"username": HOST_NAME, "password": HOST_PASSWORD}).status_code == 403  # without the shared secret
    token = {"X-Internal-Token": os.environ["CW_INTERNAL_TOKEN"]}
    assert httpx.post(f"{base}/internal/firewall", json={}, headers=token).json()["home_network"] is True
    assert httpx.post(f"{base}/internal/firewall", json={}).status_code == 403


def test_the_phone_side_still_reaches_the_canvas_server_with_sign_in_on(stack, monkeypatch):
    """The control server proves who it is, so turning sign-in on doesn't cut the phone off."""
    import httpx
    from test_remote_users import HOST_NAME, HOST_PASSWORD
    _, base, _ = stack
    canvas = base  # through the control server
    client = httpx.Client(base_url=canvas, timeout=20)
    assert client.post("/api/auth/login", json={"username": HOST_NAME, "password": HOST_PASSWORD}).status_code == 200
    monkeypatch.setattr(signin, "REQUIRED", True)
    assert client.get("/api/me/prefs").status_code == 200
    direct = httpx.get(os.environ["CANVAS_API_BASE_URL"] + "/api/me/prefs", timeout=20)
    assert direct.status_code == 401  # and going around it doesn't work


# -- staying signed in ---------------------------------------------------------------------------------------
def test_staying_signed_in_survives_closing_and_a_restart(guarded, tmp_path):
    signin.sessions.load(tmp_path / "s.json")
    guarded.post("/api/auth/signin", json={"username": "host", "password": "the password"})
    token = guarded.cookies[signin.COOKIE]
    reply = guarded.post("/api/auth/stay")
    assert reply.status_code == 200 and "max-age" in reply.headers["set-cookie"].lower() and "httponly" in reply.headers["set-cookie"].lower()
    assert token not in (tmp_path / "s.json").read_text("utf-8")  # only a fingerprint is on disk
    signin.sessions.end_unremembered()  # the window closing
    assert guarded.get("/api/secret").status_code == 200
    fresh = signin.Sessions()  # the app restarting
    fresh.load(tmp_path / "s.json")
    assert fresh.valid(token) and not fresh.valid("made-up")
    signin.sessions.path = None


def test_without_choosing_to_stay_closing_signs_out(guarded):
    guarded.post("/api/auth/signin", json={"username": "host", "password": "the password"})
    signin.sessions.end_unremembered()
    assert guarded.get("/api/secret").status_code == 401


def test_stay_needs_a_real_session(guarded):
    assert guarded.post("/api/auth/stay").status_code == 401
    assert guarded.post("/api/auth/stay", cookies={signin.COOKIE: "made-up"}).status_code == 401


def test_a_remembered_session_runs_out(tmp_path):
    box = signin.Sessions()
    box.load(tmp_path / "s.json")
    token = box.new()
    box.remember(token)
    box.remembered[signin._fingerprint(token)] = 0
    assert not box.valid(token) and not box.remembered


def test_signing_out_really_ends_it_and_shuts_down(tmp_path, monkeypatch):
    import asyncio
    from fastapi import FastAPI
    monkeypatch.setattr(signin, "REQUIRED", True)
    signin.sessions.end_all()
    signin.sessions.wrong.clear()
    signin.sessions.load(tmp_path / "s.json")
    stopped = []

    async def right(name, password):
        return True

    async def shut_down():
        stopped.append(True)
    app = FastAPI()
    app.add_middleware(signin.SignInRequired)
    app.include_router(signin.build_router(right, Path(signin.__file__).with_name("signin.html"), shut_down))

    @app.get("/api/secret")
    async def secret():
        return {"ok": True}
    client = TestClient(app, follow_redirects=False)
    client.post("/api/auth/signin", json={"username": "h", "password": "p"})
    token = client.cookies[signin.COOKIE]
    client.post("/api/auth/stay")
    assert client.post("/api/auth/exit").status_code == 200
    assert not (tmp_path / "s.json").exists() and not signin.sessions.valid(token)
    assert client.get("/api/secret", cookies={signin.COOKIE: token}).status_code == 401
    assert client.post("/internal/sign-everyone-out").status_code == 401  # not for just anyone
    signin.sessions.path = None
