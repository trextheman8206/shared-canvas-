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
        v.ready()
    except Exception as exc:
        pytest.skip(f"sc-shot unavailable: {exc}")
    yield v
    v.close()


def test_missing_checker_says_so(monkeypatch, tmp_path):
    monkeypatch.setenv("SC_SHOT_EXE", str(tmp_path / "nope.exe"))
    with pytest.raises(RuntimeError, match="sc-shot"):
        Verifier().verify_html("<h1>x</h1>")


def test_never_drives_edge():
    import inspect

    from app import code_verify
    source = inspect.getsource(code_verify)
    assert "msedge" not in source and "playwright" not in source


def test_animated_canvas_counts_as_animated(verifier):
    html = """<!doctype html><html><body style="margin:0;background:#101018">
    <canvas id="c" width="480" height="320"></canvas>
    <script>
      const ctx = document.getElementById('c').getContext('2d');
      let t = 0;
      (function tick() {
        t += 6;
        ctx.fillStyle = '#101018'; ctx.fillRect(0, 0, 480, 320);
        ctx.fillStyle = '#4f46e5'; ctx.fillRect(t % 400, 80, 120, 120);
        requestAnimationFrame(tick);
      })();
    </script></body></html>"""
    res = verifier.verify_html(html, "html")
    assert res["animated"] is True, res
    assert res["ok"] is True, res


def test_dialogs_and_popups_cannot_stall_or_escape(verifier):
    html = """<!doctype html><html><body style="background:#111;color:#fff;padding:24px">
    <h1>Hi</h1><script>alert('hello'); confirm('sure?'); window.open('https://example.com');</script></body></html>"""
    res = verifier.verify_html(html, "html")
    assert not any(r.startswith("load_failed") for r in res["reasons"]), res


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


def test_empty_whack_a_mole_fails(verifier):
    html = """<!doctype html><html><body style="margin:0;background:#111;color:#fff;font-family:sans-serif;padding:24px;text-align:center">
    <h1>Whack-a-Mole</h1>
    <p>Score: <span id="s">0</span> | Time: 30s</p>
    <button style="padding:10px 20px">Start</button>
    </body></html>"""
    res = verifier.verify_html(html, "html", ask="make a whack-a-mole mini game with start button", category="game", strict=True)
    assert res["ok"] is False, res
    assert "missing_game_board" in res["reasons"]
    assert res["scores"]["playability"] < 60


def test_single_column_memory_match_fails(verifier):
    cards = "".join(
        f'<div style="width:80px;height:80px;background:#2563eb;margin-bottom:8px;border-radius:8px">{i}</div>'
        for i in range(12)
    )
    html = f"""<!doctype html><html><body style="margin:0;background:#0f172a;color:#fff;padding:16px">
    <h2>Memory Match</h2>
    <div id="board" style="display:block;width:96px">{cards}</div>
    </body></html>"""
    res = verifier.verify_html(html, "html", ask="build a memory card matching game", category="game", strict=True)
    assert res["ok"] is False, res
    assert any("collapsed_single_column_grid" in r for r in res["reasons"])
    assert res["scores"]["layout"] < 70


def test_valid_grid_memory_match_passes(verifier):
    svgs = [
        '<circle cx="12" cy="12" r="8" fill="#93c5fd"/>',
        '<rect x="5" y="5" width="14" height="14" fill="#fca5a5"/>',
        '<polygon points="12,3 21,20 3,20" fill="#86efac"/>',
        '<line x1="4" y1="4" x2="20" y2="20" stroke="#fde047" stroke-width="3"/>',
        '<ellipse cx="12" cy="12" rx="9" ry="5" fill="#c4b5fd"/>',
        '<polygon points="12,2 20,12 12,22 4,12" fill="#fdba74"/>',
    ]
    cards = "".join(
        f'<div style="height:80px;background:#1e3a8a;border:2px solid #60a5fa;border-radius:8px;display:flex;align-items:center;justify-content:center">'
        f'<svg width="24" height="24" viewBox="0 0 24 24">{svgs[i % len(svgs)]}</svg>'
        "</div>"
        for i in range(12)
    )
    html = f"""<!doctype html><html><body style="margin:0;background:#0f172a;color:#fff;padding:16px;font-family:sans-serif">
    <h2 style="margin:0 0 12px">Memory Match</h2>
    <div style="display:grid;grid-template-columns:repeat(4,80px);gap:10px;width:350px">{cards}</div>
    </body></html>"""
    res = verifier.verify_html(html, "html", ask="build a memory card matching game", category="game", strict=True)
    assert res["ok"] is True, res
    assert res["scores"]["layout"] >= 80
    assert res["scores"]["playability"] >= 80


