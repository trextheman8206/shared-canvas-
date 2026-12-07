"""3D coding tools for the AI: check three.js code against the real r128 API before running it, render it hidden and
measure the scene (with exact camera numbers when the framing is off), and hand out tested building blocks.

A small local model's 3D code mostly fails in a few ways: it uses classes from newer three.js versions (or ones that
were never in the core file), it forgets the light and gets a black screen, the camera sits inside the model or looks
at nothing, or the scene never animates. All of these can be caught and fixed with exact instructions, which is
what these tools do. The API facts come from three.js r128 itself (three_r128_api.json, recorded by loading it).
"""
from __future__ import annotations

import difflib
import json
import math
import re
import tempfile
from functools import lru_cache
from pathlib import Path

from .code_verify import THREE_URL, Verifier

API_FILE = Path(__file__).with_name("three_r128_api.json")

# Names small models reach for that r128 doesn't have, with what to do instead.
REPLACEMENTS = {
    "Geometry": "Geometry was removed in r125: use THREE.BufferGeometry (or a built-in like BoxGeometry).",
    "Face3": "Face3 went with Geometry: use BufferGeometry with a position attribute and setIndex().",
    "CapsuleGeometry": "CapsuleGeometry arrived in r139: build a capsule from a CylinderGeometry and two SphereGeometry halves.",
    "OrbitControls": "OrbitControls isn't in the core file and can't load here: use get_3d_block('orbit_camera').",
    "GLTFLoader": "GLTFLoader isn't in the core file and models can't be downloaded here: build the shape from primitives.",
    "FontLoader": "FontLoader isn't in the core file: draw text on a canvas instead, get_3d_block('label').",
    "TextGeometry": "TextGeometry needs a font file that can't load here: use get_3d_block('label') for text.",
    "EffectComposer": "Post-processing isn't in the core file: fake a glow with emissive materials and additive sprites.",
    "UnrealBloomPass": "Bloom isn't in the core file: use emissive materials plus additive-blended sprites.",
    "SRGBColorSpace": "SRGBColorSpace is r152+: in r128 write renderer.outputEncoding = THREE.sRGBEncoding.",
    "ColorManagement": "ColorManagement is r150+: leave it out in r128.",
    "Math": "THREE.Math was renamed: use THREE.MathUtils.",
    "MeshLine": "MeshLine is a separate library: use THREE.Line or thin cylinders.",
}
PROPERTY_FIXES = [
    (re.compile(r"\.outputColorSpace\b"), "outputColorSpace is r152+: use renderer.outputEncoding = THREE.sRGBEncoding."),
    (re.compile(r"\.useLegacyLights\b"), "useLegacyLights is r155+: leave it out in r128."),
    (re.compile(r"\.applyMatrix\("), "applyMatrix() was renamed: use applyMatrix4()."),
    (re.compile(r"\.randomDirection\("), "Vector3.randomDirection() is newer than r128: pick a point on a sphere by hand "
                                          "(see get_3d_block('stars'))."),
    (re.compile(r"\.(vertices|faces)\b(?!\s*:)"), "geometry.vertices/faces belong to the removed Geometry: use geometry.attributes.position."),
    (re.compile(r"\bTHREE\.(\w+)BufferGeometry\b"), None),  # BoxBufferGeometry etc. are fine in r128: checked below
]
# What a method is called on, by the usual names, and the r128 class it is: catches invented methods like
# geometry.addPoints() (it's setFromPoints) that no amount of reading THREE.<name> would catch.
RECEIVERS = [
    (re.compile(r"\.geometry\.(\w+)\("), "BufferGeometry"),
    (re.compile(r"\b\w*[gG]eo(?:metry)?\.(\w+)\("), "BufferGeometry"),
    (re.compile(r"\.material\.(\w+)\("), "MeshStandardMaterial"),
    # (not WebGLRenderer: r128 creates its methods inside the constructor, so there's no list to check them against)
    (re.compile(r"\bscene\.(\w+)\("), "Scene"),
    (re.compile(r"\bcamera\.(\w+)\("), "PerspectiveCamera"),
    (re.compile(r"\.(?:position|scale)\.(\w+)\("), "Vector3"),
    (re.compile(r"\.rotation\.(\w+)\("), "Euler"),
    (re.compile(r"\.quaternion\.(\w+)\("), "Quaternion"),
    (re.compile(r"\.color\.(\w+)\("), "Color"),
    (re.compile(r"\bclock\.(\w+)\("), "Clock"),
]
OBJECT_METHODS = {"toString", "valueOf", "hasOwnProperty", "addEventListener", "removeEventListener", "dispatchEvent"}


