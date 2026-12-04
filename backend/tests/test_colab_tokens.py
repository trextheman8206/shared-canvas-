"""Hugging Face tokens for the Colab panel: saved from outside the app, the running app sees them and never undoes them."""
import importlib.util
import os
import time
from pathlib import Path

import httpx

from app import colab

ROOT = Path(__file__).resolve().parents[2]
REAL_CLIENT = httpx.Client
GOOD = "hf_" + "A1b2C3d4E5" * 3 + "xyzw"


def test_a_token_saved_by_another_process_is_seen_and_kept(tmp_path):
    app_side = colab.Credentials(tmp_path / "colab.dpapi")
    app_side.save(refresh="r1", account="me@example.com")
    outside = colab.Credentials(tmp_path / "colab.dpapi")
    outside.save(hf_read=GOOD)
    later = time.time() + 5
    os.utime(tmp_path / "colab.dpapi", (later, later))  # some filesystems keep coarse times
    assert app_side.status()["hf_read_token"] is True
    app_side.save(refresh="r2")  # the app saving something else afterwards keeps the token
    again = colab.Credentials(tmp_path / "colab.dpapi").load()
    assert again["hf_read"] == GOOD and again["refresh"] == "r2"


def load_script():
    spec = importlib.util.spec_from_file_location("save_hf_tokens", ROOT / "save_hf_tokens.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_hub(role="fineGrained", can_see=True, valid=True):
    def handler(request):
        if not valid:
            return httpx.Response(401, json={"error": "Invalid credentials"})
        if request.url.path == "/api/whoami-v2":
            return httpx.Response(200, json={"name": "T-man-66", "auth": {"accessToken": {"role": role}}})
        return httpx.Response(200 if can_see else 404, json={})
    return lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw)


def test_script_checks_tokens_with_hugging_face(monkeypatch, capsys):
    script = load_script()
    monkeypatch.setattr(script.httpx, "Client", fake_hub())
    assert script.check(GOOD, "read") is None
    monkeypatch.setattr(script.httpx, "Client", fake_hub(valid=False))
    assert "isn't valid" in script.check(GOOD, "read")
    monkeypatch.setattr(script.httpx, "Client", fake_hub(can_see=False))
    assert "can't read" in script.check(GOOD, "read")
    monkeypatch.setattr(script.httpx, "Client", fake_hub(role="read"))
    assert "read-only" in script.check(GOOD, "write")
    assert GOOD not in capsys.readouterr().out  # the token itself is never printed


def test_script_saves_a_pasted_token_and_rejects_a_token_name(monkeypatch, tmp_path, capsys):
    script = load_script()
    monkeypatch.setattr(script.httpx, "Client", fake_hub())
    answers = iter(["sorrel-read", "  " + GOOD[:20] + "\n" + GOOD[20:] + " "])
    monkeypatch.setattr(script.getpass, "getpass", lambda prompt="": next(answers))
    creds = colab.Credentials(tmp_path / "colab.dpapi")
    script.ask("read", creds)
    out = capsys.readouterr().out
    assert "isn't a Hugging Face token" in out and "saved" in out and GOOD not in out
    assert colab.Credentials(tmp_path / "colab.dpapi").load()["hf_read"] == GOOD
