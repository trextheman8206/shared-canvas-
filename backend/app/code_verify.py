"""Headless Edge execution, compiler checks, and visual quality verification for HTML/CSS/three.js, Python, and Rust."""
from __future__ import annotations

import ast
import io
import json
import re
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

THREE_URL = "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"
APP_URL = "https://canvas.local/app.html"
VIEWPORT = {"width": 640, "height": 480}
_CODE_HTML = Path(__file__).resolve().parents[1] / "sample_tools" / "code.html"
_ASSET_KIT_CACHE: str | None = None


def _asset_kit_js() -> str:
    global _ASSET_KIT_CACHE
    if _ASSET_KIT_CACHE is not None:
        return _ASSET_KIT_CACHE
    try:
        raw = _CODE_HTML.read_text("utf-8")
        m = re.search(r"const ASSET_KIT_JS = `([\s\S]*?)`;\r?\n\r?\nfunction buildAssetBundleTags", raw)
        _ASSET_KIT_CACHE = m.group(1) if m else ""
    except OSError:
        _ASSET_KIT_CACHE = ""
    return _ASSET_KIT_CACHE


def _inject_asset_kit(html: str) -> str:
    if "ASSET_KIT" not in html or "data-asset-kit" in html:
        return html
    kit = _asset_kit_js()
    if not kit:
        return html
    tag = f'<script data-asset-kit="1">\n{kit}\n</script>'
    m = re.search(r"<script\b[^>]*three(?:\.min)?\.js[^>]*></script>", html, re.I)
    if m:
        return html[:m.end()] + "\n" + tag + html[m.end():]
    head = f'<script crossorigin="anonymous" src="{THREE_URL}"></script>\n{tag}\n'
    sm = re.search(r"<script\b", html, re.I)
    return (html[:sm.start()] + head + html[sm.start():]) if sm else (html + "\n" + head)


def categorize(ask: str, answer: str) -> str:
    """Bucket a coding example into one of the coder skill categories."""
    if "window.ASSETS[" in answer or "window.ASSETS =" in answer:
        return "threejs-asset"
    low = answer.lower()
    is_web = any(t in low for t in ("<!doctype", "<html", "<script", "<style", "<body", "<div", "<canvas"))
    if not is_web:
        if re.search(r"\b(?:fn main|let mut |impl\s+\w+|#\[test\]|#\[cfg\(test\)\]|pub struct)\b", answer) or (
            re.search(r"\brust\b", ask, re.I) and re.search(r"\bfn\s+\w+\s*\(", answer)
        ):
            return "rust"
        if re.search(r"^\s*(?:def |class |from \w+ import |import )", answer, re.M) or (
            re.search(r"\bpython\b", ask, re.I) and ":" in answer
        ):
            return "python"
    if "THREE." in answer or "THREE." in ask:
        return "threejs"
    if "localStorage" in answer and re.search(r"<style\b", answer, re.I):
        return "together"
    if re.search(r"\b(?:game|score|level|player|enemy)\b", f"{ask}\n{answer}", re.I):
        return "game"
    if "@keyframes" in answer or len(re.findall(r"\btransition(?:\s*:|-)", answer, re.I)) >= 3:
        return "css-animation"
    js_lines = sum(
        1
        for m in re.finditer(r"<script\b[^>]*>(.*?)</script>", answer, re.I | re.S)
        for ln in m.group(1).splitlines()
        if ln.strip()
    )
    if re.search(r"\bdisplay\s*:\s*(?:grid|flex)\b", answer, re.I) and js_lines < 30:
        return "css-layout"
    return "html-app"


