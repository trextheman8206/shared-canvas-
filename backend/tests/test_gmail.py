import asyncio
import base64
import hashlib
import json
import sys
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI

from app import signin
from app.gmail import Gmail, GmailError, MODIFY, READONLY, _protect, build_router, requested_search


CLIENT = {"installed": {"client_id": "123-sharedcanvas-test.apps.googleusercontent.com",
                        "client_secret": "test_desktop_client_secret", "token_uri": "https://untrusted.invalid/token"}}


@pytest.mark.skipif(sys.platform != "win32", reason="The installed connector uses Windows DPAPI")
def test_credential_storage_is_encrypted(tmp_path):
    path = tmp_path / "gmail.dpapi"
    service = Gmail(path)
    assert service.configure(json.dumps(CLIENT).encode())["configured"]
    service._remember_account("first@example.test", "a-test-refresh-token")
    encrypted = path.read_bytes()
    assert b"a-test-refresh-token" not in encrypted
    assert b"test_desktop_client_secret" not in encrypted
    assert Gmail(path).status()["accounts"] == ["first@example.test"]
    assert "a-test-refresh-token" in _protect(encrypted, encrypt=False).decode()


@pytest.mark.skipif(sys.platform != "win32", reason="The installed connector uses Windows DPAPI")
def test_gmail_search_uses_readonly_requests_for_each_selected_account(tmp_path):
    requests = []

    def google(request):
        requests.append(request)
        if request.url.host == "oauth2.googleapis.com":
            refresh = parse_qs(request.content.decode())["refresh_token"][0]
            return httpx.Response(200, json={"access_token": refresh + "-access", "scope": READONLY})
        assert request.method == "GET" and request.url.host == "gmail.googleapis.com"
        account = request.headers["authorization"].removeprefix("Bearer ").split("-")[0]
        if request.url.path.endswith("/messages"):
            assert request.url.params["q"] == "invoice"
            assert request.url.params["labelIds"] == "IMPORTANT"
            return httpx.Response(200, json={"messages": [{"id": account + "01"}]})
        assert request.url.params["format"] == "metadata"
        return httpx.Response(200, json={"id": account + "01", "threadId": account + "02", "internalDate": "123",
            "labelIds": ["IMPORTANT", "UNREAD"], "payload": {"headers": [{"name": "Subject", "value": account + " invoice"}]}})

    service = Gmail(tmp_path / "gmail.dpapi", transport=httpx.MockTransport(google))
    service.configure(json.dumps(CLIENT).encode())
    service._remember_account("first@example.test", "first-refresh")
    service._remember_account("second@example.test", "second-refresh")
    async def check():
        out = await service.search("invoice", important=True)
        assert not out["errors"] and len(out["results"]) == 2
        assert all(row["important"] and row["unread"] for row in out["results"])
        assert out["results"][1]["url"] == "https://mail.google.com/mail/u/second@example.test/#all/second02"
        out = await service.search("invoice", "second@example.test", important=True)
        assert [row["account"] for row in out["results"]] == ["second@example.test"]
        service.disconnect("second@example.test")
        with pytest.raises(GmailError, match="no longer connected"):
            await service.search("invoice", "second@example.test", important=True)
    asyncio.run(check())
    assert all(r.url.host in ("oauth2.googleapis.com", "gmail.googleapis.com") for r in requests)
    assert sum(r.method == "POST" for r in requests) == 2


