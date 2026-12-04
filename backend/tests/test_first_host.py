"""A brand-new install has no host account. The sign-in page makes one, on the laptop only, and only the first time."""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "control_mesh"))

from app import signin  # noqa: E402
from backend.accounts import AccountAccessError, AccountStore  # noqa: E402


@pytest.fixture()
def store(tmp_path):
    return AccountStore(tmp_path / "users.sqlite3")


def _app(store, monkeypatch):
    monkeypatch.setattr(signin, "REQUIRED", True)
    signin.sessions.end_all()
    signin.sessions.wrong.clear()
    app = FastAPI()
    app.add_middleware(signin.SignInRequired)

    async def right(name, password):
        try:
            return store.authenticate(name, password)["role"] == "host"
        except AccountAccessError:
            return False

    async def first_host(body):  # what the control server's /internal/first-host does
        if body.get("check"):
            return {"needed": not store.has_host()}
        try:
            return {"ok": True, "username": store.create_first_host(body["username"], body["password"])["username"]}
        except AccountAccessError as exc:
            return {"ok": False, "error": str(exc)}
    app.include_router(signin.build_router(right, Path(signin.__file__).with_name("signin.html"), None, first_host=first_host))

    @app.get("/api/secret")
    async def secret():
        return {"ok": True}
    return app


def test_the_laptop_makes_its_host_and_is_signed_in(store, monkeypatch):
    laptop = TestClient(_app(store, monkeypatch), client=("127.0.0.1", 50000))
    assert laptop.get("/api/auth/state").json()["setup"] is True
    made = laptop.post("/api/auth/setup", json={"username": "owner", "password": "a good password"})
    assert made.status_code == 200 and made.json()["username"] == "owner"
    assert laptop.get("/api/secret").status_code == 200  # signed straight in
    assert laptop.get("/api/auth/state").json()["setup"] is False
    assert store.authenticate("owner", "a good password")["role"] == "host"


def test_only_the_first_host_can_be_made_this_way(store, monkeypatch):
    store.set_host("owner", "a good password")
    laptop = TestClient(_app(store, monkeypatch), client=("127.0.0.1", 50000))
    taken = laptop.post("/api/auth/setup", json={"username": "intruder", "password": "another password"})
    assert taken.status_code == 400
    assert store.host_username() == "owner"
    assert laptop.get("/api/secret").status_code == 401


def test_another_device_can_never_claim_a_new_laptop(store, monkeypatch):
    phone = TestClient(_app(store, monkeypatch), client=("192.168.0.50", 50000), base_url="http://192.168.0.105")
    assert phone.get("/api/auth/state").json()["setup"] is False
    assert phone.post("/api/auth/setup", json={"username": "phone", "password": "a good password"}).status_code == 403
    assert not store.has_host()


def test_a_weak_password_is_turned_away(store, monkeypatch):
    laptop = TestClient(_app(store, monkeypatch), client=("127.0.0.1", 50000))
    bad = laptop.post("/api/auth/setup", json={"username": "owner", "password": "short"})
    assert bad.status_code == 400 and "characters" in bad.json()["detail"]
    assert not store.has_host()