def _method_problems(code: str, names: dict) -> list[tuple[int, str]]:
    found = []
    for rx, cls in RECEIVERS:
        item = names.get(cls) or {}
        known = set(item.get("methods", [])) | set(item.get("inherited", [])) | OBJECT_METHODS
        if not known:
            continue
        for m in rx.finditer(code):
            method = m.group(1)
            if method in known:
                continue
            close = difflib.get_close_matches(method, sorted(known), n=2, cutoff=0.6)
            hint = {"addPoints": "setFromPoints", "setVertices": "setAttribute('position', ...)"}.get(method)
            better = hint or (" or ".join(close) if close else "")
            found.append((m.start(1), f"{cls} has no {method}() in three.js r128." + (f" Use {better}." if better else "")))
    return found


LIT_MATERIALS = re.compile(r"\bMesh(Standard|Physical|Phong|Lambert|Toon)Material\b")
LIGHTS = re.compile(r"\b(AmbientLight|HemisphereLight|DirectionalLight|PointLight|SpotLight|RectAreaLight)\b|scene\.environment\s*=|setupLighting\(")


@lru_cache(maxsize=1)
def r128() -> dict:
    return json.loads(API_FILE.read_text("utf-8"))["names"]


def _line(code: str, at: int) -> int:
    return code.count("\n", 0, at) + 1


def lookup(name: str) -> dict:
    """What r128 has under a name: the class and its own and inherited methods, or the nearest real names."""
    names = r128()
    if name in names:
        item = names[name]
        return {"ok": True, "name": name, "kind": item["kind"], "methods": item.get("methods", [])[:80],
                "inherited": item.get("inherited", [])[:80]}
    close = difflib.get_close_matches(name, list(names), n=5, cutoff=0.6)
    return {"ok": False, "name": name, "error": REPLACEMENTS.get(name) or f"three.js r128 has no THREE.{name}.",
            "did_you_mean": close}


