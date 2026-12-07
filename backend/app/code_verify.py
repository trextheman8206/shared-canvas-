"""Hidden-page execution (sc-shot), compiler checks, and visual quality verification for HTML/CSS/three.js, Python, and Rust."""
from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

THREE_URL = "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"
APP_URL = "https://canvas.local/app.html"
VIEWPORT = {"width": 960, "height": 640}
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


def _inject_three_probe(html: str) -> str:
    """Inject a non-intrusive single-line probe wrapping THREE.WebGLRenderer to capture scene/camera."""
    if "__THREE_PROBE_INSTALLED__" in html:
        return html
    probe = (
        '<script data-three-probe="1">(function(){if(!window.THREE||!THREE.WebGLRenderer||'
        'window.__THREE_PROBE_INSTALLED__)return;window.__THREE_PROBE_INSTALLED__=true;'
        'var Orig=THREE.WebGLRenderer;THREE.WebGLRenderer=function(){var inst=new Orig(...arguments);'
        'var origR=inst.render;inst.render=function(s,c){'
        'window.__THREE_PROBE__={scene:s,camera:c,frames:((window.__THREE_PROBE__&&window.__THREE_PROBE__.frames)||0)+1};'
        'return origR.apply(this,arguments);};return inst;};'
        'THREE.WebGLRenderer.prototype=Orig.prototype;})();</script>'
    )
    m = re.search(r"<script\b[^>]*three(?:\.min)?\.js[^>]*></script>", html, re.I)
    if m:
        return html[:m.end()] + probe + html[m.end():]
    return html


def compute_visual_diff(path_a: Path, path_b: Path) -> float:
    """Return mean pixel difference (0-255) between two PNG files, or -1.0 if missing/unreadable."""
    pa, pb = Path(path_a), Path(path_b)
    if not pa.is_file() or not pb.is_file():
        return -1.0
    try:
        with Image.open(pa) as ia, Image.open(pb) as ib:
            rgb_a = ia.convert("RGB")
            rgb_b = ib.convert("RGB")
            if rgb_b.size != rgb_a.size:
                rgb_b = rgb_b.resize(rgb_a.size, Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR)
            diff = ImageChops.difference(rgb_a, rgb_b)
            return float(sum(ImageStat.Stat(diff).mean) / 3.0)
    except Exception:
        return -1.0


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