def test_duplicate_svg_memory_match_and_broken_ui_text_fail(verifier):
    dup_cards = "".join(
        '<div style="height:80px;background:#1e3a8a;border:2px solid #60a5fa;border-radius:8px;display:flex;align-items:center;justify-content:center">'
        '<svg width="24" height="24" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8" fill="#93c5fd"/></svg>'
        "</div>"
        for _ in range(12)
    )
    html_dup = f"""<!doctype html><html><body style="margin:0;background:#0f172a;color:#fff;padding:16px">
    <h2>Memory Match</h2>
    <div style="display:grid;grid-template-columns:repeat(4,80px);gap:10px;width:350px">{dup_cards}</div>
    </body></html>"""
    res_dup = verifier.verify_html(html_dup, "html", ask="build a memory card matching game", category="game", strict=True)
    assert res_dup["ok"] is False
    assert "duplicate_game_svgs" in res_dup["reasons"]

    html_nan = """<!doctype html><html><body style="margin:0;background:#0f172a;color:#fff;padding:24px">
    <h1>Habit Tracker</h1><div>Streak: ${s.days} days (NaN)</div></body></html>"""
    res_nan = verifier.verify_html(html_nan, "html", ask="habit tracker dashboard", category="together", strict=True)
    assert res_nan["ok"] is False
    assert "broken_ui_text" in res_nan["reasons"]


def test_comment_only_emoji_ignored_and_unlit_3d_fails(verifier):
    from app.code_verify import THREE_URL, craft_critique
    src = "// old emojis: 🦁🦊\n<div><svg width='16' height='16'></svg></div>"
    assert craft_critique(src, "html", "memory game") == []
    html_unlit = f"""<!doctype html><html><body style="margin:0;overflow:hidden">
    <script src="{THREE_URL}"></script><script>
      const s = new THREE.Scene(), c = new THREE.PerspectiveCamera(45, innerWidth/innerHeight, 0.1, 100);
      c.position.set(0, 2, 6); c.lookAt(0, 0, 0);
      const r = new THREE.WebGLRenderer(); r.setSize(innerWidth, innerHeight); document.body.appendChild(r.domElement);
      const m = new THREE.Mesh(new THREE.BoxGeometry(1,1,1), new THREE.MeshStandardMaterial({{color:0x38bdf8}}));
      s.add(m);
      (function loop(){{ m.rotation.y += 0.05; r.render(s, c); requestAnimationFrame(loop); }})();
    </script></body></html>"""
    res = verifier.verify_html(html_unlit, "threejs", ask="spinning blue cube", category="threejs", strict=True)
    assert res["ok"] is False
    assert "unlit_3d_scene" in res["reasons"]


def test_brick_breaker_cropped_or_missing_paddle_fails(verifier):
    # Case 1: missing paddle in bottom 30%
    html_no_paddle = """<!doctype html><html><body style="margin:0;background:#0b1020">
    <canvas id="c" width="480" height="360" style="display:block;margin:20px auto;background:#111827"></canvas>
    <script>
      const ctx = document.getElementById('c').getContext('2d');
      ctx.fillStyle = '#f97316';
      for (let i = 0; i < 6; i++) ctx.fillRect(20 + i * 74, 24, 64, 18);
    </script></body></html>"""
    res1 = verifier.verify_html(html_no_paddle, "html", ask="create a brick breaker arcade game with paddle, ball, score, and lives", category="game", strict=True)
    assert res1["ok"] is False, res1
    assert "missing_paddle_in_playfield" in res1["reasons"]

    # Case 2: canvas overflows viewport bottom
    html_cropped = """<!doctype html><html><body style="margin:0;background:#0b1020">
    <canvas id="c" width="480" height="900" style="display:block;background:#111827"></canvas>
    <script>
      const ctx = document.getElementById('c').getContext('2d');
      ctx.fillStyle = '#f97316'; ctx.fillRect(20, 20, 440, 24);
      ctx.fillStyle = '#38bdf8'; ctx.fillRect(190, 860, 100, 14);
    </script></body></html>"""
    res2 = verifier.verify_html(html_cropped, "html", ask="create a brick breaker arcade game with paddle and ball", category="game", strict=True)
    assert res2["ok"] is False, res2
    assert any("viewport_cropped_canvas" in r for r in res2["reasons"])


