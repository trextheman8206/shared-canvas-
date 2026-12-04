"""Your own devices: Tailscale's report, signing in with a code, connecting with a code or your own key."""
import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from app.remote import RemoteAccess, read_status
from test_people_e2e import user_client
from test_remote_users import host_client

TOKEN = {"X-Internal-Token": os.environ.get("CW_INTERNAL_TOKEN", "test-internal-token")}


def test_reading_tailscales_report():
    found = read_status({"BackendState": "Running", "Self": {"DNSName": "my-laptop.tail1.ts.net.", "TailscaleIPs": ["100.1.2.3"]},
                         "Peer": {"a": {"HostName": "Old PC", "OS": "windows", "Online": False}, "b": {"HostName": "My phone", "OS": "android", "Online": True}}}, "8765")
    assert found["connected"] and found["address"] == "http://my-laptop.tail1.ts.net:8765" and found["name"] == "my-laptop"
    assert [p["name"] for p in found["peers"]] == ["My phone", "Old PC"], "what's online comes first"
    signed_out = read_status({"BackendState": "NeedsLogin", "AuthURL": "https://login.tailscale.com/a/x"}, "8765")
    assert not signed_out["connected"] and signed_out["address"] == "" and signed_out["login_url"].endswith("/a/x")


def test_without_tailscale_it_says_where_to_get_it(monkeypatch):
    monkeypatch.setattr("app.remote.find_tailscale", lambda: None)
    found = asyncio.run(RemoteAccess().status())
    assert not found["installed"] and found["install_url"].startswith("https://tailscale.com")


def test_a_public_tunnel_still_cant_make_accounts(stack):
    _, base, _ = stack
    no = httpx.post(f"{base}/api/auth/register", json={"username": "strangerB", "password": "a-long-password-1"}, headers={"cf-connecting-ip": "198.51.100.7"})
    assert no.status_code == 403
    assert httpx.post(f"{base}/api/auth/register", json={"username": "neighbourB", "password": "a-long-password-1"}).status_code == 200


def test_sign_in_with_a_code_works_once_and_only_from_the_app(stack):
    control, base, _ = stack
    host_client(base)  # makes sure there's a host account
    assert httpx.post(f"{base}/internal/signin-code").status_code == 403, "only the app itself can make one"
    assert httpx.post(f"{base}/internal/signin-code", headers={"X-Internal-Token": "wrong"}).status_code == 403
    code = httpx.post(f"{base}/internal/signin-code", headers=TOKEN).json()
    assert code["seconds"] <= 120
    phone = httpx.Client(base_url=base)
    used = phone.post("/api/auth/qr", json={"token": code["token"]})
    assert used.status_code == 200 and used.json()["role"] == "host"
    assert phone.get("/api/me/prefs").status_code == 200, "that phone is signed in now"
    assert httpx.post(f"{base}/api/auth/qr", json={"token": code["token"]}).status_code == 401, "it only works once"
    assert httpx.post(f"{base}/api/auth/qr", json={"token": "guess"}, headers={"X-Forwarded-For": "203.0.113.50"}).status_code == 401


def test_an_old_sign_in_code_has_run_out(stack, monkeypatch):
    from backend import main as control_main
    _, base, _ = stack
    code = httpx.post(f"{base}/internal/signin-code", headers=TOKEN).json()["token"]
    control_main.signin_codes[code] = 0
    assert httpx.post(f"{base}/api/auth/qr", json={"token": code}, headers={"X-Forwarded-For": "203.0.113.51"}).status_code == 401


def test_your_own_key_connects_a_device_to_your_account(stack):
    control, base, _ = stack
    alice, alice_id = user_client(control, base, "keyA")
    assert alice.post("/api/devices/key", json={"key": "short"}).status_code == 400
    key = "my-own-long-connect-key"
    assert alice.post("/api/devices/key", json={"key": key}).json()["has_key"]
    assert alice.get("/api/devices/key").json()["has_key"]
    saved = Path(control.device_book.path).with_name("device_keys.json").read_text("utf-8")
    assert key not in saved, "only a hash is kept"
    paired = httpx.post(f"{base}/device/pair", json={"code": key, "name": "My phone"})
    assert paired.status_code == 200, paired.text
    assert control.device_book.items[paired.json()["device_id"]]["owner"] == alice_id
    assert control.device_book.owner_of_key("not-the-right-key-at-all") is None
    assert alice.post("/api/devices/key", json={"key": ""}).status_code == 200
    assert control.device_book.owner_of_key(key) is None, "a removed key stops working"


