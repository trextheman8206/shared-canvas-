"""Exercise the real auth adapters with synthetic stores rather than app startup or user files."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import Response
from fastapi.testclient import TestClient

from app import chat_shares

ALICE = "a" * 32
BOB = "b" * 32
PHONE_HOST = "f" * 32
PUBLIC = "http://mobile.test:8765"
A = "a" * 12
B = "b" * 12
PRIVATE = "c" * 12
ROOT = Path(__file__).resolve().parents[2]
SHARE_PATH = "/api/me/chat-shares/"


def load_source(path, names, scope):
    """Compile only audited production functions; never import live main.py or initialize its stores."""
    source = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    targets = [n for n in source.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    assert len(targets) == len(names)
    for n in targets:
        n.decorator_list = []
    env = {"Request": Request, "HTTPException": HTTPException, "Depends": Depends, "Response": Response, "re": re, **scope}
    exec(compile(ast.Module(body=targets, type_ignores=[]), str(path), "exec"), env)
    return env


@pytest.fixture()
def fixture(tmp_path):
    calls = []
    rows = {(ALICE, A): [{"role": "user", "content": "share this synthetic text"},
                         {"role": "assistant", "content": "keep this private"},
                         {"role": "tool", "content": "internal only"}],
            (BOB, B): [{"role": "user", "content": "other guest"}],
            (ALICE, PRIVATE): [{"role": "user", "content": "private-mode test"}]}

    def book(actor):
        def read(cid):
            calls.append((actor, cid))
            return rows[actor, cid]
        def get(cid):
            if (actor, cid) not in rows:
                raise KeyError(cid)
            return {"private": cid == PRIVATE}
        return SimpleNamespace(get=get, messages=read)

    signin = SimpleNamespace(from_our_server=lambda supplied: supplied == "fixture-token",
                             COOKIE="fixture_session", sessions=SimpleNamespace(valid=lambda value: value == "local-owner"))
    canvas_scope = load_source(ROOT / "backend/app/main.py", {"_share_viewer", "_owned_share_messages"}, {
        "chat_shares": chat_shares, "signin": signin, "chats": SimpleNamespace(book=book), "PHONE_HOST": PHONE_HOST,
    })
    canvas = FastAPI()
    canvas.include_router(chat_shares.build_router(chat_shares.Snapshots(tmp_path / "fixture.sqlite3"),
                                                   canvas_scope["_share_viewer"], canvas_scope["_owned_share_messages"]))

    @dataclass
    class Principal:
        role: str
        user_id: str = ""

    async def authenticated(request: Request):
        caller = request.headers.get("Authorization")
        if caller == "test-host":
            return Principal("host")
        if caller in ("test-" + ALICE, "test-" + BOB):
            return Principal("user", caller[5:])
        raise HTTPException(401, "Sign in to continue.")

    class InProcessRelay:
        def __call__(self, *args, **kwargs):
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=canvas, client=("127.0.0.1", 55555)), *args, **kwargs)

    mobile_scope = load_source(ROOT / "control_mesh/backend/main.py", {"me_proxy"}, {
        "Principal": Principal, "authenticated": authenticated, "CANVAS_API_BASE": "http://127.0.0.1:8000",
        "canvas_headers": lambda headers: {**headers, "X-Internal-Token": "fixture-token"},
        "httpx": SimpleNamespace(AsyncClient=InProcessRelay(), HTTPError=httpx.HTTPError),
    })
    mobile = FastAPI()
    mobile.add_api_route("/api/me/{path:path}", mobile_scope["me_proxy"], methods=["GET", "POST", "DELETE"])
    with TestClient(mobile, base_url=PUBLIC) as mobile_client, \
            TestClient(canvas, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 55556)) as local_client:
        yield mobile_client, local_client, calls, rows


def mobile_call(client, method, path, who, **kwargs):
    headers = {"Authorization": "test-" + who, "Origin": PUBLIC, "Sec-Fetch-Site": "same-origin",
               "X-Canvas-Share-Intent": "1", **kwargs.pop("headers", {})}
    return client.request(method, SHARE_PATH + path, headers=headers, **kwargs)


def test_mobile_proxy_and_backend_both_enforce_roles_and_ownership(fixture):
    m, c, calls, rows = fixture
    assert mobile_call(m, "GET", "ready", "host").json() == {"mode": "host", "version": 1}
    assert mobile_call(m, "GET", "ready", ALICE).json() == {"mode": "guest", "version": 1}
    assert mobile_call(m, "GET", "received/" + ALICE, "host").json() == {"shares": []}
    assert mobile_call(m, "GET", "received/" + ALICE, ALICE, headers={"X-Canvas-Share-Actor": "host"}).status_code == 403
    assert mobile_call(m, "POST", "preview", ALICE, json={"chat_id": PRIVATE}).status_code == 404
    assert mobile_call(m, "POST", "preview?actor=" + BOB, ALICE, json={"chat_id": B}).status_code == 404
    assert mobile_call(m, "POST", "preview", "host", json={"chat_id": A}).status_code == 403
    assert calls == []
    response = mobile_call(m, "POST", "preview?actor=host", ALICE, json={"chat_id": A}, headers={"X-Canvas-Share-Actor": "host"})
    assert response.status_code == 200
    token = response.json()["token"]
    confirm = {"token": token, "chosen": [0], "acknowledge": True}
    assert mobile_call(m, "POST", "confirm", BOB, json=confirm).status_code == 404
    result = mobile_call(m, "POST", "confirm", ALICE, json=confirm)
    assert result.status_code == 201
    assert result.headers["cache-control"] == "no-store"
    rows[ALICE, A].append({"role": "user", "content": "new private synthetic text"})
    got, = mobile_call(m, "GET", "received/" + ALICE, "host").json()["shares"]
    assert got["messages"] == [{"role": "user", "text": "share this synthetic text"}]
    assert len(calls) == 1  # no host resolution of the original chat
    ident = result.json()["id"]
    assert mobile_call(m, "DELETE", ident, BOB).status_code == 404
    assert mobile_call(m, "DELETE", ident, ALICE).status_code == 200
    assert mobile_call(m, "GET", "received/" + ALICE, "host").json() == {"shares": []}


def test_canvas_requires_attested_relay_or_verified_loopback_host_session(fixture):
    _, c, calls, _ = fixture
    route = SHARE_PATH + "received/" + ALICE
    assert c.get(route, headers={"X-Canvas-Share-Actor": "host"}).status_code == 403
    assert c.get(route, headers={"X-Internal-Token": "fixture-token"}).status_code == 401
    assert c.get(route + "?actor=host", headers={"Cookie": "fixture_session=local-owner"}).status_code == 403
    assert c.get(route, headers={"Cookie": "fixture_session=local-owner"}).json() == {"shares": []}
    assert c.get(route, headers={"X-Internal-Token": "fixture-token", "X-Canvas-Share-Actor": PHONE_HOST}).status_code == 403
    assert calls == []


def test_csrf_and_non_allowlisted_paths_are_refused_before_chat_read(fixture):
    m, _, calls, _ = fixture
    assert mobile_call(m, "POST", "preview", ALICE, headers={"Origin": "https://other.example"},
                       json={"chat_id": A}).status_code == 403
    assert mobile_call(m, "POST", "preview", ALICE, headers={"X-Canvas-Share-Intent": ""},
                       json={"chat_id": A}).status_code == 403
    assert mobile_call(m, "POST", "preview", ALICE, headers={"Sec-Fetch-Site": "cross-site"},
                       json={"chat_id": A}).status_code == 403
    assert mobile_call(m, "POST", "preview/other", ALICE, json={"chat_id": A}).status_code == 403
    assert calls == []