def check_code(code: str) -> dict:
    """Read three.js code without running it. Errors stop the scene from working; warnings make it look wrong.
    Each comes with its line and an exact fix."""
    code = str(code or "")
    errors: list[dict] = []
    warnings: list[dict] = []
    names = r128()

    def add(bucket: list, at: int | None, message: str, kind: str = "structure") -> None:
        # kind: "api" (not in r128), "load" (can't load here) are certain; "structure"/"lighting" are judged by a render
        item = {"line": _line(code, at) if at is not None else None, "message": message, "kind": kind}
        if item not in bucket and len(bucket) < 40:
            bucket.append(item)

    uses_three = "THREE." in code or "three.min.js" in code or re.search(r"from\s+['\"]three", code)
    if not uses_three:
        return {"ok": True, "three": False, "errors": [], "warnings": [], "summary": "No three.js code found."}
    for m in re.finditer(r"^\s*import\s[^;]*?from\s+['\"]([^'\"]+)['\"]", code, re.M):
        add(errors, m.start(), f"`import ... from '{m.group(1)}'` can't load here (no module server). Load three.js "
                               f'with <script src="{THREE_URL}"></script> and use the global THREE.', "load")
    tags = re.findall(r"<script[^>]+src=['\"]([^'\"]+)['\"]", code, re.I)
    three_tags = [t for t in tags if re.search(r"three(\.min)?\.js|/three@|/three/", t)]
    if "<html" in code.lower() or "<script" in code.lower():
        if not three_tags and "THREE." in code:
            add(errors, None, f'THREE is used but three.js is never loaded: add <script src="{THREE_URL}"></script> before your script.', "load")
        for t in three_tags:
            if t != THREE_URL:
                add(errors, code.find(t), f"Load exactly {THREE_URL} (r128): other three.js files and add-ons are blocked here.", "load")
    for m in re.finditer(r"\bTHREE\.([A-Za-z_$][\w$]*)", code):
        name = m.group(1)
        if name in names:
            continue
        hint = REPLACEMENTS.get(name)
        if not hint:
            close = difflib.get_close_matches(name, list(names), n=3, cutoff=0.72)
            hint = f"three.js r128 has no THREE.{name}." + (f" Did you mean {', '.join('THREE.' + c for c in close)}?" if close else "")
        add(errors, m.start(), hint, "api")
    for rx, hint in PROPERTY_FIXES:
        if hint:
            for m in rx.finditer(code):
                add(errors, m.start(), hint, "api")
    for at, message in _method_problems(code, names):
        add(errors, at, message, "api")
    if "WebGLRenderer" in code:
        if not re.search(r"(appendChild|append|prepend)\(\s*[\w.]*domElement\s*\)|\bcanvas\s*:", code):
            add(errors, code.find("WebGLRenderer"), "The renderer's canvas is never put on the page: document.body.appendChild(renderer.domElement).")
        if not re.search(r"\.setSize\(", code):
            add(warnings, code.find("WebGLRenderer"), "renderer.setSize(innerWidth, innerHeight) is missing: the canvas stays 300x150.")
        if not re.search(r"\.render\(\s*[\w.\[\]]+\s*,\s*[\w.\[\]]+\s*\)", code):
            add(errors, code.find("WebGLRenderer"), "Nothing is ever drawn: call renderer.render(scene, camera) every frame.")
        if not re.search(r"requestAnimationFrame\(|setAnimationLoop\(", code):
            add(warnings, None, "There's no animation loop, so the scene is a still picture: draw in a requestAnimationFrame loop and move something.")
        if not re.search(r"addEventListener\(\s*['\"]resize['\"]|onresize", code):
            add(warnings, None, "No resize handler: on resize set camera.aspect, camera.updateProjectionMatrix() and renderer.setSize().")
    if LIT_MATERIALS.search(code) and not LIGHTS.search(code):
        add(errors, LIT_MATERIALS.search(code).start(),
            "Standard/Phong/Lambert materials need light, and there is none: the scene renders black. Add "
            "get_3d_block('lights_day') or a HemisphereLight plus a DirectionalLight.", "lighting")
    if re.search(r"\.castShadow\s*=\s*true", code) and not re.search(r"shadowMap\.enabled\s*=\s*true", code):
        add(warnings, code.find(".castShadow"), "Shadows are cast but never enabled: renderer.shadowMap.enabled = true.")
    if "PerspectiveCamera" in code and not re.search(r"camera\w*\.position\.(set|[xyz]\s*=|copy)", code):
        add(warnings, code.find("PerspectiveCamera"), "The camera is never moved, so it sits at (0,0,0), usually inside the model. "
                                                       "Set camera.position and call camera.lookAt(target).")
    if re.search(r"PointsMaterial\(", code) and not re.search(r"\bmap\s*:", code):
        add(warnings, code.find("PointsMaterial"), "Particles without a sprite map draw as squares: get_3d_block('particles').")
    ok = not errors
    summary = ("Looks right for three.js r128." if ok and not warnings else
               f"{len(errors)} error(s) and {len(warnings)} warning(s): fix the errors first, each at its line.")
    return {"ok": ok, "three": True, "errors": errors, "warnings": warnings, "summary": summary}


# Runs after the page has drawn a while: what the scene really holds and where the camera really looks.
SCENE_STATS_JS = r"""(() => {
  const p = window.__THREE_PROBE__;
  if (!p || !p.scene || !p.camera || !window.THREE) return null;
  const s = p.scene, c = p.camera;
  s.updateMatrixWorld(true); c.updateMatrixWorld(true);
  const box = new THREE.Box3(), tmp = new THREE.Box3(), lights = [];
  let meshes = 0, triangles = 0, backdrops = 0;
  s.traverse((n) => {
    if (n.isLight) lights.push({type: n.type, intensity: Math.round((n.intensity || 0) * 100) / 100});
    if (!(n.isMesh || n.isPoints) || !n.visible || !n.geometry) return;
    const g = n.geometry;
    if (!g.boundingBox) g.computeBoundingBox();
    if (!g.boundingBox) return;
    tmp.copy(g.boundingBox).applyMatrix4(n.matrixWorld);
    const sz = tmp.getSize(new THREE.Vector3());
    if (Math.max(sz.x, sz.y, sz.z) > 400) { backdrops++; return; }  // sky domes and endless ground
    meshes += 1;
    const pos = g.attributes && g.attributes.position;
    triangles += g.index ? g.index.count / 3 : (pos ? pos.count / 3 : 0);
    box.union(tmp);
  });
  const dir = new THREE.Vector3(); c.getWorldDirection(dir);
  const out = {meshes, triangles: Math.round(triangles), lights, backdrops, frames: p.frames || 0,
               camera: {type: c.type, fov: c.fov || null, aspect: c.aspect || null, near: c.near, far: c.far,
                        position: c.position.toArray(), direction: dir.toArray()},
               background: s.background && s.background.isColor ? '#' + s.background.getHexString() : (s.background ? 'texture' : null),
               fog: !!s.fog};
  if (!box.isEmpty()) {
    const center = box.getCenter(new THREE.Vector3()), size = box.getSize(new THREE.Vector3());
    out.bbox = {center: center.toArray(), size: size.toArray()};
    out.camera_inside = box.containsPoint(c.position);
    const pts = [];
    for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y]) for (const z of [box.min.z, box.max.z]) {
      const v = new THREE.Vector3(x, y, z).project(c); pts.push(v);
    }
    const front = pts.filter((v) => v.z > -1 && v.z < 1);
    if (front.length) {
      const cl = (v) => Math.max(-1, Math.min(1, v));
      const xs = front.map((v) => cl(v.x)), ys = front.map((v) => cl(v.y));
      out.screen_share = Math.round(((Math.max(...xs) - Math.min(...xs)) * (Math.max(...ys) - Math.min(...ys))) / 4 * 1000) / 1000;
      const cv = center.clone().project(c);
      out.center_on_screen = [Math.round(cv.x * 100) / 100, Math.round(cv.y * 100) / 100, cv.z];
    } else {
      out.screen_share = 0;
    }
  }
  return out;
})()"""