def _analyze_images(shot_a: bytes, shot_b: bytes) -> tuple[bool, bool, float, float]:
    """Return (blank, animated, stddev, mean_diff) from two PNG screenshots."""
    img_a = Image.open(io.BytesIO(shot_a)).convert("RGB")
    img_b = Image.open(io.BytesIO(shot_b)).convert("RGB")
    stddev = float(ImageStat.Stat(img_a.convert("L")).stddev[0])
    total = img_a.width * img_a.height
    colors = img_a.getcolors(maxcolors=total)
    top_share = (max(c for c, _ in colors) / total) if colors and total else 0.0
    blank = stddev < 3.0 or top_share >= 0.98
    diff = ImageChops.difference(img_a, img_b)
    mean_diff = sum(ImageStat.Stat(diff).mean) / 3.0
    animated = mean_diff > 0.5
    return blank, animated, stddev, mean_diff


class Verifier:
    """Keeps one headless Edge browser open across many single-threaded verification checks."""

    def __init__(self) -> None:
        self._pw = None
        self._browser = None

    def _ensure_browser(self):
        if self._browser is not None and self._browser.is_connected():
            return self._browser
        self.close()
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(channel="msedge", headless=True)
        return self._browser

    def close(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None

    def __enter__(self) -> "Verifier":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def verify_html(self, html: str, kind: str = "html", save_to: Path | None = None) -> dict:
        browser = self._ensure_browser()
        return _run_check(browser, _inject_asset_kit(html), kind, save_to=save_to)

    def verify_asset_js(self, js: str, slug: str = "asset", save_to: Path | None = None) -> dict:
        """Render a single modular 3D window.ASSETS[slug] JS module on an isolated stage in headless Edge."""
        kit = _asset_kit_js()
        clean_js = str(js or "").replace("</script>", "<\\/script>")
        harness = f"""<!doctype html><html><head><meta charset="utf-8">
<style>html,body{{margin:0;height:100%;overflow:hidden;background:#0c101b}}</style>
<script crossorigin="anonymous" src="{THREE_URL}"></script>
<script data-asset-kit="1">\n{kit}\n</script>
<script>window.ASSETS = window.ASSETS || {{}};</script>
<script>\n{clean_js}\n</script>
</head><body><script>
(function(){{
  var reg = window.ASSETS || {{}};
  var asset = reg[{json.dumps(slug)}] || reg[Object.keys(reg)[0]];
  if (!asset || typeof asset.create !== "function") throw new Error("Missing window.ASSETS['{slug}'].create(THREE)");
  var scene = new THREE.Scene(), w = innerWidth || 640, h = innerHeight || 480;
  var camera = new THREE.PerspectiveCamera(44, w / h, 0.1, 160);
  var renderer = new THREE.WebGLRenderer({{ antialias: true }});
  renderer.setSize(w, h); document.body.appendChild(renderer.domElement);
  var env = window.ASSET_KIT ? window.ASSET_KIT.setupLighting(THREE, renderer, scene, "sunset") : null;
  var obj = asset.create(THREE, {{}});
  if (!obj) throw new Error("asset.create returned nothing");
  var meshes = 0, triangles = 0, matKeys = new Set(), textured = false;
  obj.traverse(function(n){{
    if (n.isMesh) {{
      meshes += n.isInstancedMesh ? Math.min(n.count || 1, 16) : 1;
      var g = n.geometry, one = g ? (g.index ? Math.round(g.index.count / 3) : (g.attributes && g.attributes.position ? Math.round(g.attributes.position.count / 3) : 0)) : 0;
      triangles += one * (n.isInstancedMesh ? (n.count || 1) : 1);
      (Array.isArray(n.material) ? n.material : [n.material]).forEach(function(m){{
        if (!m) return;
        matKeys.add((m.map ? m.map.uuid : (m.color ? m.color.getHex() : 0)) + ":" + (m.emissive ? m.emissive.getHex() : 0));
        if (m.map || m.bumpMap || m.normalMap) textured = true;
      }});
    }}
  }});
  obj.updateMatrixWorld(true);
  var box = new THREE.Box3(), tmpB = new THREE.Box3(), tmpM = new THREE.Matrix4(), tmpW = new THREE.Matrix4();
  obj.traverse(function(n){{
    if (!n.isMesh || !n.geometry) return;
    if (!n.geometry.boundingBox) n.geometry.computeBoundingBox();
    if (!n.geometry.boundingBox) return;
    if (n.isInstancedMesh) {{
      for (var i = 0; i < Math.min(n.count || 0, 400); i++) {{
        n.getMatrixAt(i, tmpM); tmpW.multiplyMatrices(n.matrixWorld, tmpM);
        tmpB.copy(n.geometry.boundingBox).applyMatrix4(tmpW); box.union(tmpB);
      }}
    }} else {{
      tmpB.copy(n.geometry.boundingBox).applyMatrix4(n.matrixWorld); box.union(tmpB);
    }}
  }});
  if (box.isEmpty()) box.setFromObject(obj);
  var sz = box.getSize(new THREE.Vector3()), ct = box.getCenter(new THREE.Vector3());
  obj.position.x -= ct.x; obj.position.z -= ct.z; obj.position.y -= box.min.y;
  scene.add(obj);
  var maxD = Math.max(1.2, sz.x, sz.y, sz.z), ty = Math.max(0.4, sz.y * 0.48), dist = maxD * 1.9, yaw = 0.45, last = performance.now(), t0 = last;
  var score = Math.round(Math.min(30, meshes * 3) + Math.min(25, matKeys.size * 6.25) + (textured ? 20 : 0) + Math.min(15, triangles / 22) + (typeof asset.update === "function" ? 10 : 0));
  window.__ASSET_META__ = {{ meshes: meshes, triangles: triangles, materials: matKeys.size, textured: textured, score: score }};
  function loop(now){{
    var dt = Math.min(0.05, (now - last) * 0.001), t = (now - t0) * 0.001; last = now;
    yaw += dt * 0.55;
    if (env) env.update(dt, t);
    if (typeof asset.update === "function") asset.update(obj, dt, t);
    camera.position.set(Math.sin(yaw) * Math.cos(0.28) * dist, ty + Math.sin(0.28) * dist, Math.cos(yaw) * Math.cos(0.28) * dist);
    camera.lookAt(0, ty, 0);
    renderer.render(scene, camera);
    requestAnimationFrame(loop);
  }}
  requestAnimationFrame(loop);
}})();
</script></body></html>"""
        browser = self._ensure_browser()
        res = _run_check(browser, harness, "threejs", save_to=save_to)
        if not res["ok"]:
            return res
        # Check mesh richness
        mesh_count = 0
        m = re.findall(
            r"\bnew\s+THREE\.(?:Instanced)?Mesh\b|\.\s*(?:sculptCuirass|pauldronStack|knightHelm|poleynKnee|kiteShield|sword|cape|shingledRoof|gableRoof|windowFrame|archDoor|stoneBlockStack|pineCanopy|foliageCluster|chimney|grassField|cobblePath|lathePart|terrain)\s*\(",
            js,
        )
        if not m:
            res["reasons"].append("too_few_meshes (0)")
            res["ok"] = False
        return res


def _run_check(browser, html: str, kind: str, save_to: Path | None = None) -> dict:
    reasons: list[str] = []
    errors: list[str] = []
    error_count = 0
    aborted: list[str] = []
    blank = True
    animated = False

    def _record_error(msg: str) -> None:
        nonlocal error_count
        error_count += 1
        if len(errors) < 30:
            errors.append(msg)

    def _on_pageerror(err) -> None:
        stack = str(getattr(err, "stack", "") or "")
        m = re.search(r"app\.html:(\d+)", stack)
        loc = f" (line {m.group(1)})" if m else ""
        _record_error(f"pageerror{loc}: {err}")

    def _on_console(msg) -> None:
        if msg.type not in ("error", "assert"):
            return
        loc_info = msg.location or {}
        ln = loc_info.get("lineNumber")
        url = str(loc_info.get("url") or "")
        loc = f" (line {ln + 1})" if type(ln) is int and ln >= 0 and "app.html" in url else ""
        _record_error(f"console.{msg.type}{loc}: {msg.text}")

    context = browser.new_context(viewport=VIEWPORT)
    try:
        def _handle_route(route):
            url = route.request.url
            if url == APP_URL:
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            elif url.startswith(("about:", "data:")) or url == THREE_URL:
                route.continue_()
            else:
                aborted.append(url)
                route.abort()

        context.route("**/*", _handle_route)
        page = context.new_page()
        page.on("dialog", lambda d: d.dismiss())
        page.on("pageerror", _on_pageerror)
        page.on("console", _on_console)

        page.goto(APP_URL, wait_until="load", timeout=8000)
        page.wait_for_timeout(1200)
        shot_a = page.screenshot(type="png")
        if save_to is not None:
            save_path = Path(save_to)
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_bytes(shot_a)

        page.wait_for_timeout(600)
        shot_b = page.screenshot(type="png")

        blank, animated, stddev, mean_diff = _analyze_images(shot_a, shot_b)

        btn = page.locator("button").first
        if btn.count() > 0 and btn.is_visible():
            try:
                btn.click(timeout=1000)
                page.wait_for_timeout(300)
            except Exception:
                pass

        if kind == "threejs":
            areas = page.evaluate(
                "() => Array.from(document.querySelectorAll('canvas')).map(c => { "
                "const r = c.getBoundingClientRect(); return r.width * r.height; })"
            )
            if not any(area > 10000 for area in areas):
                reasons.append("missing_large_canvas")
            if not animated:
                reasons.append(f"static_threejs (diff={mean_diff:.3f})")

        if aborted:
            reasons.append(f"external_requests ({len(aborted)})")
            for u in aborted[:5]:
                if len(errors) < 30:
                    errors.append(f"aborted: {u}")
        if error_count:
            reasons.append(f"runtime_errors ({error_count})")
        if blank:
            reasons.append(f"blank_render (stddev={stddev:.2f})")
    except Exception as exc:
        msg = str(exc).splitlines()[0][:200]
        _record_error(f"harness: {msg}")
        reasons.append(f"load_failed: {msg}")
    finally:
        try:
            context.close()
        except Exception:
            pass

    return {
        "ok": len(reasons) == 0,
        "reasons": reasons,
        "errors": errors,
        "blank": blank,
        "animated": animated,
    }


def verify_python(code: str, run_stdlib: bool = True) -> dict:
    """Compile-check Python source and execute pure-stdlib scripts in an isolated sandbox."""
    src = str(code or "").strip()
    if not src:
        return {"ok": False, "reasons": ["empty_source"], "errors": ["No Python source provided."]}
    try:
        compile(src, "code.py", "exec", dont_inherit=True)
        tree = ast.parse(src, "code.py")
    except SyntaxError as exc:
        return {"ok": False, "reasons": ["syntax_error"], "errors": [f"SyntaxError line {exc.lineno or 0}: {exc.msg}"]}
    except ValueError as exc:
        return {"ok": False, "reasons": ["syntax_error"], "errors": [str(exc)]}

    if not run_stdlib:
        return {"ok": True, "syntax_only": True, "reasons": [], "errors": []}

    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if stdlib and top not in stdlib:
                    return {"ok": True, "syntax_only": True, "reasons": [], "errors": []}
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            if stdlib and top not in stdlib:
                return {"ok": True, "syntax_only": True, "reasons": [], "errors": []}

    if re.search(r"\b(?:input|open)\s*\(|http[s]?://|socket\.", src):
        return {"ok": True, "syntax_only": True, "reasons": [], "errors": []}

    from .coding_tools import run_python_code
    res = run_python_code(src, timeout=4)
    return {
        "ok": res["ok"],
        "syntax_only": False,
        "reasons": [] if res["ok"] else ["runtime_errors"],
        "errors": [f"line {e.get('line', 0)}: {e.get('message', '')}" for e in res.get("errors", [])],
    }


def verify_rust(code: str) -> dict:
    """Verify Rust code using rustc --edition=2021 (runs #[test] when present)."""
    from .coding_tools import check_rust_code
    src = str(code or "").strip()
    if not src:
        return {"ok": False, "reasons": ["empty_source"], "errors": ["No Rust source provided."]}
    mode = "test" if "#[test]" in src else "check"
    res = check_rust_code(src, mode=mode, timeout=10)
    return {
        "ok": res["ok"],
        "mode": mode,
        "reasons": [] if res["ok"] else ["rust_compile_error"],
        "errors": [f"line {e.get('line', 0)}: {e.get('message', '')}" for e in res.get("errors", [])],
    }


def verify_html(html: str, kind: str = "html", page_ctx=None, save_to: Path | None = None) -> dict:
    """Execute and visually check a self-contained HTML string in headless Edge."""
    if isinstance(page_ctx, Verifier):
        return page_ctx.verify_html(html, kind, save_to=save_to)
    if page_ctx is not None and hasattr(page_ctx, "new_context"):
        return _run_check(page_ctx, _inject_asset_kit(html), kind, save_to=save_to)
    with Verifier() as v:
        return v.verify_html(html, kind, save_to=save_to)


_EMOJI_RX = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def craft_critique(src: str, kind: str = "html", ask: str = "") -> list[str]:
    """Static craft critique for iterative polish loops across Web UI, 3D scenes, and modular 3D assets."""
    text = str(src or "")
    ask_l = str(ask or "").lower()
    issues: list[str] = []

    if kind in ("html", "css", "together", "game") and "emoji" not in ask_l:
        if _EMOJI_RX.search(text):
            issues.append("Replace Unicode emojis with crisp custom inline <svg> vector icons (clean paths/strokes).")

    is_3d = kind in ("threejs", "threejs-asset") or ("THREE" in text)
    if is_3d:
        if re.search(r"\bPointsMaterial\s*\(", text) and not re.search(r"\bmap\s*:", text):
            issues.append("Add a circular radial-gradient CanvasTexture sprite map to PointsMaterial so particles render as glowing circles instead of squares.")
        mesh_calls = len(re.findall(
            r"\bnew\s+THREE\.(?:Instanced)?Mesh\b|\.\s*(?:sculptCuirass|pauldronStack|knightHelm|poleynKnee|kiteShield|sword|cape|shingledRoof|gableRoof|windowFrame|archDoor|stoneBlockStack|pineCanopy|foliageCluster|chimney|grassField|cobblePath|lathePart|terrain)\s*\(",
            text,
        ))
        if mesh_calls < 6 and "PointsMaterial" not in text:
            issues.append(f"Expand geometry richness from {mesh_calls} mesh calls to 10+ connected 3D parts with trim, bevels, and sub-groups.")
        if not re.search(r"K\.mat\s*\(|CanvasTexture|ASSET_KIT\.mat\s*\(", text):
            issues.append("Add procedural PBR textures via ASSET_KIT.mat(THREE, preset, opts) or custom CanvasTexture gradients/normal maps.")

        if any(w in ask_l for w in ("windmill", "turbine")) and not re.search(r"\b(?:blade|sail|vane|rotor|wing)s?\b", text, re.I):
            issues.append("Add the missing windmill tower and 4 rotating angled sails/blades attached to a rotor hub.")
        if "cart" in ask_l and not re.search(r"\b(?:wheel|spoke|axle)\b", text, re.I):
            issues.append("Build connected wooden cart wheels, spokes, and axles touching y = 0 under the cart bed.")
        if "lantern" in ask_l and not re.search(r"PointLight|emissive", text, re.I):
            issues.append("Give the hanging lantern a glowing emissive core, glass cage, hook mount, and warm PointLight.")
        if any(w in ask_l for w in ("knight", "warrior", "hero", "character")):
            missing_parts = [p for p, rx in (
                ("legs/boots", r"\b(?:leg|boot|greave|shin|thigh|foot|feet)\b"),
                ("arms/hands", r"\b(?:arm|forearm|hand|gauntlet|shoulder)\b"),
            ) if not re.search(rx, text, re.I)]
            if missing_parts:
                issues.append(f"Connect full character anatomy ({', '.join(missing_parts)}) and have the hands physically grip weapons/shields (no floating parts).")

    return issues
