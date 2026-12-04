"""Gmail names and the browser link use the connected mailbox without granting approval access."""
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app import signin
from app.gmail import assistant_search, requested_search
from app.gmail_browser import BrowserLink, build_browser_router
from app.gmail_review import build_review_router
from app.profiles import Profiles, addressed_agent


def test_gmail_mentions_resolve_to_the_requested_profile(tmp_path):
    profiles = Profiles(tmp_path / "agents.json")
    for words, name in (("Hey, @Nova. Hey, can you please check my Gmail real quick?", "Nova"),
                        ("Hey at Ledger, check my Gmail", "Ledger"),
                        ("@Mail check my inbox", "Mail")):
        profile, query = addressed_agent(words, profiles.agents)
        assert profile["name"] == name
        assert requested_search(query) == ("", False)
    assert assistant_search("Any important emails?") == ("", True)
    assert assistant_search("Find my last invoice") == ("last invoice", False)
    assert Profiles(profiles.path).get("mail")["computer"] is False


def test_browser_manifest_uses_the_pinned_extension_origin():
    folder = Path(__file__).resolve().parents[2] / "gmail-browser"
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()
    app_id = digest[:32].translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
    assert signin.GMAIL_BROWSER_ORIGIN == "chrome-extension://" + app_id
    assert manifest["content_scripts"][0]["matches"] == ["https://mail.google.com/mail/*"]
    assert manifest["host_permissions"] == ["http://127.0.0.1/*"]


@pytest.mark.skipif(sys.platform != "win32", reason="The browser link uses Windows DPAPI")
def test_browser_pairing_is_origin_bound_revocable_and_cannot_approve(tmp_path, monkeypatch):
    from app.main import SameMachineOnly

    monkeypatch.setattr(signin, "REQUIRED", True)
    monkeypatch.setattr(signin, "sessions", signin.Sessions())
    profiles = Profiles(tmp_path / "profiles.json")
    linked = BrowserLink(tmp_path / "browser.dpapi")
    gmail = AsyncMock()
    gmail.search.return_value = {"results": [{"subject": "Mock invoice"}], "errors": [], "more": False}
    review = AsyncMock()
    review.discuss.return_value = {"review": {"state": "pending", "body": "I confirm Thursday."}}
    app = FastAPI()
    app.add_middleware(signin.SignInRequired)
    app.add_middleware(SameMachineOnly)
    app.include_router(build_browser_router(linked, gmail, review, profiles, tmp_path))
    app.include_router(build_review_router(review))
    origin = {"Origin": signin.GMAIL_BROWSER_ORIGIN}

    async def run():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 8000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as desktop, \
                httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as browser:
            pair_path = "/api/gmail/browser/pair"
            chat_path = "/api/gmail/browser/chat"
            assert (await desktop.post("/api/gmail/browser-setup", json={"action": "code"})).status_code == 401
            desktop.cookies.set(signin.COOKIE, signin.sessions.new())
            code = (await desktop.post("/api/gmail/browser-setup", json={"action": "code"})).json()["code"]
            assert (await browser.post(pair_path, headers={"Origin": "https://mail.google.com"}, json={"code": code})).status_code == 403
            assert (await browser.post(chat_path, headers=origin, json={"text": "@Nova check my Gmail"})).status_code == 401
            token = (await browser.post(pair_path, headers=origin, json={"code": code})).json()["token"]
            assert token.encode() not in linked.path.read_bytes()
            assert (await browser.post(pair_path, headers=origin, json={"code": code})).status_code == 403
            headers = {**origin, "Authorization": "Bearer " + token}
            answer = await browser.post(chat_path, headers=headers, json={"text": "@Nova check my Gmail real quick"})
            assert answer.json()["agent"] == {"id": "nova", "name": "Nova"}
            gmail.search.assert_awaited_once_with("in:inbox", "", False)
            draft = await browser.post(chat_path, headers=headers, json={"text": "@Ledger please reply that Thursday works",
                "account": "qa@example.test", "message": "sample01"})
            assert draft.json()["review"]["state"] == "pending"
            selected = review.discuss.await_args.args[0]
            assert selected.agent == "ledger" and selected.intent == "reply" and selected.message == "sample01"
            assert (await browser.post("/api/gmail/reviews/pending", headers=headers | {"X-Shared-Canvas-Review": "1"},
                                      json={"decision": "approve"})).status_code == 403
            assert review.decide.await_count == 0
            await desktop.post("/api/gmail/browser-setup", json={"action": "unpair"})
            assert (await browser.post(chat_path, headers=headers, json={"text": "@Mail inbox"})).status_code == 401

    asyncio.run(run())