def test_a_user_cant_reach_the_hosts_key(stack):
    """The route people's requests pass through is /api/me/. The host's key must not be under it."""
    control, base, _ = stack
    alice, _ = user_client(control, base, "keyB")
    assert alice.post("/api/me/device_key", json={"key": "attacker-chosen-key-1"}).status_code in (404, 405)
    assert alice.post("/internal/device-key", json={"key": "attacker-chosen-key-1"}).status_code == 403
    assert httpx.post(f"{base}/internal/device-key", json={"key": "attacker-chosen-key-1"}).status_code == 403
    assert not control.device_book.has_key("host")


def test_the_page_a_scanned_code_lands_on(stack):
    control, base, _ = stack
    alice, _ = user_client(control, base, "joinA")
    code = alice.post("/api/devices/code").json()["code"]
    page = httpx.get(f"{base}/device/join", params={"code": code})
    assert page.status_code == 200 and "sharedcanvas://pair?server=" in page.text and code in page.text
    assert httpx.get(f"{base}/device/join", params={"code": "<script>"}).status_code == 422
    sneaky = httpx.get(f"{base}/device/join", params={"code": code}, headers={"Host": 'evil"><script>x</script>'})
    assert "<script>x" not in sneaky.text


def test_the_switches_refuse_other_websites():
    from fastapi.testclient import TestClient
    from app import main
    client = TestClient(main.app)
    for path in ("/api/remote/signin", "/api/remote/connect", "/api/remote/device_key"):
        assert client.post(path, json={"key": "x" * 20}, headers={"Origin": "https://evil.example"}).status_code == 403, path


def test_the_apps_own_pages_are_allowed():
    from fastapi import HTTPException, Request
    from app import main
    make = lambda origin: Request({"type": "http", "headers": [(b"origin", origin.encode())]})  # noqa: E731
    for origin in ("http://localhost:8000", "http://127.0.0.1:8000", "http://localhost"):
        main._this_computer_only(make(origin))
    for origin in ("http://localhost.evil.example", "http://127a0b0c1:8000", "https://evil.example"):
        with pytest.raises(HTTPException):
            main._this_computer_only(make(origin))


def test_blender_is_a_tool_for_the_host_only(stack):
    from app.main import registry
    from app.tools import HOST_ONLY_TOOLS
    assert "sample-blender" in {t["id"] for t in registry.list()}
    assert not ({t["id"] for t in registry.list("a" * 32)} & HOST_ONLY_TOOLS)


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_the_phone_can_scan_a_code_from_a_photo(stack, tmp_path):
    """The real page and the real reader, given a real picture of a code."""
    import segno
    from playwright.sync_api import sync_playwright
    control, base, _ = stack
    alice, _ = user_client(control, base, "scanA")
    code = alice.post("/api/devices/code").json()["code"]
    picture = tmp_path / "code.png"
    segno.make(f"{base}/device/join?code={code}", error="m").save(str(picture), scale=8, border=4)
    wrong = tmp_path / "wrong.png"
    segno.make("https://evil.example/mobile", error="m").save(str(wrong), scale=8, border=4)
    cookies = [{"name": c.name, "value": c.value, "url": base} for c in alice.cookies.jar]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        context.add_cookies(cookies)
        page = context.new_page()
        page.goto(f"{base}/mobile")
        page.wait_for_function("window.jsQR && document.getElementById('scan-photo')")
        page.wait_for_timeout(500)
        page.set_input_files("#scan-photo", str(wrong))
        page.wait_for_function("!document.getElementById('scan-note').hidden")
        assert "isn't one of" in page.text_content("#scan-note"), "a code from elsewhere goes nowhere"
        page.set_input_files("#scan-photo", str(picture))
        page.wait_for_url("**/device/join**", timeout=8000)
        assert "Connect this device" in page.inner_text("body") and code in page.inner_text("body")
        browser.close()


def test_signing_in_by_scanning_in_a_real_browser(stack):
    from playwright.sync_api import sync_playwright
    control, base, _ = stack
    host_client(base)
    code = httpx.post(f"{base}/internal/signin-code", headers=TOKEN).json()["token"]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(f"{base}/mobile?signin={code}")
        page.wait_for_function("!location.search", timeout=8000)
        page.wait_for_timeout(1500)
        assert "signin" not in page.url, "the code leaves the address straight away"
        status = page.evaluate("fetch('/api/me/prefs', {credentials: 'same-origin'}).then((r) => r.status)")
        browser.close()
    assert status == 200