def _analyze_visual_detail(shot_a: bytes) -> dict:
    """Compute center-crop stddev and quantized color dominance for camera-clipping checks."""
    img = Image.open(io.BytesIO(shot_a)).convert("RGB")
    w, h = img.size
    small = img.resize((max(32, w // 4), max(32, h // 4)), Image.NEAREST)
    q = small.point(lambda p: (p // 8) * 8)
    total = q.width * q.height or 1
    colors = sorted((c for c, _ in (q.getcolors(maxcolors=total) or [])), reverse=True)
    top_share = (colors[0] / total) if colors else 0.0
    top2_share = (sum(colors[:2]) / total) if colors else 0.0
    cx0, cy0, cx1, cy1 = int(w * 0.25), int(h * 0.25), int(w * 0.75), int(h * 0.75)
    center = img.crop((cx0, cy0, max(cx0 + 1, cx1), max(cy0 + 1, cy1))).convert("L")
    center_stddev = float(ImageStat.Stat(center).stddev[0])
    return {"top_share": top_share, "top2_share": top2_share, "center_stddev": center_stddev}


def _canvas_bottom_has_paddle(shots: list[bytes], canvas_rect: dict, vw: int, vh: int) -> bool:
    """Check whether the bottom 30% playfield band of a canvas contains visible non-background shapes."""
    c_left = max(0, int(canvas_rect.get("left", 0)))
    c_top = max(0, int(canvas_rect.get("top", 0)))
    c_w = float(canvas_rect.get("w") or 0)
    c_h = float(canvas_rect.get("h") or 0)
    if c_w < 40 or c_h < 40:
        return False
    band_top = max(c_top, int(canvas_rect.get("top", 0) + c_h * 0.70))
    band_bottom = min(vh, int(canvas_rect.get("top", 0) + c_h * 0.99))
    band_right = min(vw, int(canvas_rect.get("left", 0) + c_w))
    if band_bottom - band_top < 8 or band_right - c_left < 20:
        return False
    for raw in shots:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        full_crop = img.crop((c_left, c_top, min(img.width, band_right), min(img.height, band_bottom)))
        if full_crop.width < 10 or full_crop.height < 10:
            continue
        q = full_crop.resize((max(16, full_crop.width // 4), max(16, full_crop.height // 4)), Image.NEAREST).point(
            lambda p: (p // 16) * 16
        )
        colors = q.getcolors(maxcolors=q.width * q.height or 1) or []
        if not colors:
            continue
        bg = max(colors, key=lambda x: x[0])[1]
        band = img.crop((c_left, band_top, min(img.width, band_right), min(img.height, band_bottom)))
        raw_bytes = band.tobytes()
        n_px = len(raw_bytes) // 3
        if not n_px:
            continue
        br, bg_g, bb = bg[0], bg[1], bg[2]
        non_bg = sum(
            1 for i in range(0, len(raw_bytes), 3)
            if (abs(raw_bytes[i] - br) + abs(raw_bytes[i + 1] - bg_g) + abs(raw_bytes[i + 2] - bb)) > 28
        )
        if (non_bg / n_px) >= 0.0025:
            return True
    return False


def _canvas_pixel_stddev(shot: bytes, canvas_rect: dict, vw: int, vh: int) -> float:
    """Return luminance stddev inside the visible region of a canvas element."""
    img = Image.open(io.BytesIO(shot)).convert("L")
    x0 = max(0, int(canvas_rect.get("left", 0)))
    y0 = max(0, int(canvas_rect.get("top", 0)))
    x1 = min(img.width, vw, int(canvas_rect.get("right", 0)))
    y1 = min(img.height, vh, int(canvas_rect.get("bottom", 0)))
    if x1 - x0 < 20 or y1 - y0 < 20:
        return 0.0
    return float(ImageStat.Stat(img.crop((x0, y0, x1, y1))).stddev[0])


def sc_shot_path() -> Path:
    """The app's own page renderer (a hidden WebView2 window with no browser profile to sign in to anything)."""
    return Path(os.environ.get("SC_SHOT_EXE") or Path(__file__).resolve().parents[2] / "tools" / "sc-harness" / "sc-shot.exe")


class Verifier:
    """Runs pages through sc-shot, one hidden WebView2 window per check with its own empty storage. It used to drive
    headless Edge, which with a fresh profile could sign in to the user's Microsoft account."""

    def __init__(self) -> None:
        self._exe: Path | None = None

    def ready(self) -> Path:
        if self._exe is None:
            exe = sc_shot_path()
            if not exe.is_file():
                raise RuntimeError(f"The code checker needs sc-shot.exe, which isn't at {exe}. Reinstall the Rust tools "
                                   "(tools/sc-harness) or set SC_SHOT_EXE.")
            self._exe = exe
        return self._exe

    def close(self) -> None:
        self._exe = None

    def __enter__(self) -> "Verifier":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def verify_html(
        self,
        html: str,
        kind: str = "html",
        save_to: Path | None = None,
        *,
        ask: str = "",
        category: str = "",
        strict: bool = False,
        extra: dict[str, str] | None = None,
    ) -> dict:
        """`extra`: name -> a JS expression to evaluate at the end of the same page load (results in out["extra"])."""
        exe = self.ready()
        prepared = _inject_asset_kit(html)
        if kind == "threejs":
            prepared = _inject_three_probe(prepared)
        return _run_check(
            exe,
            prepared,
            kind,
            save_to=save_to,
            ask=ask,
            category=category,
            strict=strict,
            raw_source=html,
            extra=extra,
        )

    def verify_asset_js(self, js: str, slug: str = "asset", save_to: Path | None = None, *, ask: str = "") -> dict:
        """Render a single modular 3D window.ASSETS[slug] JS module on an isolated stage in a hidden page."""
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
  var scene = new THREE.Scene(), w = innerWidth || 960, h = innerHeight || 640;
  var camera = new THREE.PerspectiveCamera(44, w / h, 0.1, 160);
  var renderer = new THREE.WebGLRenderer({{ antialias: true }});
  renderer.setSize(w, h); document.body.appendChild(renderer.domElement);
  var env = window.ASSET_KIT ? window.ASSET_KIT.setupLighting(THREE, renderer, scene, "sunset") : null;
  var obj = asset.create(THREE, {{}});
  if (!obj) throw new Error("asset.create returned nothing");
  var meshes = 0, meshNodes = 0, triangles = 0, matKeys = new Set(), textured = false, texturedMeshes = 0;
  var colorBuckets = new Set(), bucketCounts = {{}}, mapRgbCache = {{}}, colorSamples = 0, hasMetallic = false, hasEmissiveOrGlass = false, flammableHotspot = false;
  var hotRx = /(?:lantern|torch|forge|furnace|brazier|fireplace|thruster|exhaust)/i;
  function sampleMapRgb(map) {{
    if (!map || !map.uuid) return null;
    if (Object.prototype.hasOwnProperty.call(mapRgbCache, map.uuid)) return mapRgbCache[map.uuid];
    var res = null;
    try {{
      var img = map.image;
      if (img && img.width > 0 && img.height > 0 && typeof img.getContext === "function") {{
        var ctx = img.getContext("2d");
        if (ctx) {{
          var pts = [[0.2,0.2],[0.8,0.2],[0.5,0.5],[0.2,0.8],[0.8,0.8]], sr = 0, sg = 0, sb = 0;
          for (var pi = 0; pi < pts.length; pi++) {{
            var px = ctx.getImageData(Math.min(img.width - 1, Math.floor(img.width * pts[pi][0])), Math.min(img.height - 1, Math.floor(img.height * pts[pi][1])), 1, 1).data;
            sr += px[0]; sg += px[1]; sb += px[2];
          }}
          res = [sr / (pts.length * 255), sg / (pts.length * 255), sb / (pts.length * 255)];
        }}
      }}
    }} catch (e) {{}}
    mapRgbCache[map.uuid] = res;
    return res;
  }}
  obj.updateMatrixWorld(true);
  var box = new THREE.Box3(), tmpB = new THREE.Box3(), tmpM = new THREE.Matrix4(), tmpW = new THREE.Matrix4();
  var rawEntries = [];
  obj.traverse(function(n){{
    if (!n.isMesh || !n.geometry) return;
    meshNodes += 1;
    var cnt = n.isInstancedMesh ? Math.min(n.count || 1, 16) : 1;
    meshes += cnt;
    var g = n.geometry, one = g ? (g.index ? Math.round(g.index.count / 3) : (g.attributes && g.attributes.position ? Math.round(g.attributes.position.count / 3) : 0)) : 0;
    triangles += one * (n.isInstancedMesh ? (n.count || 1) : 1);
    var hasTex = false, nodeName = String(n.name || '') + ' ' + String((n.parent && n.parent.name) || '');
    (Array.isArray(n.material) ? n.material : [n.material]).forEach(function(m){{
      if (!m) return;
      matKeys.add((m.map ? m.map.uuid : (m.color ? m.color.getHex() : 0)) + ":" + (m.emissive ? m.emissive.getHex() : 0));
      if (m.map || m.bumpMap || m.normalMap || m.roughnessMap) {{ textured = true; hasTex = true; }}
      if ((m.metalness || 0) >= 0.45) hasMetallic = true;
      var hasEm = !!(m.emissive && m.emissive.getHex && m.emissive.getHex() > 0);
      if (hasEm || m.transparent) hasEmissiveOrGlass = true;
      if (hotRx.test(nodeName) && !hasEm && !m.transparent && (m.metalness || 0) < 0.40) flammableHotspot = true;
      if (m.color && typeof m.color.r === "number") {{
        var tr = m.color.r || 0, tg = m.color.g || 0, tb = m.color.b || 0;
        var mrgb = m.map ? sampleMapRgb(m.map) : null;
        if (mrgb) {{ tr *= mrgb[0]; tg *= mrgb[1]; tb *= mrgb[2]; }}
        if (hasEm) {{
          var ei = Math.min(1, m.emissiveIntensity != null ? m.emissiveIntensity : 1);
          tr = Math.min(1, tr + (m.emissive.r || 0) * ei * 0.5);
          tg = Math.min(1, tg + (m.emissive.g || 0) * ei * 0.5);
          tb = Math.min(1, tb + (m.emissive.b || 0) * ei * 0.5);
        }}
        var r = Math.min(7, Math.floor(tr * 8));
        var gr = Math.min(7, Math.floor(tg * 8));
        var b = Math.min(7, Math.floor(tb * 8));
        var bk = r + ',' + gr + ',' + b;
        colorBuckets.add(bk);
        bucketCounts[bk] = (bucketCounts[bk] || 0) + 1;
        colorSamples += 1;
      }}
    }});
    if (hasTex) texturedMeshes += cnt;
    if (!g.boundingBox) g.computeBoundingBox();
    if (!g.boundingBox) return;
    if (n.isInstancedMesh) {{
      var ibox = new THREE.Box3();
      for (var i = 0; i < Math.min(n.count || 0, 400); i++) {{
        n.getMatrixAt(i, tmpM); tmpW.multiplyMatrices(n.matrixWorld, tmpM);
        tmpB.copy(g.boundingBox).applyMatrix4(tmpW); box.union(tmpB); ibox.union(tmpB);
      }}
      if (!ibox.isEmpty()) rawEntries.push({{ box: ibox, instanced: true }});
    }} else {{
      tmpB.copy(g.boundingBox).applyMatrix4(n.matrixWorld); box.union(tmpB);
      if (!tmpB.isEmpty()) rawEntries.push({{ box: tmpB.clone(), instanced: false }});
    }}
  }});
  if (box.isEmpty()) box.setFromObject(obj);
  var sz = box.getSize(new THREE.Vector3()), ct = box.getCenter(new THREE.Vector3());
  var maxD = Math.max(1.2, sz.x, sz.y, sz.z);
  function boxGap(a, b) {{
    var dx = Math.max(0, a.min.x - b.max.x, b.min.x - a.max.x);
    var dy = Math.max(0, a.min.y - b.max.y, b.min.y - a.max.y);
    var dz = Math.max(0, a.min.z - b.max.z, b.min.z - a.max.z);
    return Math.hypot(dx, dy, dz);
  }}
  var parts = rawEntries.filter(function(e){{
    var s = e.box.getSize(new THREE.Vector3());
    if (Math.max(s.x, s.y, s.z) < maxD * 0.03) return false;
    if (e.instanced && (e.box.min.y - box.min.y) <= 0.15 && s.y <= maxD * 0.18) return false;
    return true;
  }});
  var floatingParts = 0, maxGap = 0;
  if (parts.length >= 2) {{
    var connThresh = Math.max(0.08, maxD * 0.035), floatThresh = Math.max(0.12, maxD * 0.05);
    var vis = new Array(parts.length).fill(false), comps = [];
    for (var i = 0; i < parts.length; i++) {{
      if (vis[i]) continue;
      var q = [i], comp = []; vis[i] = true;
      while (q.length) {{
        var u = q.shift(); comp.push(u);
        for (var v = 0; v < parts.length; v++) {{
          if (!vis[v] && boxGap(parts[u].box, parts[v].box) <= connThresh) {{ vis[v] = true; q.push(v); }}
        }}
      }}
      comps.push(comp);
    }}
    comps.sort(function(a, b){{ return b.length - a.length; }});
    var main = comps[0] || [];
    for (var ci = 1; ci < comps.length; ci++) {{
      for (var k = 0; k < comps[ci].length; k++) {{
        var idx = comps[ci][k], mg = Infinity;
        for (var mIdx = 0; mIdx < main.length; mIdx++) {{
          var gDist = boxGap(parts[idx].box, parts[main[mIdx]].box);
          if (gDist < mg) mg = gDist;
        }}
        if (mg > floatThresh) {{ floatingParts += 1; if (mg > maxGap) maxGap = mg; }}
      }}
    }}
  }}
  var maxBucket = 0;
  Object.keys(bucketCounts).forEach(function(k){{ if (bucketCounts[k] > maxBucket) maxBucket = bucketCounts[k]; }});
  var domColorShare = (colorSamples > 0 && maxBucket > 0) ? Math.min(1.0, maxBucket / colorSamples) : 1.0;
  var grounded = rawEntries.some(function(e){{ return e.box.min.y <= box.min.y + Math.max(0.15, sz.y * 0.12); }});
  var minDim = Math.min(sz.x, sz.y, sz.z);
  var flatCollapse = minDim < maxD * 0.05;
  var texturedRatio = meshes > 0 ? texturedMeshes / meshes : 0;
  var placementScore = Math.max(0, Math.min(100, Math.round(100 - floatingParts * 30 - (flatCollapse ? 25 : 0) - (!grounded ? 20 : 0) - ((maxD > 40 || maxD < 0.15) ? 25 : 0))));
  var textureScore = Math.max(0, Math.min(100, Math.round(Math.min(50, texturedRatio * 50) + Math.min(30, matKeys.size * 7.5) + Math.min(20, colorBuckets.size * 6.5))));
  obj.position.x -= ct.x; obj.position.z -= ct.z; obj.position.y -= box.min.y;
  scene.add(obj);
  var floorR = Math.max(1.2, maxD * 0.92);
  var floorMesh = new THREE.Mesh(
    new THREE.CylinderGeometry(floorR, floorR * 1.04, 0.04, 36),
    new THREE.MeshStandardMaterial({{ color: 0x1e2533, roughness: 0.92, metalness: 0.08 }})
  );
  floorMesh.position.y = -0.02;
  floorMesh.receiveShadow = true;
  scene.add(floorMesh);
  var floorRing = new THREE.Mesh(
    new THREE.RingGeometry(floorR * 0.88, floorR * 0.92, 36),
    new THREE.MeshBasicMaterial({{ color: 0x475569, side: THREE.DoubleSide, transparent: true, opacity: 0.35 }})
  );
  floorRing.rotation.x = -Math.PI / 2;
  floorRing.position.y = 0.002;
  scene.add(floorRing);
  var ty = Math.max(0.4, sz.y * 0.48), dist = maxD * 1.9, yaw = 0.45, last = performance.now(), t0 = last;
  var score = Math.round(Math.min(30, meshes * 3) + Math.min(25, matKeys.size * 6.25) + (textured ? 20 : 0) + Math.min(15, triangles / 22) + (typeof asset.update === "function" ? 10 : 0));
  window.__ASSET_META__ = {{
    meshes: meshes, triangles: triangles, materials: matKeys.size, textured: textured,
    textured_ratio: +texturedRatio.toFixed(3), floating_parts: floatingParts, max_gap: +maxGap.toFixed(3),
    grounded: grounded, flat_collapse: flatCollapse, placement_score: placementScore, texture_score: textureScore, score: score,
    distinct_colors: colorBuckets.size, dominant_color_share: +domColorShare.toFixed(3),
    has_metallic: hasMetallic, has_emissive_or_glass: hasEmissiveOrGlass, flammable_hotspot: flammableHotspot
  }};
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
        res = _run_check(self.ready(), harness, "threejs", save_to=save_to, is_asset=True, strict=True, raw_source=js, ask=ask)
        if not res["ok"]:
            return res
        meta = res.get("asset_meta") or {}
        if meta:
            m_count = int(meta.get("meshes") or 0)
            tex_ok = bool(meta.get("textured"))
            tex_ratio = float(meta.get("textured_ratio") or 0.0)
            mat_count = int(meta.get("materials") or 0)
            fl_parts = int(meta.get("floating_parts") or 0)
            fl_gap = float(meta.get("max_gap") or 0.0)
            p_score = int(meta.get("placement_score") or 0)
            t_score = int(meta.get("texture_score") or 0)
            d_colors = int(meta.get("distinct_colors") or 0)
            _ds = meta.get("dominant_color_share")
            dom_share = float(_ds) if _ds is not None else 1.0
            has_metal = bool(meta.get("has_metallic"))
            flam_hot = bool(meta.get("flammable_hotspot"))
            if m_count < 4:
                res["reasons"].append(f"too_few_meshes ({m_count})")
                res["errors"].append(f"3D asset has only {m_count} mesh(es); build at least 4 distinct sub-parts.")
            if not tex_ok or tex_ratio < 0.25:
                res["reasons"].append(f"untextured_asset (ratio={tex_ratio:.2f})")
                res["errors"].append("Use ASSET_KIT.mat(THREE, preset, opts) or CanvasTexture maps across >=25% of meshes.")
            if mat_count < 2:
                res["reasons"].append(f"single_material_asset ({mat_count})")
                res["errors"].append("Use >=2 distinct materials/colors across the 3D asset.")
            if m_count >= 5 and (d_colors < 2 or dom_share >= 0.85):
                res["reasons"].append(f"monotone_uniform_textures (colors={d_colors}, top_share={dom_share:.2f})")
                res["errors"].append("Give distinct parts contrasting colors and finishes (e.g., iron rims/spokes darker than oak bed; dark leather boots vs steel armor).")
            if re.search(r"\b(?:lantern|torch|forge|furnace|brazier|fireplace|thruster|exhaust)\b", f"{slug} {ask}", re.I) and (not has_metal or flam_hot):
                res["reasons"].append("illogical_flammable_material")
                res["errors"].append("Heat/fire housings (lanterns, torches, forges, thrusters) must use heat-proof metal (metalness >= 0.45) + glass, never flammable wood.")
            if fl_parts > 0:
                res["reasons"].append(f"floating_detached_parts (count={fl_parts}, max_gap={fl_gap:.2f})")
                res["errors"].append(f"{fl_parts} 3D sub-part(s) float disconnected (gap={fl_gap:.2f}) from the main body; attach joints directly.")
            if p_score < 60:
                res["reasons"].append(f"poor_3d_placement (score={p_score})")
            if t_score < 45:
                res["reasons"].append(f"poor_3d_texturing (score={t_score})")
            res["scores"] = {
                "placement": p_score,
                "texturing": t_score,
                "layout": None,
                "playability": None,
                "overall": int(meta.get("score") or round((p_score + t_score) / 2)),
            }
            if res["reasons"]:
                res["ok"] = False
            return res
        # Fallback static regex check only if runtime metadata unavailable
        m = re.findall(
            r"\bnew\s+THREE\.(?:Instanced)?Mesh\b|\.\s*(?:sculptCuirass|pauldronStack|knightHelm|poleynKnee|kiteShield|sword|cape|shingledRoof|gableRoof|windowFrame|archDoor|stoneBlockStack|pineCanopy|foliageCluster|chimney|grassField|cobblePath|lathePart|terrain)\s*\(",
            js,
        )
        if not m:
            res["reasons"].append("too_few_meshes (0)")
            res["ok"] = False
        return res


_DOM_INSPECT_JS = """() => {
  const vw = window.innerWidth || 960, vh = window.innerHeight || 640;
  const scrollW = document.documentElement ? document.documentElement.scrollWidth : vw;
  const scrollH = document.documentElement ? document.documentElement.scrollHeight : vh;
  const isVis = (el) => {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const canvases = Array.from(document.querySelectorAll('canvas')).filter(isVis).map((c) => {
    const r = c.getBoundingClientRect();
    return {
      w: r.width, h: r.height, left: r.left, top: r.top, right: r.right, bottom: r.bottom,
      area: r.width * r.height, clippedBottom: r.bottom > vh + 6, clippedRight: r.right > vw + 6
    };
  });
  let bestBoard = { count: 0, unique_cols: 0, unique_rows: 0, clipped_count: 0, container_w: 0, container_h: 0 };
  const containers = Array.from(document.querySelectorAll('div,section,main,ul,table,tbody'));
  let boardSvgTotal = 0, boardSvgUnique = 0, boardTextUnique = 0;
  for (const p of containers) {
    if (p.closest && p.closest('nav,header')) continue;
    const kids = Array.from(p.children).filter((ch) => {
      if (!isVis(ch)) return false;
      const r = ch.getBoundingClientRect();
      return r.width >= 24 && r.width <= 300 && r.height >= 24 && r.height <= 300;
    });
    if (kids.length >= 4 && kids.length > bestBoard.count) {
      const rects = kids.map((k) => k.getBoundingClientRect());
      const cols = new Set(rects.map((r) => Math.round(r.left / 24)));
      const rows = new Set(rects.map((r) => Math.round(r.top / 24)));
      const clipped = rects.filter((r) => r.bottom > vh + 8 || r.right > vw + 8).length;
      const pr = p.getBoundingClientRect();
      const svgs = new Set();
      const texts = new Set();
      let svgCnt = 0;
      for (const k of kids) {
        const sv = k.querySelector('svg');
        if (sv) {
          svgCnt += 1;
          svgs.add(sv.innerHTML.replace(/\\s+/g, ' ').trim());
        }
        const tx = (k.textContent || '').trim();
        if (tx) texts.add(tx);
      }
      boardSvgTotal = svgCnt;
      boardSvgUnique = svgs.size;
      boardTextUnique = texts.size;
      bestBoard = {
        count: kids.length, unique_cols: cols.size, unique_rows: rows.size,
        clipped_count: clipped, container_w: pr.width, container_h: pr.height
      };
    }
  }
  let layoutCols = 1;
  for (const el of document.querySelectorAll('div,section,main,article,ul,header,aside')) {
    const s = getComputedStyle(el);
    if (!/grid|flex/.test(s.display)) continue;
    const kids = Array.from(el.children).filter((ch) => {
      if (!isVis(ch)) return false;
      const r = ch.getBoundingClientRect();
      return r.width >= 80 && r.height >= 40;
    });
    if (kids.length >= 2) {
      const cols = new Set(kids.map((k) => Math.round(k.getBoundingClientRect().left / 40)));
      if (cols.size > layoutCols) layoutCols = cols.size;
    }
  }
  const imgs = Array.from(document.querySelectorAll('img'));
  const brokenImages = imgs.filter((im) => !im.complete || im.naturalWidth === 0).length;
  const bodyTxt = (document.body && document.body.innerText) || '';
  const badTxtMatch = bodyTxt.match(/\\b(?:NaN|undefined)\\b|\\$\\{[a-zA-Z_]/);
  const brokenUiText = badTxtMatch ? badTxtMatch[0] : '';
  let visibleEmoji = false;
  try {
    visibleEmoji = /[\\u{1F300}-\\u{1FAFF}\\u2600-\\u27BF]/u.test(bodyTxt);
  } catch (e) {}
  const hexMatches = bodyTxt.match(/#[0-9a-fA-F]{6}\\b/g) || [];
  const swatchColors = new Set();
  const bodyBg = getComputedStyle(document.body || document.documentElement).backgroundColor;
  for (const el of document.querySelectorAll('div,section,article,button,span,li')) {
    if (!isVis(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width >= 24 && r.height >= 24 && r.width <= 420 && r.height <= 420) {
      const bg = getComputedStyle(el).backgroundColor;
      if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent' && bg !== bodyBg) swatchColors.add(bg);
    }
  }
  return {
    vw, vh, scrollW, scrollH, canvases,
    board_count: bestBoard.count,
    unique_cols: bestBoard.unique_cols,
    unique_rows: bestBoard.unique_rows,
    clipped_count: bestBoard.clipped_count,
    board_svg_total: boardSvgTotal,
    board_svg_unique: boardSvgUnique,
    board_text_unique: boardTextUnique,
    layout_cols: layoutCols,
    broken_images: brokenImages,
    broken_ui_text: brokenUiText,
    visible_emoji: visibleEmoji,
    valid_hex_count: hexMatches.length,
    distinct_swatch_colors: swatchColors.size
  };
}"""


_THREE_PROBE_EVAL_JS = """() => {
  const p = window.__THREE_PROBE__;
  if (!p || !p.scene || !p.camera || !window.THREE) return { probe_present: false };
  const scene = p.scene, camera = p.camera;
  scene.updateMatrixWorld(true);
  camera.updateMatrixWorld(true);
  if (camera.updateProjectionMatrix) camera.updateProjectionMatrix();
  const matKeys = new Set(), colorBuckets = new Set(), bucketCounts = {}, mapRgbCache = {};
  let meshes = 0, meshNodes = 0, colorSamples = 0, points = 0, texturedMeshes = 0, unspritedPoints = 0, visibleInFrustum = 0, hasMetallic = false;
  let lights = 0, lightIntensity = 0, litMaterials = 0;
  const siblingBoxes = [];
  const sampleMapRgb = (map) => {
    if (!map || !map.uuid) return null;
    if (Object.prototype.hasOwnProperty.call(mapRgbCache, map.uuid)) return mapRgbCache[map.uuid];
    let res = null;
    try {
      const img = map.image;
      if (img && img.width > 0 && img.height > 0 && typeof img.getContext === 'function') {
        const ctx = img.getContext('2d');
        if (ctx) {
          const pts = [[0.2,0.2],[0.8,0.2],[0.5,0.5],[0.2,0.8],[0.8,0.8]];
          let sr = 0, sg = 0, sb = 0;
          for (const pt of pts) {
            const px = ctx.getImageData(Math.min(img.width - 1, Math.floor(img.width * pt[0])), Math.min(img.height - 1, Math.floor(img.height * pt[1])), 1, 1).data;
            sr += px[0]; sg += px[1]; sb += px[2];
          }
          res = [sr / (pts.length * 255), sg / (pts.length * 255), sb / (pts.length * 255)];
        }
      }
    } catch (e) {}
    mapRgbCache[map.uuid] = res;
    return res;
  };
  const tmpBox = new THREE.Box3(), tmpM = new THREE.Matrix4(), tmpW = new THREE.Matrix4(), v = new THREE.Vector3();
  const corners = [];
  for (let i = 0; i < 8; i++) corners.push(new THREE.Vector3());
  const inFrustum = (b) => {
    if (!b || b.isEmpty()) return false;
    b.getCenter(v); v.project(camera);
    if (v.x >= -1 && v.x <= 1 && v.y >= -1 && v.y <= 1 && v.z >= -1 && v.z <= 1) return true;
    const mn = b.min, mx = b.max;
    corners[0].set(mn.x, mn.y, mn.z); corners[1].set(mn.x, mn.y, mx.z);
    corners[2].set(mn.x, mx.y, mn.z); corners[3].set(mn.x, mx.y, mx.z);
    corners[4].set(mx.x, mn.y, mn.z); corners[5].set(mx.x, mn.y, mx.z);
    corners[6].set(mx.x, mx.y, mn.z); corners[7].set(mx.x, mx.y, mx.z);
    for (let i = 0; i < 8; i++) {
      corners[i].project(camera);
      if (corners[i].x >= -1.05 && corners[i].x <= 1.05 && corners[i].y >= -1.05 && corners[i].y <= 1.05 && corners[i].z >= -1 && corners[i].z <= 1) return true;
    }
    return false;
  };
  scene.traverse((n) => {
    if (!n.visible) return;
    if (n.isLight) {
      lights += 1;
      lightIntensity += (typeof n.intensity === 'number' ? n.intensity : 1);
      return;
    }
    if (n.isPoints) {
      points += 1;
      const mats = Array.isArray(n.material) ? n.material : [n.material];
      mats.forEach((m) => { if (m && !m.map) unspritedPoints += 1; });
      return;
    }
    if (!n.isMesh || !n.geometry) return;
    const mats = Array.isArray(n.material) ? n.material : [n.material];
    const isBack = mats.some((m) => m && m.side === THREE.BackSide);
    if (!n.geometry.boundingBox) n.geometry.computeBoundingBox();
    const gb = n.geometry.boundingBox;
    if (gb) {
      const s = gb.getSize(new THREE.Vector3());
      if (isBack && Math.max(s.x, s.y, s.z) > 60) return;
    }
    meshNodes += 1;
    const cnt = n.isInstancedMesh ? Math.min(n.count || 1, 16) : 1;
    meshes += cnt;
    let hasTex = false;
    mats.forEach((m) => {
      if (!m) return;
      if (m.isMeshStandardMaterial || m.isMeshPhongMaterial || m.isMeshLambertMaterial || m.isMeshPhysicalMaterial) litMaterials += 1;
      matKeys.add((m.map ? m.map.uuid : (m.color ? m.color.getHex() : 0)) + ':' + (m.emissive ? m.emissive.getHex() : 0) + ':' + (m.roughness ?? ''));
      if (m.map || m.bumpMap || m.normalMap || m.roughnessMap) hasTex = true;
      if ((m.metalness || 0) >= 0.45) hasMetallic = true;
      if (m.color && typeof m.color.r === 'number') {
        let tr = m.color.r || 0, tg = m.color.g || 0, tb = m.color.b || 0;
        const mrgb = m.map ? sampleMapRgb(m.map) : null;
        if (mrgb) { tr *= mrgb[0]; tg *= mrgb[1]; tb *= mrgb[2]; }
        if (m.emissive && m.emissive.getHex && m.emissive.getHex() > 0) {
          const ei = Math.min(1, m.emissiveIntensity != null ? m.emissiveIntensity : 1);
          tr = Math.min(1, tr + (m.emissive.r || 0) * ei * 0.5);
          tg = Math.min(1, tg + (m.emissive.g || 0) * ei * 0.5);
          tb = Math.min(1, tb + (m.emissive.b || 0) * ei * 0.5);
        }
        const bk = `${Math.min(7, Math.floor(tr * 8))},${Math.min(7, Math.floor(tg * 8))},${Math.min(7, Math.floor(tb * 8))}`;
        colorBuckets.add(bk);
        bucketCounts[bk] = (bucketCounts[bk] || 0) + 1;
        colorSamples += 1;
      }
    });
    if (hasTex) texturedMeshes += cnt;
    if (gb) {
      if (n.isInstancedMesh) {
        for (var i = 0; i < Math.min(n.count || 0, 50); i++) {
          n.getMatrixAt(i, tmpM); tmpW.multiplyMatrices(n.matrixWorld, tmpM);
          tmpBox.copy(gb).applyMatrix4(tmpW);
          if (inFrustum(tmpBox)) { visibleInFrustum += 1; break; }
        }
      } else {
        tmpBox.copy(gb).applyMatrix4(n.matrixWorld);
        if (inFrustum(tmpBox)) visibleInFrustum += 1;
        const bs = tmpBox.getSize(new THREE.Vector3());
        if (Math.min(bs.x, bs.y, bs.z) >= 0.12 && Math.max(bs.x, bs.y, bs.z) <= 6.0 && siblingBoxes.length < 40) {
          siblingBoxes.push(tmpBox.clone());
        }
      }
    }
  });
  let clippingPairs = 0;
  const ov = new THREE.Box3();
  for (let i = 0; i < siblingBoxes.length; i++) {
    const a = siblingBoxes[i], asz = a.getSize(new THREE.Vector3());
    const avol = asz.x * asz.y * asz.z;
    for (let j = i + 1; j < siblingBoxes.length; j++) {
      const b = siblingBoxes[j];
      if (!a.intersectsBox(b)) continue;
      ov.copy(a).intersect(b);
      const osz = ov.getSize(new THREE.Vector3()), bsz = b.getSize(new THREE.Vector3());
      const ovol = osz.x * osz.y * osz.z, bvol = bsz.x * bsz.y * bsz.z;
      const minv = Math.min(avol, bvol);
      if (minv > 0 && (ovol / minv) > 0.25) clippingPairs += 1;
    }
  }
  let maxBucket = 0;
  Object.keys(bucketCounts).forEach((k) => { if (bucketCounts[k] > maxBucket) maxBucket = bucketCounts[k]; });
  return {
    probe_present: true, frames: p.frames || 0, meshes, points, lights,
    light_intensity: +lightIntensity.toFixed(2), lit_materials: litMaterials,
    clipping_pairs: clippingPairs,
    materials: matKeys.size, textured_meshes: texturedMeshes,
    textured_ratio: meshes > 0 ? +(texturedMeshes / meshes).toFixed(3) : 0,
    unsprited_points: unspritedPoints, visible_in_frustum: visibleInFrustum,
    distinct_colors: colorBuckets.size,
    dominant_color_share: (colorSamples > 0 && maxBucket > 0) ? +Math.min(1.0, maxBucket / colorSamples).toFixed(3) : 1.0,
    has_metallic: hasMetallic
  };
}"""


# Presses the page's Start/Play button (or its first button) the way a person would, if it can be seen.
_CLICK_START_JS = """(() => {
  const buttons = Array.from(document.querySelectorAll('button'));
  const start = buttons.find((b) => /start|play|begin|new game|restart/i.test(b.textContent || ''));
  const b = start || buttons[0];
  if (!b) return false;
  const r = b.getBoundingClientRect(), s = getComputedStyle(b);
  if (!(r.width > 0 && r.height > 0) || s.visibility === 'hidden' || s.display === 'none') return false;
  b.click();
  return true;
})()"""

# Only the pinned three.js file may load from the internet; anything else is refused and reported, as before.
_CSP = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'unsafe-inline' 'unsafe-eval' data: blob: "
        f"{THREE_URL}; worker-src blob: data:\">")
_WORK = Path(tempfile.gettempdir()) / "sc-verify"


def _with_csp(html: str) -> str:
    for pattern in (r"<head\b[^>]*>", r"<html\b[^>]*>", r"<!doctype[^>]*>"):
        m = re.search(pattern, html, re.I)
        if m:
            return html[:m.end()] + _CSP + html[m.end():]
    return _CSP + html


def _css_px(png: bytes) -> bytes:
    """Screenshots come at the screen's scaling (1.25x is 1200x800); the checks measure in page pixels (960x640)."""
    img = Image.open(io.BytesIO(png)).convert("RGB")
    size = (VIEWPORT["width"], VIEWPORT["height"])
    if img.size == size:
        return png
    out = io.BytesIO()
    img.resize(size, Image.LANCZOS).save(out, format="PNG")
    return out.getvalue()


def _sweep_old_work() -> None:
    """Folders a finished check couldn't delete straight away (the page's helper processes were still closing)."""
    try:
        for old in _WORK.iterdir():
            if time.time() - old.stat().st_mtime > 15:
                shutil.rmtree(old, ignore_errors=True)
    except OSError:
        pass


def _observe(exe: Path, html: str, kind: str, is_asset: bool, extra: dict[str, str] | None = None) -> dict:
    """Load the page once in sc-shot and collect everything the checks look at: two screenshots 600 ms apart, the
    page's measurements before and after pressing Start, the 3D probes, its errors and refused requests."""
    _WORK.mkdir(parents=True, exist_ok=True)
    _sweep_old_work()
    work = _WORK / uuid.uuid4().hex[:12]
    work.mkdir()
    try:
        (work / "app.html").write_text(_with_csp(html), "utf-8")
        steps: list[dict] = [{"wait": 1200}, {"shot": str(work / "a.png")}, {"wait": 600}, {"shot": str(work / "b.png")}]
        if not is_asset:
            steps += [{"eval": f"({_DOM_INSPECT_JS})()", "as": "dom_before"}, {"eval": _CLICK_START_JS, "as": "clicked"},
                      {"wait": 450}, {"shot": str(work / "after.png")}, {"eval": f"({_DOM_INSPECT_JS})()", "as": "dom_after"}]
        else:
            steps.append({"eval": "window.__ASSET_META__ || null", "as": "asset_meta"})
        if kind == "threejs" and not is_asset:
            steps.append({"eval": f"({_THREE_PROBE_EVAL_JS})()", "as": "probe"})
        for name, js in (extra or {}).items():
            steps.append({"eval": js, "as": f"x_{name}"})
        (work / "steps.json").write_text(json.dumps(steps), "utf-8")
        cmd = [str(exe), str(work / "app.html"), str(work / "final.png"), "--width", str(VIEWPORT["width"]),
               "--height", str(VIEWPORT["height"]), "--steps", str(work / "steps.json"), "--profile", str(work / "profile"),
               "--timeout-s", "30"]
        run = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines = [ln for ln in (run.stdout or "").splitlines() if ln.strip().startswith("{")]
        report = json.loads(lines[-1]) if lines else {"ok": False, "error": (run.stderr or "no output").strip()[:200]}
        if not report.get("ok"):
            raise RuntimeError(report.get("error") or "sc-shot failed")
        results = report.get("results") or {}
        if not report.get("loaded") or not (work / "a.png").is_file() or not (work / "b.png").is_file():
            raise RuntimeError("the page didn't finish loading")
        shot = lambda name: _css_px((work / name).read_bytes()) if (work / name).is_file() else None  # noqa: E731
        return {
            "shot_a": shot("a.png"), "shot_b": shot("b.png"),
            "shot_after": shot("after.png") if results.get("clicked") else None,
            "dom_before": results.get("dom_before") or {}, "dom_after": results.get("dom_after") or {},
            "probe": results.get("probe") or {}, "asset_meta": results.get("asset_meta"),
            "errors": [re.sub(r" \(app\.html:(\d+)\)$", r" (line \1)", str(e)) for e in report.get("errors") or []],
            "blocked": [str(u) for u in report.get("blocked") or []],
            "extra": {name: results.get(f"x_{name}") for name in (extra or {})},
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_check(
    exe: Path,
    html: str,
    kind: str,
    save_to: Path | None = None,
    *,
    ask: str = "",
    category: str = "",
    strict: bool = False,
    is_asset: bool = False,
    raw_source: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict:
    reasons: list[str] = []
    errors: list[str] = []
    error_count = 0
    extra_out: dict | None = None
    aborted: list[str] = []
    blank = True
    animated = False
    asset_meta: dict | None = None
    placement_score: int | None = None
    texture_score: int | None = None
    layout_score: int | None = None
    playability_score: int | None = None

    def _record_error(msg: str) -> None:
        nonlocal error_count
        error_count += 1
        if len(errors) < 30:
            errors.append(msg)

    try:
        seen = _observe(exe, html, kind, is_asset, extra)
        extra_out = seen.get("extra")
        for e in seen["errors"]:
            _record_error(e)
        aborted.extend(seen["blocked"])
        shot_a, shot_b, shot_after = seen["shot_a"], seen["shot_b"], seen["shot_after"]
        if save_to is not None:
            save_path = Path(save_to)
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_bytes(shot_a)

        blank, animated, stddev, mean_diff = _analyze_images(shot_a, shot_b)
        vis = _analyze_visual_detail(shot_a)
        dom_before, dom_after = seen["dom_before"], seen["dom_after"]
        if is_asset:
            asset_meta = seen["asset_meta"]

        if kind == "threejs" and not is_asset:
            areas = [c["area"] for c in (dom_before.get("canvases") or [])]
            if not any(area > 10000 for area in areas):
                reasons.append("missing_large_canvas")
            if not animated:
                reasons.append(f"static_threejs (diff={mean_diff:.3f})")

            probe = seen["probe"]
            placement_score = 100
            if probe.get("probe_present"):
                meshes = int(probe.get("meshes") or 0)
                points = int(probe.get("points") or 0)
                materials = int(probe.get("materials") or 0)
                tex_ratio = float(probe.get("textured_ratio") or 0.0)
                unsprited = int(probe.get("unsprited_points") or 0)
                vis_frustum = int(probe.get("visible_in_frustum") or 0)

                if meshes == 0 and points == 0:
                    reasons.append("empty_3d_scene")
                    placement_score -= 50
                elif meshes > 0 and vis_frustum == 0:
                    reasons.append("subject_offscreen_or_clipped")
                    errors.append("No 3D scene meshes projected inside the camera frustum; adjust camera position and lookAt target.")
                    placement_score -= 50

                if vis["center_stddev"] < 4.5 and vis["top2_share"] > 0.78:
                    reasons.append(
                        f"camera_clipped_or_empty_center (center_std={vis['center_stddev']:.1f}, top2={vis['top2_share']:.2f})"
                    )
                    errors.append("Camera appears clipped into geometry or facing an empty void; pull camera back to frame the subject.")
                    placement_score -= 55
                elif vis["top_share"] > 0.85:
                    placement_score -= 20

                if meshes > 0:
                    texture_score = round(min(65.0, tex_ratio * 65.0) + min(35.0, materials * 9.0))
                elif points > 0:
                    texture_score = 90 if unsprited == 0 else 25
                else:
                    texture_score = 0

                if strict:
                    d_colors = int(probe.get("distinct_colors") or 0)
                    _ds = probe.get("dominant_color_share")
                    dom_share = float(_ds) if _ds is not None else 1.0
                    if unsprited > 0:
                        reasons.append("square_particles_no_sprite")
                        errors.append("PointsMaterial is missing a circular CanvasTexture sprite 'map:'; particles render as squares.")
                    if meshes >= 3 and tex_ratio == 0 and materials < 3:
                        reasons.append(f"flat_untextured_3d_scene (textured=0/{meshes}, mats={materials})")
                        errors.append("3D scene lacks surface texturing; add procedural CanvasTexture or ASSET_KIT.mat materials.")
                    if meshes >= 5 and (d_colors < 2 or dom_share >= 0.85):
                        reasons.append(f"monotone_uniform_textures (colors={d_colors}, top_share={dom_share:.2f})")
                        errors.append("Give distinct 3D scene parts contrasting colors and surface finishes.")
                    if re.search(r"\b(?:lantern|torch|forge|furnace|brazier|fireplace|thruster|exhaust)\b", str(ask or ""), re.I) and not probe.get("has_metallic"):
                        reasons.append("illogical_flammable_material")
                        errors.append("Fire/heat fixtures (lanterns, torches, forges, thrusters) must use metallic parts (metalness >= 0.45), never wood alone.")
                    if int(probe.get("lit_materials") or 0) > 0 and (int(probe.get("lights") or 0) == 0 or float(probe.get("light_intensity") or 0) < 0.2):
                        reasons.append("unlit_3d_scene")
                        errors.append("3D scene has shaded materials but no active light sources; add HemisphereLight + DirectionalLight or PointLight.")
                        texture_score = min(texture_score, 35)
                    if re.search(r"\b(?:bounc|physics|collid|cubes?)\b", str(ask or ""), re.I) and int(probe.get("clipping_pairs") or 0) >= 2:
                        reasons.append(f"severe_mesh_clipping (pairs={probe.get('clipping_pairs')})")
                        errors.append("Physics/bouncing meshes overlap inside one another; implement pair-wise collision separation.")
                        placement_score -= 35
                    if placement_score < 50:
                        reasons.append(f"poor_3d_placement (score={placement_score})")
                    if texture_score < 35:
                        reasons.append(f"poor_3d_texturing (score={texture_score})")
            placement_score = max(0, min(100, placement_score))

        # Layout, Game Playability & Craft Checks
        src_for_craft = raw_source if raw_source is not None else html
        ask_l = str(ask or "").lower()
        is_game = (not is_asset) and (
            category == "game"
            or (strict and bool(re.search(r"\b(?:whack|mole|memory|match|brick|breaker|snake|pong|arcade)\b", ask_l)))
        )
        if not is_asset:
            dom = (
                dom_after
                if int(dom_after.get("board_count") or 0) >= int(dom_before.get("board_count") or 0)
                else dom_before
            )
            vw = int(dom.get("vw") or VIEWPORT["width"])
            vh = int(dom.get("vh") or VIEWPORT["height"])
            scroll_w = int(dom.get("scrollW") or vw)
            layout_score = 100
            if scroll_w > vw + 12 and (category == "css-layout" or is_game or strict):
                reasons.append(f"horizontal_overflow (scrollW={scroll_w}>{vw})")
                layout_score -= 30

            if category == "css-layout":
                if (
                    re.search(r"\b(?:pricing|grid|columns|gallery|masonry|split-screen|sidebar|dashboard)\b", ask_l)
                    and int(dom.get("layout_cols") or 1) < 2
                ):
                    reasons.append(f"collapsed_single_column_layout (cols={dom.get('layout_cols', 1)})")
                    errors.append("Layout collapsed into a single column; use CSS grid/flex side-by-side columns.")
                    layout_score -= 45

            if is_game:
                playability_score = 100
                canvases = dom.get("canvases") or []
                big_canvas = max(canvases, key=lambda c: c["area"]) if canvases else None
                has_live_canvas = False
                if big_canvas and big_canvas["area"] >= 40000:
                    c_std = _canvas_pixel_stddev(shot_after or shot_a, big_canvas, vw, vh)
                    if c_std >= 5.0:
                        has_live_canvas = True
                board_cnt = int(dom.get("board_count") or 0)
                if not has_live_canvas and board_cnt < 6:
                    reasons.append("missing_game_board")
                    errors.append("No visible game canvas or board (>= 6 cells/holes/cards) rendered after load or clicking Start.")
                    playability_score -= 60
                elif not has_live_canvas and board_cnt >= 6:
                    if re.search(r"\b(?:memory|match|card|whack|mole|grid|board|minesweeper|tic|puzzle)\b", ask_l):
                        cols = int(dom.get("unique_cols") or 0)
                        rows = int(dom.get("unique_rows") or 0)
                        if cols < 2 or rows < 2:
                            reasons.append(f"collapsed_single_column_grid (rows={rows}, cols={cols})")
                            errors.append(
                                f"Game board collapsed to {rows}x{cols}; use CSS display:grid with grid-template-columns: repeat(4, 1fr) so cards/holes form a 2D grid."
                            )
                            layout_score -= 45
                            playability_score -= 35
                    if int(dom.get("clipped_count") or 0) / max(1, board_cnt) > 0.20:
                        reasons.append(f"viewport_cropped_board ({dom.get('clipped_count')}/{board_cnt})")
                        errors.append("Game board items extend past the viewport; tighten sizing so the whole board fits cleanly.")
                        layout_score -= 35
                        playability_score -= 25

                if big_canvas and big_canvas["area"] >= 40000:
                    if big_canvas.get("clippedBottom") or big_canvas.get("clippedRight"):
                        reasons.append(
                            f"viewport_cropped_canvas (bottom={int(big_canvas['bottom'])}>{vh}, right={int(big_canvas['right'])}>{vw})"
                        )
                        errors.append(
                            f"Game canvas extends outside viewport ({int(big_canvas['right'])}x{int(big_canvas['bottom'])} vs {vw}x{vh}); fit canvas inside viewport."
                        )
                        layout_score -= 35
                        playability_score -= 30
                    if re.search(r"\b(?:brick|breaker|pong|paddle)\b", ask_l):
                        shots = [shot_a] + ([shot_after] if shot_after else [])
                        if not _canvas_bottom_has_paddle(shots, big_canvas, vw, vh):
                            reasons.append("missing_paddle_in_playfield")
                            errors.append("No visible paddle detected in bottom 30% of canvas (missing, un-rendered before start, or cropped offscreen).")
                            playability_score -= 45

                if strict and re.search(r"\b(?:memory|match|card|pair)\b", ask_l):
                    if int(dom.get("board_svg_total") or 0) >= 6 and int(dom.get("board_svg_unique") or 0) < 2 and int(dom.get("board_text_unique") or 0) < 3:
                        reasons.append("duplicate_game_svgs")
                        errors.append("Memory/matching cards all use the exact same <svg> graphic; draw distinct inline <svg> shapes per matching pair.")
                        playability_score -= 40

            if int(dom.get("broken_images") or 0) > 0:
                reasons.append(f"broken_images ({dom.get('broken_images')})")
                errors.append("Rendered page has broken <img> element(s); use self-contained inline <svg>, <canvas> data URLs, or layered CSS gradients instead of external URLs.")
                layout_score -= 35
            if dom.get("broken_ui_text"):
                reasons.append("broken_ui_text")
                errors.append(f"Visible UI contains unrendered value '{dom.get('broken_ui_text')}' (fix NaN / undefined / unescaped template string).")
                layout_score -= 40
            if strict and "palette" in ask_l and (int(dom.get("valid_hex_count") or 0) < 4 or int(dom.get("distinct_swatch_colors") or 0) < 4):
                reasons.append("missing_palette_swatches")
                errors.append("Color palette generator must render visible colored swatch cards alongside valid 6-digit #RRGGBB hex codes.")
                layout_score -= 35

            if strict and not is_asset:
                c_issues = craft_critique(src_for_craft, "threejs" if kind == "threejs" else "html", ask)
                for iss in c_issues:
                    if "Unicode emojis" in iss and "emoji_icons_used" not in reasons:
                        reasons.append("emoji_icons_used")
                        errors.append(iss)
                    elif "PointsMaterial" in iss and "square_particles_no_sprite" not in reasons:
                        reasons.append("square_particles_no_sprite")
                        errors.append(iss)
                    elif any(k in iss for k in ("missing windmill", "cart wheels", "hanging lantern", "character anatomy")):
                        if "missing_3d_subpart" not in reasons:
                            reasons.append("missing_3d_subpart")
                        errors.append(iss)
                if dom.get("visible_emoji") and "emoji" not in ask_l and "emoji_icons_used" not in reasons:
                    reasons.append("emoji_icons_used")
                    errors.append("Visible DOM contains Unicode emojis; replace them with crisp inline <svg> vector icons.")

        if aborted:
            reasons.append(f"external_requests ({len(aborted)})")
            for u in aborted[:5]:
                if len(errors) < 30:
                    errors.append(f"aborted: {u}")
        if error_count:
            reasons.append(f"runtime_errors ({error_count})")
            if playability_score is not None:
                playability_score -= 50
        if blank:
            reasons.append(f"blank_render (stddev={stddev:.2f})")
            if layout_score is not None:
                layout_score = 0
    except Exception as exc:
        msg = (str(exc).splitlines() or [type(exc).__name__])[0][:200]
        _record_error(f"harness: {msg}")
        reasons.append(f"load_failed: {msg}")

    if layout_score is not None:
        layout_score = max(0, min(100, layout_score))
    if playability_score is not None:
        playability_score = max(0, min(100, playability_score))
    parts = [s for s in (placement_score, texture_score, layout_score, playability_score) if s is not None]
    overall = 0 if (blank or error_count) else (round(sum(parts) / len(parts)) if parts else 100)
    out = {
        "ok": len(reasons) == 0,
        "reasons": reasons,
        "errors": errors,
        "blank": blank,
        "animated": animated,
        "scores": {
            "placement": placement_score,
            "texturing": texture_score,
            "layout": layout_score,
            "playability": playability_score,
            "overall": overall,
        },
    }
    if asset_meta is not None:
        out["asset_meta"] = asset_meta
    if extra:
        out["extra"] = extra_out or {}
    return out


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


def verify_html(
    html: str,
    kind: str = "html",
    page_ctx=None,
    save_to: Path | None = None,
    *,
    ask: str = "",
    category: str = "",
    strict: bool = False,
) -> dict:
    """Execute and visually check a self-contained HTML string in a hidden page (sc-shot)."""
    if isinstance(page_ctx, Verifier):
        return page_ctx.verify_html(html, kind, save_to=save_to, ask=ask, category=category, strict=strict)
    with Verifier() as v:
        return v.verify_html(html, kind, save_to=save_to, ask=ask, category=category, strict=strict)


_EMOJI_RX = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def _strip_js_comments(src: str) -> str:
    """Blank out // and /* ... */ comments while preserving line count/numbers."""
    def _blank_block(m: re.Match) -> str:
        return "\n" * m.group(0).count("\n")

    cleaned = re.sub(r"/\*[\s\S]*?\*/", _blank_block, src)
    return re.sub(r"(?<![:\"'])//[^\n]*", "", cleaned)


def craft_critique(src: str, kind: str = "html", ask: str = "") -> list[str]:
    """Static craft critique for iterative polish loops across Web UI, 3D scenes, and modular 3D assets."""
    text = str(src or "")
    ask_l = str(ask or "").lower()
    issues: list[str] = []

    if kind in ("html", "css", "together", "game") and "emoji" not in ask_l:
        no_cmt = _strip_js_comments(text)
        emoji_lines = [idx for idx, ln in enumerate(no_cmt.splitlines(), 1) if _EMOJI_RX.search(ln)]
        if emoji_lines:
            ln_str = ", ".join(str(n) for n in emoji_lines[:4])
            issues.append(f"Replace Unicode emojis (line {ln_str}) with crisp custom inline <svg> vector icons (clean paths/strokes).")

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