def test_valid_brick_breaker_passes(verifier):
    html = """<!doctype html><html><body style="margin:0;background:#0b1020;color:#fff;font-family:sans-serif;text-align:center">
    <div style="padding:8px">Score: 0 | Lives: 3</div>
    <canvas id="c" width="520" height="400" style="display:block;margin:0 auto;background:#111827;border:1px solid #334155"></canvas>
    <script>
      const ctx = document.getElementById('c').getContext('2d');
      ctx.fillStyle = '#f97316';
      for (let i = 0; i < 6; i++) ctx.fillRect(20 + i * 80, 24, 70, 20);
      ctx.fillStyle = '#e2e8f0'; ctx.beginPath(); ctx.arc(260, 220, 8, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = '#38bdf8'; ctx.fillRect(210, 360, 100, 14);
    </script></body></html>"""
    res = verifier.verify_html(html, "html", ask="create a brick breaker arcade game with paddle, ball, score, and lives", category="game", strict=True)
    assert res["ok"] is True, res
    assert res["scores"]["playability"] >= 80


def test_3d_asset_floating_and_untextured_fails(verifier):
    js = """window.ASSETS = window.ASSETS || {};
    window.ASSETS['float_test'] = {
      create(THREE) {
        const g = new THREE.Group();
        const mat = new THREE.MeshStandardMaterial({ color: 0x8899aa });
        for (let i = 0; i < 3; i++) {
          const m = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), mat);
          m.position.set(0, 0.5 + i * 0.9, 0);
          g.add(m);
        }
        const floating = new THREE.Mesh(new THREE.BoxGeometry(0.8, 0.8, 0.8), mat);
        floating.position.set(3.5, 4.0, 0);
        g.add(floating);
        return g;
      }
    };"""
    res = verifier.verify_asset_js(js, slug="float_test")
    assert res["ok"] is False, res
    assert any("floating_detached_parts" in r for r in res["reasons"])
    assert any("untextured_asset" in r for r in res["reasons"])
    assert res["scores"]["placement"] < 80
    assert res["scores"]["texturing"] < 45


def test_3d_scene_camera_clipped_into_wall_fails(verifier):
    from app.code_verify import THREE_URL
    html = f"""<!doctype html><html><body style="margin:0;overflow:hidden">
    <script src="{THREE_URL}"></script>
    <script>
      const scene = new THREE.Scene();
      scene.background = new THREE.Color(0x87ceeb);
      const camera = new THREE.PerspectiveCamera(50, innerWidth / innerHeight, 0.1, 100);
      camera.position.set(0, 0, 1.0);
      const renderer = new THREE.WebGLRenderer();
      renderer.setSize(innerWidth, innerHeight);
      document.body.appendChild(renderer.domElement);
      const wall = new THREE.Mesh(
        new THREE.BoxGeometry(20, 20, 1),
        new THREE.MeshBasicMaterial({{ color: 0x3b7a57 }})
      );
      wall.position.set(0, 0, 0);
      scene.add(wall);
      let t = 0;
      function tick() {{
        t += 0.02;
        wall.position.z = Math.sin(t) * 0.05;
        renderer.render(scene, camera);
        requestAnimationFrame(tick);
      }}
      tick();
    </script></body></html>"""
    res = verifier.verify_html(html, "threejs", ask="build a floating island with windmill", category="threejs", strict=True)
    assert res["ok"] is False, res
    assert any("camera_clipped_or_empty_center" in r for r in res["reasons"])
    assert res["scores"]["placement"] < 65