def _r(v: float) -> float:
    return round(float(v), 2)


def framing(stats: dict) -> dict | None:
    """Where to put the camera so the whole subject fills about two thirds of the view: exact numbers a small model
    can paste, worked out from the scene's real bounding box and the camera's field of view."""
    box, cam = stats.get("bbox"), stats.get("camera") or {}
    if not box or not cam.get("fov"):
        return None
    numbers = [*(box.get("center") or []), *(box.get("size") or [])]
    # A broken scene (NaN positions, infinite sizes) comes back with nulls: no numbers to give then.
    if len(numbers) != 6 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in numbers):
        return None
    cx, cy, cz = box["center"]
    sx, sy, sz = box["size"]
    radius = max(0.5, math.sqrt(sx * sx + sy * sy + sz * sz) / 2)
    fov = math.radians(float(cam["fov"]))
    aspect = float(cam.get("aspect") or 1.5)
    fit = min(fov, 2 * math.atan(math.tan(fov / 2) * aspect))
    dist = radius / math.sin(fit / 2) * 1.15
    # A three-quarter view from a little above, like a product shot.
    px, py, pz = cx + dist * 0.55, cy + dist * 0.4, cz + dist * 0.73
    far = max(float(cam.get("far") or 0), dist * 4)
    return {"position": [_r(px), _r(py), _r(pz)], "look_at": [_r(cx), _r(cy), _r(cz)], "distance": _r(dist),
            "code": f"camera.position.set({_r(px)}, {_r(py)}, {_r(pz)}); camera.lookAt({_r(cx)}, {_r(cy)}, {_r(cz)});"
                    + (f" camera.far = {_r(far)}; camera.updateProjectionMatrix();" if far > float(cam.get('far') or 0) else "")}


def _brightness(png: Path) -> float | None:
    try:
        from PIL import Image, ImageStat
        return round(ImageStat.Stat(Image.open(png).convert("L")).mean[0], 1)
    except Exception:  # noqa: BLE001 - a missing picture only means no brightness reading
        return None


def inspect_code(code: str, ask: str = "", verifier: Verifier | None = None, shot_dir: Path | None = None) -> dict:
    """Render the page hidden (sc-shot, WebGL on) and measure it: the checker's verdict, the scene's real contents,
    brightness, and fixes with exact numbers. Also runs check_code, so one call covers both."""
    static = check_code(code)
    shot_dir = Path(shot_dir or tempfile.mkdtemp(prefix="sc3d-"))
    shot_dir.mkdir(parents=True, exist_ok=True)
    png = shot_dir / "scene.png"
    own = verifier is None
    verifier = verifier or Verifier()
    try:
        res = verifier.verify_html(code, "threejs", save_to=png, ask=ask, category="threejs", strict=True,
                                   extra={"stats": SCENE_STATS_JS})
    finally:
        if own:
            verifier.close()
    stats = (res.get("extra") or {}).get("stats") or {}
    fixes: list[str] = []
    light = _brightness(png) if png.is_file() else None
    frame = framing(stats) if stats else None
    if stats:
        share = stats.get("screen_share")
        if stats.get("camera_inside"):
            fixes.append(f"The camera is inside the model. {frame['code'] if frame else ''}".strip())
        elif share is not None and share < 0.04 and frame:
            fixes.append(f"The subject covers only {share:.0%} of the view (or none of it). {frame['code']}")
        elif share is not None and share > 0.95 and frame:
            fixes.append(f"The subject fills the whole view, so it's cropped. {frame['code']}")
        if not stats.get("lights") and LIT_MATERIALS.search(code):
            fixes.append("No lights in the scene, so lit materials are black: add get_3d_block('lights_day').")
        if stats.get("frames", 0) < 2:
            fixes.append("The scene drew at most once: render inside a requestAnimationFrame loop.")
    if light is not None and light < 18 and not res.get("blank"):
        fixes.append(f"The picture is very dark (average brightness {light}/255): raise light intensity or add a HemisphereLight.")
    for reason in res.get("reasons") or []:
        if reason.startswith("static_threejs") and not any("loop" in f for f in fixes):
            fixes.append("Nothing moves between frames: animate something (rotate the subject, bob a light, move clouds).")
    return {"ok": bool(res.get("ok")) and static["ok"], "checker": {k: res.get(k) for k in ("ok", "reasons", "errors", "blank", "animated", "scores")},
            "static": static, "scene": stats or None, "brightness": light, "framing": frame, "fixes": fixes,
            "screenshot": str(png) if png.is_file() else None}


