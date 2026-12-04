"""Tests for backend/app/code_verify.py."""
from __future__ import annotations

import pytest

from app.code_verify import Verifier, categorize


def test_categorize():
    assert categorize("make a 3d cube", "<script>new THREE.BoxGeometry(1,1,1)</script>") == "threejs"
    assert categorize("build a snake game", "<!doctype html><html><body>score</body></html>") == "game"
    assert categorize("spinners", "<style>@keyframes spin { to { transform: rotate(360deg); } }</style>") == "css-animation"
    assert categorize("grid cards", "<style>.g{display:grid}</style><script>const x=1;</script>") == "css-layout"
    assert categorize("notes app", "<style>body{color:#fff}</style><script>localStorage.setItem('a','b')</script>") == "together"
    assert categorize(
        "habit tracker",
        "<style>@keyframes pop{to{transform:scale(1)}}</style><script>let score=0;localStorage.setItem('h','1')</script>",
    ) == "together"
    assert categorize("unit converter", "<!doctype html><html><body><input id=x></body></html>") == "html-app"


@pytest.fixture(scope="module")
def verifier():
    try:
        v = Verifier()
        v._ensure_browser()
    except Exception as exc:
        pytest.skip(f"Headless Edge/Playwright unavailable: {exc}")
    yield v
    v.close()


def test_good_html_passes(verifier):
    html = """<!doctype html><html><body style="margin:0;background:#111;color:#fff;font-family:sans-serif;padding:24px">
    <div style="background:#1e293b;padding:24px;border-radius:12px;border:1px solid #334155">
      <h1 style="margin:0 0 12px">Hello Canvas</h1>
      <p style="margin:0 0 16px;color:#cbd5e1">Interactive card content with visible UI elements.</p>
      <button style="padding:10px 18px;background:#6d5efc;color:#fff;border:0;border-radius:6px" onclick="document.querySelector('h1').textContent='Clicked'">Go</button>
    </div>
    <script>console.assert(1 + 1 === 2, 'math');</script>
    </body></html>"""
    res = verifier.verify_html(html, "html")
    assert res["ok"] is True, res
    assert res["blank"] is False
    assert res["errors"] == []


def test_throwing_script_fails(verifier):
    html = """<!doctype html><html><body><h1>Hi</h1><script>throw new Error("boom");</script></body></html>"""
    res = verifier.verify_html(html, "html")
    assert res["ok"] is False
    assert any("runtime_errors" in r for r in res["reasons"])


def test_console_assert_false_fails(verifier):
    html = """<!doctype html><html><body><h1>Assert</h1><script>console.assert(false, "broken invariant");</script></body></html>"""
    res = verifier.verify_html(html, "html")
    assert res["ok"] is False
    assert any("runtime_errors" in r for r in res["reasons"])


def test_blank_white_page_fails(verifier):
    html = """<!doctype html><html><body style="background:#ffffff;margin:0"></body></html>"""
    res = verifier.verify_html(html, "html")
    assert res["ok"] is False
    assert res["blank"] is True


def test_external_image_fails(verifier):
    html = """<!doctype html><html><body><h1>Img</h1><img src="https://example.com/pixel.png"></body></html>"""
    res = verifier.verify_html(html, "html")
    assert res["ok"] is False
    assert any("external_requests" in r for r in res["reasons"])


def test_static_threejs_fails_animation(verifier):
    html = """<!doctype html><html><body style="margin:0;background:#101018">
    <canvas id="c" width="320" height="240"></canvas>
    <script>
      const ctx = document.getElementById('c').getContext('2d');
      ctx.fillStyle = '#4f46e5';
      ctx.fillRect(40, 40, 160, 120);
    </script></body></html>"""
    res = verifier.verify_html(html, "threejs")
    assert res["ok"] is False
    assert res["animated"] is False
    assert any("static_threejs" in r for r in res["reasons"])


def test_localstorage_works(verifier):
    html = """<!doctype html><html><body style="margin:0;background:#111;color:#fff;font-family:sans-serif;padding:24px">
    <div id="card" style="background:#1e293b;padding:24px;border-radius:12px">Stored</div>
    <script>
      localStorage.setItem('sc_test', '42');
      document.getElementById('card').textContent = 'Value: ' + localStorage.getItem('sc_test');
      console.assert(localStorage.getItem('sc_test') === '42', 'storage');
    </script>
    </body></html>"""
    res = verifier.verify_html(html, "html")
    assert res["ok"] is True, res
    assert res["errors"] == []