def test_3d_asset_monotone_and_wooden_lantern_fails(verifier):
    js = """window.ASSETS = window.ASSETS || {};
    window.ASSETS['lantern_cart'] = {
      create(THREE) {
        const K = window.ASSET_KIT;
        const g = new THREE.Group();
        const wood1 = K.mat(THREE, 'wood', { color: 0x8b5a2b, roughness: 0.85, metalness: 0.0 });
        const wood2 = K.mat(THREE, 'wood', { color: 0x8e5d2e, roughness: 0.82, metalness: 0.0 });
        const bed = new THREE.Mesh(new THREE.BoxGeometry(2, 0.3, 1.2), wood1);
        bed.position.set(0, 0.7, 0);
        g.add(bed);
        for (const sx of [-0.7, 0.7]) {
          for (const sz of [-0.65, 0.65]) {
            const wheel = new THREE.Mesh(new THREE.CylinderGeometry(0.4, 0.4, 0.12, 16), wood2);
            wheel.rotation.x = Math.PI / 2;
            wheel.position.set(sx, 0.4, sz);
            g.add(wheel);
          }
        }
        const lantern = new THREE.Mesh(new THREE.BoxGeometry(0.25, 0.35, 0.25), wood1);
        lantern.name = 'lantern_housing';
        lantern.position.set(1.0, 1.1, 0);
        g.add(lantern);
        return g;
      }
    };"""
    res = verifier.verify_asset_js(js, slug="lantern_cart", ask="wooden supply cart with hanging lit lantern and spoked wheels")
    assert res["ok"] is False, res
    assert any("monotone_uniform_textures" in r for r in res["reasons"])
    assert "illogical_flammable_material" in res["reasons"]


def test_3d_asset_multicolor_metal_lantern_passes(verifier):
    js = """window.ASSETS = window.ASSETS || {};
    window.ASSETS['lantern_cart'] = {
      create(THREE) {
        const K = window.ASSET_KIT;
        const g = new THREE.Group();
        const oak = K.mat(THREE, 'wood', { color: 0xb07c45, roughness: 0.85, metalness: 0.0 });
        const iron = K.mat(THREE, 'metal', { color: 0x262930, roughness: 0.35, metalness: 0.9 });
        const glass = K.mat(THREE, 'glass', { color: 0xffe49a, emissive: 0xff9922, emissiveIntensity: 0.8 });
        const bed = new THREE.Mesh(new THREE.BoxGeometry(2.0, 0.3, 1.2), oak);
        bed.position.set(0, 0.7, 0);
        g.add(bed);
        for (const sx of [-0.7, 0.7]) {
          for (const sz of [-0.65, 0.65]) {
            const wheel = new THREE.Mesh(new THREE.CylinderGeometry(0.4, 0.4, 0.14, 16), iron);
            wheel.rotation.x = Math.PI / 2;
            wheel.position.set(sx, 0.4, sz);
            g.add(wheel);
          }
        }
        const post = new THREE.Mesh(new THREE.CylinderGeometry(0.06, 0.07, 1.0, 10), iron);
        post.position.set(0.95, 1.25, 0);
        g.add(post);
        const lantern = new THREE.Mesh(new THREE.BoxGeometry(0.28, 0.36, 0.28), iron);
        lantern.name = 'lantern_housing';
        lantern.position.set(0.95, 1.75, 0);
        g.add(lantern);
        const pane = new THREE.Mesh(new THREE.BoxGeometry(0.22, 0.26, 0.30), glass);
        pane.position.set(0.95, 1.75, 0);
        g.add(pane);
        return g;
      }
    };"""
    res = verifier.verify_asset_js(js, slug="lantern_cart", ask="wooden supply cart with iron wheels and forged metal lit lantern")
    meta = res.get("asset_meta") or {}
    assert res["ok"] is True, res
    assert meta.get("distinct_colors", 0) >= 2, meta
    assert meta.get("dominant_color_share", 1.0) < 0.85, meta
    assert not any("monotone_uniform_textures" in r for r in res["reasons"])
    assert "illogical_flammable_material" not in res["reasons"]


def test_compute_visual_diff(tmp_path):
    from PIL import Image
    from app.code_verify import compute_visual_diff
    p1 = tmp_path / "a.png"
    p2 = tmp_path / "b.png"
    p3 = tmp_path / "c.png"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(p1)
    Image.new("RGB", (64, 64), (10, 20, 30)).save(p2)
    Image.new("RGB", (64, 64), (200, 200, 200)).save(p3)
    assert compute_visual_diff(p1, p2) == 0.0
    assert compute_visual_diff(p1, p3) > 50.0
    assert compute_visual_diff(p1, tmp_path / "missing.png") == -1.0