def blocks() -> dict:
    from .three_blocks import BLOCKS
    return BLOCKS


def get_block(name: str) -> dict:
    found = blocks().get(name)
    if not found:
        return {"ok": False, "error": f"No 3D block called {name}. They are: {', '.join(blocks())}"}
    return {"ok": True, "name": name, "about": found["about"], "use": found["use"], "code": found["code"]}


CHECK_3D_TOOL = {
    "name": "check_3d",
    "description": "Check three.js code against the real three.js r128 (the version this app runs) without running it: "
                   "names that don't exist in r128, missing lights (black scene), missing render loop, camera never placed, "
                   "and more, each with its line and the exact fix. Leave `code` out to check the Code editor's file.",
    "parameters": {"type": "object", "properties": {"code": {"type": "string", "description": "The HTML or JS to check"}}},
}
INSPECT_3D_TOOL = {
    "name": "inspect_3d",
    "description": "Render a three.js page hidden and measure it: what's in the scene, how much of the view it fills, "
                   "whether the camera is inside the model, lights, brightness, whether it animates, errors. When the "
                   "framing is off it gives the exact camera.position/lookAt to paste. Leave `code` out for the Code editor's file.",
    "parameters": {"type": "object", "properties": {"code": {"type": "string"},
                                                    "ask": {"type": "string", "description": "What the scene is meant to show"}}},
}
BLOCK_3D_TOOL = {
    "name": "get_3d_block",
    "description": "Get a tested three.js r128 building block to paste in (each is checked to render without errors). "
                   "Start new scenes from 'starter'. Names: " + ", ".join(f"{k} ({v['about']})" for k, v in blocks().items()),
    "parameters": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string", "enum": list(blocks())}}},
}
LOOKUP_3D_TOOL = {
    "name": "three_lookup",
    "description": "Look up a three.js r128 class or constant: whether it exists in this version and its methods, or the "
                   "nearest real names. Use it before using anything you're unsure of.",
    "parameters": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string", "description": "e.g. CapsuleGeometry"}}},
}
THREE_TOOLS = [CHECK_3D_TOOL, INSPECT_3D_TOOL, BLOCK_3D_TOOL, LOOKUP_3D_TOOL]
THREE_TOOL_NAMES = {t["name"] for t in THREE_TOOLS}

def scaffold_note() -> str:
    """For a brand-new 3D page: a tested, working page to build on, so a small model edits instead of wiring from zero."""
    return ("Build on this tested starter page (it already renders, lights, resizes and animates): keep its renderer, camera, "
            "lights, resize handler and loop; replace `subject` with what was asked, add more meshes, and push anything that "
            "moves into `updates` as a function (dt, t). Return the whole finished page.\n\n" + blocks()["starter"]["code"])


# For the code-writing prompt: the r128 facts that matter most, in a few lines.
R128_NOTE = (
    "three.js here is r128, loaded with <script src=\"" + THREE_URL + "\"></script> (global THREE; no imports). "
    "r128 has no CapsuleGeometry, no Geometry/Face3 (use BufferGeometry), no OrbitControls/GLTFLoader/FontLoader/EffectComposer "
    "(they're add-ons that can't load here), and uses renderer.outputEncoding = THREE.sRGBEncoding (not outputColorSpace). "
    "Lit materials need lights; place the camera with camera.position.set(...) and camera.lookAt(...); animate in a "
    "requestAnimationFrame loop; handle window resize."
)