@pytest.mark.skipif(sys.platform != "win32", reason="The installed connector uses Windows DPAPI")
def test_loopback_requires_state_and_exchanges_pkce_for_two_accounts(tmp_path):
    current = {}
    exchange = []

    def google(request):
        if request.url.host == "oauth2.googleapis.com":
            params = parse_qs(request.content.decode())
            assert params["grant_type"] == ["authorization_code"]
            assert params["redirect_uri"] == current["redirect_uri"]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(params["code_verifier"][0].encode()).digest())
            assert [challenge.decode().rstrip("=")] == current["code_challenge"]
            assert params["code"] == ["test-authorization-code"]
            exchange.append(request)
            return httpx.Response(200, json={"access_token": "test-access", "refresh_token": "test-refresh",
                                             "scope": READONLY})
        assert request.url.host == "gmail.googleapis.com" and request.url.path.endswith("/profile")
        return httpx.Response(200, json={"emailAddress": f"account{len(exchange)}@example.test"})

    service = Gmail(tmp_path / "gmail.dpapi", transport=httpx.MockTransport(google))
    service.configure(json.dumps(CLIENT).encode())

    async def check():
        async with httpx.AsyncClient(trust_env=False, timeout=5) as browser:
            for n in (1, 2):
                authorize = urlsplit(service.begin(lambda: True))
                current.update(parse_qs(authorize.query))
                assert authorize.netloc == "accounts.google.com"
                assert current["scope"] == [READONLY] and current["code_challenge_method"] == ["S256"]
                assert current["access_type"] == ["offline"]
                callback = current["redirect_uri"][0]
                assert urlsplit(callback).hostname == "127.0.0.1"
                bad = await browser.get(callback, params={"state": "wrong", "code": "test-authorization-code"})
                assert bad.status_code == 400 and len(exchange) == n - 1
                good = await browser.get(callback, params={"state": current["state"][0], "code": "test-authorization-code"})
                assert good.status_code == 200 and "test-authorization-code" not in good.text
                await asyncio.wait_for(service._connection, 5)
                assert not service.status()["problem"]
        assert service.status()["accounts"] == ["account1@example.test", "account2@example.test"]

    asyncio.run(check())


def test_gmail_routes_require_a_local_browser_session(tmp_path, monkeypatch):
    monkeypatch.setattr(signin, "REQUIRED", True)
    monkeypatch.setattr(signin, "sessions", signin.Sessions())
    app = FastAPI()
    app.include_router(build_router(Gmail(tmp_path / "credentials")))

    async def check():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 8000))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            assert (await client.get("/api/gmail", headers={"X-Internal-Token": "relay"})).status_code == 403
            client.cookies.set(signin.COOKIE, signin.sessions.new())
            response = await client.get("/api/gmail")
            assert response.json()["accounts"] == [] and response.headers["cache-control"] == "no-store"

    asyncio.run(check())


@pytest.mark.skipif(sys.platform != "win32", reason="The installed connector uses Windows DPAPI")
def test_google_denial_and_account_scoped_permission_upgrade(tmp_path):
    selected = "right@example.test"
    actual = "other@example.test"
    exchanges = []

    def google(request):
        if request.url.host == "oauth2.googleapis.com":
            exchanges.append(request)
            return httpx.Response(200, json={"access_token": "review-access", "refresh_token": "review-refresh", "scope": MODIFY})
        assert request.url.path.endswith("/profile")
        return httpx.Response(200, json={"emailAddress": actual})

    service = Gmail(tmp_path / "gmail.dpapi", transport=httpx.MockTransport(google))
    service.configure(json.dumps(CLIENT).encode())
    service._remember_account(selected, "old-refresh")

    async def check():
        nonlocal actual
        async with httpx.AsyncClient(trust_env=False, timeout=5) as browser:
            auth = parse_qs(urlsplit(service.begin(lambda: True)).query)
            denial = await browser.get(auth["redirect_uri"][0], params={"state": auth["state"][0], "error": "access_denied"})
            assert denial.status_code == 200
            await asyncio.wait_for(service._connection, 5)
            assert "Test users" in service.status()["problem"] and not exchanges
            for n in (1, 2):
                auth = parse_qs(urlsplit(service.begin(lambda: True, selected)).query)
                assert auth["scope"] == [MODIFY] and auth["login_hint"] == [selected]
                await browser.get(auth["redirect_uri"][0], params={"state": auth["state"][0], "code": "test-authorization"})
                await asyncio.wait_for(service._connection, 5)
                assert len(exchanges) == n
                if n == 1:
                    assert "different account" in service.status()["problem"]
                    assert service.status()["review_accounts"] == []
                    assert service.status()["accounts"] == [selected]
                    actual = selected
            assert service.status()["review_accounts"] == [selected]
            assert service.credential(selected, review=True)["connection"]

    asyncio.run(check())


def test_gmail_chat_intent_is_read_only():
    assert requested_search("Can you find the email about my invoice?") == ("my invoice", False)
    assert requested_search("Show me my important unread emails") == ("is:unread", True)
    assert requested_search("Find my latest email from a@example.test") == ('from:"a@example.test"', False)
    assert requested_search("Send an email to a@example.test") is None
