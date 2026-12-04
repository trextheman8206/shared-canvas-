"""Focused coding, inspection, patching, and execution tools for the local AI across Three.js, HTML/JS, Python, and Rust."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from .code_workflow import MAX_ASSET_BYTES, MAX_CODE_BYTES, apply_repair, slugify_asset

NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

CODING_TOOLS: tuple[dict, ...] = (
    {
        "name": "inspect_project",
        "description": (
            "Inspect the current Code workspace: active file, language, line counts, defined functions/classes/structs, "
            "all modular assets in assets/*.js (kind, meshes, craft score), and quick static warnings."
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "read_code_lines",
        "description": (
            "Read a 1-based line range from 'main' or an asset file like 'assets/knight.js' with line numbers shown."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "'main' or 'assets/<name>.js' (defaults to active file)"},
                "start_line": {"type": "integer", "minimum": 1, "description": "1-based start line (default 1)"},
                "end_line": {"type": "integer", "minimum": 1, "description": "1-based inclusive end line (max 120 lines)"},
            },
            "required": [],
        },
    },
    {
        "name": "search_code",
        "description": "Search main.html and/or modular assets/*.js for a text or regex pattern and return matching lines.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Text or regex pattern to search for"},
                "file": {"type": "string", "description": "'all' (default), 'main', or 'assets/<name>.js'"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "patch_code",
        "description": (
            "Apply targeted edits (line, lines, insert_after, or find/replace) to 'main' or an asset file, validate syntax, "
            "and automatically roll back if a syntax or compiler error would be introduced."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "'main' or 'assets/<name>.js' (defaults to active file)"},
                "changes": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 8,
                    "description": "List of edits: {line, replace}, {lines:[a,b], replace}, {insert_after, text}, or {find, replace}",
                    "items": {"type": "object"},
                },
            },
            "required": ["changes"],
        },
    },
    {
        "name": "run_python",
        "description": (
            "Run Python code (and optional assert tests) in an isolated temp sandbox and return exit code, stdout, stderr, "
            "and exact line numbers for any syntax or runtime error."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python code to execute (defaults to active Code buffer)"},
                "tests": {"type": "string", "description": "Optional Python test/assert snippet appended after code"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Seconds before timeout (default 5)"},
            },
            "required": [],
        },
    },
    {
        "name": "check_rust",
        "description": (
            "Compile, check, test, or run Rust code (edition 2021) using rustc and return structured compiler diagnostics "
            "with line numbers and suggestions."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Rust source (defaults to active Code buffer)"},
                "mode": {"type": "string", "enum": ["check", "test", "run"], "description": "'check' (fast), 'test' (runs #[test]), or 'run' (runs main)"},
                "timeout": {"type": "integer", "minimum": 2, "maximum": 15, "description": "Seconds before timeout (default 10)"},
            },
            "required": [],
        },
    },
    {
        "name": "run_js_check",
        "description": (
            "Fast syntax & Three.js pitfall validator for HTML <script> tags, JavaScript, or modular assets/*.js "
            "before launching browser preview."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "'main', 'assets/<name>.js', or leave empty to check active file"},
                "code": {"type": "string", "description": "Optional inline JS/HTML override to validate"},
            },
            "required": [],
        },
    },
    {
        "name": "list_asset_kit",
        "description": (
            "Return copy-ready signatures for window.ASSET_KIT sculpted 3D builders, PBR normal-mapped materials, "
            "foliage/terrain/cobbles, and shaders."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["all", "materials", "character", "building", "nature", "scene"],
                    "description": "Filter by helper category",
                },
            },
            "required": [],
        },
    },
    {
        "name": "work_notes",
        "description": (
            "Your own notes for this Code workspace, kept on disk so they survive when your memory of the chat is "
            "compressed or a new chat starts. Read them first when you pick up a task. Add a short line whenever you finish "
            "a step, find something broken, or decide something: what you did, which file, what's broken, what's next."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["read", "add", "replace", "clear"], "description": "read (default), add one entry, replace all of them, or clear"},
                "text": {"type": "string", "description": "add/replace: the note. Keep entries short and concrete, e.g. 'DONE knight walk cycle in assets/knight.js; BROKEN shield floats, fix position next'"},
            },
            "required": [],
        },
    },
)

CODING_TOOL_NAMES = frozenset(t["name"] for t in CODING_TOOLS)

ASSET_KIT_DOCS: dict[str, dict[str, str]] = {
    "materials": {
        "K.mat(THREE, preset, opts)": "Presets: bark, foliage, wood, stone, shingles, metal, chainmail, grass, fabric, plaster. Generates albedo + bump + Sobel normalMap.",
        "K.pineBoughTex(THREE)": "256x256 alpha-cutout painted conifer needle spray texture for InstancedMesh foliage cards.",
        "K.windowTex(THREE)": "256x256 warm hearth-glow diamond-leaded cottage window texture (use as map + emissiveMap).",
        "K.heraldryTex(THREE)": "256x256 royal-navy & embossed gold heraldic shield face texture.",
        "K.ivyLeafTex(THREE)": "64x64 alpha-cutout heart-shaped glossy ivy leaf texture for InstancedMesh climbing vines.",
    },
    "character": {
        "K.sculptCuirass(THREE, steelMat, goldMat)": "Anatomical fluted Gothic cuirass with center chest keel, gorget, 3 fauld lames & 4 hinged tassets.",
        "K.pauldronStack(THREE, side, steelMat, goldMat)": "3-plate layered crescent shoulder pauldrons (-1 left, +1 right, or 0/2 for paired shoulders) with gold trim ribs.",
        "K.knightHelm(THREE, steelMat, darkSteelMat, goldMat, plumeMat)": "Armet/Sallet V-beak helmet + gold crest + 5-ribbon TubeGeometry plume; returns THREE.Group directly (with .plume).",
        "K.poleynKnee(THREE, steelMat, goldMat)": "Winged beveled diamond knee-cop with gold boss stud.",
        "K.kiteShield(THREE, w, h, bodyMat, rimMat, emblemMat)": "Beveled curved heraldic shield (also accepts material/texture args); returns THREE.Group with .mesh.",
        "K.sword(THREE, len, steelMat, goldMat, gripMat)": "Beveled tapered broadsword with guard & pommel (also accepts material-first args); returns THREE.Group with .mesh.",
        "K.cape(THREE, wTop, wBot, h, mat)": "Pleated double-sided cloth cloak ready for vertex wave animation.",
    },
    "building": {
        "K.shingledRoof(THREE, w, h, d, overhang, tileColors, woodMat, wallMat, seed)": "Gable roof with ~360 instanced staggered 3D tiles, exposed rafter tails & crossed finials.",
        "K.stoneBlockStack(THREE, blocks, baseColors, seed)": "InstancedMesh of beveled 3D stone blocks; blocks=[[x,y,z,sx,sy,sz,ry],...].",
        "K.chimney(THREE, stoneMat, seed)": "Tapered stacked-stone cottage chimney with terracotta pots & animated smoke; returns THREE.Group with .update(dt,t).",
        "K.windowFrame(THREE, w, h, woodMat, glassMat, shutterMat)": "Mullioned window with sill and angled shutters (pass K.windowTex glassMat for hearth glow).",
        "K.archDoor(THREE, w, h, woodMat, stoneMat, metalMat)": "Arched plank oak door with stone surround, iron straps & brass ring.",
        "K.gableRoof(THREE, w, h, d, overhang, roofMat, trimMat, wallMat)": "Clean sloped A-frame roof with bargeboards and ridge beam.",
    },
    "nature": {
        "K.pineCanopy(THREE, opts)": "{ trunkH, baseR, seed } -> curved fluted trunk, 5 root buttresses, branches & 400+ instanced curved 3D pine-needle fronds; returns THREE.Group directly (with .crown).",
        "K.grassField(THREE, count, radius, excludeFn, seed)": "Instanced 3-blade curved 3D meadow grass tufts + wildflowers; returns THREE.Group directly (with .update(dt,t)).",
        "K.cobblePath(THREE, curveFn, width, count, seed)": "Instanced beveled 3D cobblestones winding along curveFn(u) -> [x,z].",
        "K.foliageCluster(THREE, radius, color, seed)": "Multi-lobe organic displaced foliage shrub cluster.",
        "K.displace(geom, amp, seed)": "Multi-octave vertex displacement + recomputed normals.",
    },
    "scene": {
        "K.setupLighting(THREE, renderer, scene, preset)": "Presets: studio, sunset, forest, day, night. Sets ACESFilmic, PCFSoftShadowMap, PMREM scene.environment, skyDome, fog, dust; returns { update(dt,t), setPreset }.",
        "K.terrain(THREE, radius, hills, color, pathFn)": "72x72 vertex-colored terrain blending dirt along pathFn(x,z) with smooth grassy meadow hills.",
        "K.particles(THREE, count, opts)": "Soft radial sprite particles; pass { smoke: true, size, opacity, rise } for continuous rising smoke.",
        "K.lathePart(THREE, pairs, segs, mat)": "Revolved smooth LatheGeometry from [[r,y],...] profile points.",
    },
}


def _resolve_target(workspace: Any, file_arg: str | None) -> tuple[str, str, str]:
    """Return (target_key, display_name, source_text) from workspace.state."""
    state = getattr(workspace, "state", None) if workspace is not None else {}
    if not isinstance(state, dict):
        state = {}
    assets = state.get("assets") if isinstance(state.get("assets"), dict) else {}
    active = str(file_arg or state.get("active_file") or "main").strip()
    if active.lower() in ("", "main", "main.html"):
        return "main", "main.html", str(state.get("code") or "")
    slug = active[6:] if active.startswith("asset:") else re.sub(r"^assets/", "", active).removesuffix(".js")
    slug = slugify_asset(slug)
    entry = assets.get(slug)
    code = str(entry.get("code") or "") if isinstance(entry, dict) else ""
    return f"asset:{slug}", f"assets/{slug}.js", code


def _extract_symbols(text: str, kind: str) -> list[str]:
    patterns = {
        "python": r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)",
        "rust": r"^\s*(?:pub\s+)?(?:async\s+)?(?:fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)",
        "js": r"(?:function\s+([A-Za-z_$][\w$]*)|(?:const|let|var|class)\s+([A-Za-z_$][\w$]*)\s*=|window\.ASSETS\[['\"]([a-z0-9_]+)['\"]\])",
    }
    rx = re.compile(patterns.get(kind, patterns["js"]), re.M)
    found: list[str] = []
    for m in rx.finditer(text):
        sym = next((g for g in m.groups() if g), None)
        if sym and sym not in found:
            found.append(sym)
        if len(found) >= 30:
            break
    return found


def run_python_code(code: str, tests: str = "", timeout: int = 5) -> dict[str, Any]:
    """Syntax-check and execute Python source inside an isolated temp directory."""
    src = str(code or "")
    if tests and str(tests).strip():
        src = src.rstrip() + "\n\n" + str(tests).strip() + "\n"
    if not src.strip():
        return {"ok": False, "exit_code": 1, "stdout": "", "stderr": "No Python code provided.", "errors": [{"line": 0, "column": 0, "message": "No Python code provided."}]}
    try:
        compile(src, "code.py", "exec", dont_inherit=True)
    except SyntaxError as exc:
        err = {"line": exc.lineno or 0, "column": exc.offset or 0, "message": exc.msg or "SyntaxError"}
        return {"ok": False, "exit_code": 1, "stdout": "", "stderr": f"SyntaxError (line {err['line']}): {err['message']}", "errors": [err]}
    except ValueError as exc:
        err = {"line": 0, "column": 0, "message": str(exc)}
        return {"ok": False, "exit_code": 1, "stdout": "", "stderr": str(exc), "errors": [err]}

    t_sec = max(1, min(10, int(timeout or 5)))
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "script.py"
        script.write_text(src, encoding="utf-8")
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(script)],
                cwd=tmp,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=t_sec,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            msg = f"Python execution timed out after {t_sec}s"
            return {"ok": False, "exit_code": 124, "stdout": "", "stderr": msg, "duration_ms": round((time.monotonic() - t0) * 1000), "errors": [{"line": 0, "column": 0, "message": msg}]}

    ms = round((time.monotonic() - t0) * 1000)
    stdout = (proc.stdout or "")[:4096]
    stderr = (proc.stderr or "")[:4096]
    errors: list[dict[str, Any]] = []
    if proc.returncode != 0:
        line_no = 0
        matches = list(re.finditer(r'File "[^"]*script\.py", line (\d+)', stderr))
        if matches:
            line_no = int(matches[-1].group(1))
        tail = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
        msg = tail[-1] if tail else f"Exited with code {proc.returncode}"
        errors.append({"line": line_no, "column": 0, "message": msg})
    return {"ok": proc.returncode == 0, "exit_code": proc.returncode, "stdout": stdout, "stderr": stderr, "duration_ms": ms, "errors": errors}


def check_rust_code(code: str, mode: str = "check", timeout: int = 10) -> dict[str, Any]:
    """Compile, test, or run Rust source (edition 2021) via rustc in an isolated temp dir."""
    src = str(code or "")
    if not src.strip():
        return {"ok": False, "exit_code": 1, "output": "", "errors": [{"line": 0, "column": 0, "message": "No Rust code provided."}], "warnings": []}
    rustc = shutil.which("rustc")
    if not rustc:
        return {"ok": False, "exit_code": 1, "output": "", "errors": [{"line": 0, "column": 0, "message": "rustc not found on PATH."}], "warnings": []}

    mode = mode if mode in ("check", "test", "run") else "check"
    has_main = bool(re.search(r"\bfn\s+main\s*\(", src))
    if mode == "run" and not has_main:
        return {"ok": False, "exit_code": 1, "output": "", "errors": [{"line": 0, "column": 0, "message": "mode='run' requires fn main(). Use mode='check' or mode='test' for library code."}], "warnings": []}

    t_sec = max(2, min(15, int(timeout or 10)))
    t0 = time.monotonic()
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as tmp:
        rs_path = Path(tmp) / "main.rs"
        rs_path.write_text(src, encoding="utf-8")
        out_bin = Path(tmp) / ("prog.exe" if os.name == "nt" else "prog")
        cmd = [rustc, "--edition=2021", "--error-format=json", str(rs_path)]
        if mode == "check":
            if has_main:
                cmd.extend(["--emit=metadata", "--out-dir", tmp])
            else:
                cmd.extend(["--crate-type=lib", "--emit=metadata", "--out-dir", tmp])
        elif mode == "test":
            cmd.extend(["--test", "-o", str(out_bin)])
        else:
            cmd.extend(["-o", str(out_bin)])

        try:
            comp = subprocess.run(
                cmd, cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=t_sec, creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            msg = f"rustc timed out after {t_sec}s"
            return {"ok": False, "exit_code": 124, "output": "", "errors": [{"line": 0, "column": 0, "message": msg}], "warnings": []}

        for raw in (comp.stderr or "").splitlines():
            raw = raw.strip()
            if not raw.startswith("{"):
                continue
            try:
                diag = json.loads(raw)
            except ValueError:
                continue
            if diag.get("$message_type") != "diagnostic":
                continue
            lvl = str(diag.get("level") or "")
            if lvl not in ("error", "warning"):
                continue
            spans = diag.get("spans") or []
            primary = next((s for s in spans if s.get("is_primary")), spans[0] if spans else {})
            entry: dict[str, Any] = {
                "line": int(primary.get("line_start") or 0),
                "column": int(primary.get("column_start") or 0),
                "level": lvl,
                "message": str(diag.get("message") or ""),
            }
            if isinstance(diag.get("code"), dict) and diag["code"].get("code"):
                entry["code"] = str(diag["code"]["code"])
            suggs = [s.get("suggested_replacement") for s in spans if s.get("suggested_replacement")]
            if not suggs:
                for child in diag.get("children") or []:
                    for s in child.get("spans") or []:
                        if s.get("suggested_replacement"):
                            suggs.append(s["suggested_replacement"])
            if suggs:
                entry["suggestion"] = str(suggs[0])[:160]
            if lvl == "error":
                errors.append(entry)
            elif len(warnings) < 10:
                warnings.append(entry)

        if comp.returncode != 0 and not errors:
            errors.append({"line": 0, "column": 0, "message": (comp.stderr or "rustc failed")[:500]})

        if comp.returncode != 0 or mode == "check":
            return {
                "ok": comp.returncode == 0,
                "mode": mode,
                "exit_code": comp.returncode,
                "output": "",
                "duration_ms": round((time.monotonic() - t0) * 1000),
                "errors": errors[:20],
                "warnings": warnings,
            }

        try:
            run = subprocess.run(
                [str(out_bin)], cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=t_sec, creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            msg = f"Compiled Rust binary timed out after {t_sec}s"
            return {"ok": False, "mode": mode, "exit_code": 124, "output": "", "duration_ms": round((time.monotonic() - t0) * 1000), "errors": [{"line": 0, "column": 0, "message": msg}], "warnings": warnings}

        output = ((run.stdout or "") + ("\n" + run.stderr if run.stderr else "")).strip()[:4096]
        if run.returncode != 0:
            errors.append({"line": 0, "column": 0, "message": f"Rust binary failed (exit {run.returncode}): {output[:300]}"})
        return {
            "ok": run.returncode == 0 and not errors,
            "mode": mode,
            "exit_code": run.returncode,
            "output": output,
            "duration_ms": round((time.monotonic() - t0) * 1000),
            "errors": errors[:20],
            "warnings": warnings,
        }


def _node_check_js(js: str, line_offset: int = 0) -> list[dict[str, Any]]:
    node = shutil.which("node")
    if not node or not js.strip():
        return []
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "check.js"
        p.write_text(js, encoding="utf-8")
        try:
            res = subprocess.run(
                [node, "--check", str(p)], cwd=tmp, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=5, creationflags=NO_WINDOW,
            )
        except Exception:
            return []
    if res.returncode == 0:
        return []
    stderr = res.stderr or ""
    m = re.search(r"check\.js:(\d+)", stderr)
    rel_line = int(m.group(1)) if m else 1
    msg_lines = [ln.strip() for ln in stderr.splitlines() if "Error:" in ln or ln.strip()]
    err_line = next((ln for ln in reversed(msg_lines) if "Error" in ln), msg_lines[-1] if msg_lines else "JavaScript SyntaxError")
    return [{"line": max(1, line_offset + rel_line), "column": 0, "message": err_line[:240]}]


_KIT_NAMES: frozenset[str] | None = None
MATH_UTILS = frozenset("DEG2RAD RAD2DEG generateUUID clamp euclideanModulo mapLinear inverseLerp lerp damp pingpong smoothstep smootherstep "
                       "randInt randFloat randFloatSpread seededRandom degToRad radToDeg isPowerOfTwo ceilPowerOfTwo floorPowerOfTwo "
                       "setQuaternionFromProperEuler normalize denormalize".split())


def kit_names() -> frozenset[str]:
    """Every function window.ASSET_KIT really has: read from the kit itself, so it's never out of date."""
    global _KIT_NAMES
    if _KIT_NAMES is None:
        names: set[str] = set()
        try:
            from .code_verify import _asset_kit_js
            found = re.search(r"ASSET_KIT\s*=\s*\{([^}]*)\}", _asset_kit_js())
            if found:
                names = set(re.findall(r"(\w+)\s*:", found.group(1)))
        except Exception:
            pass
        names |= {m.group(1) for docs in ASSET_KIT_DOCS.values() for k in docs for m in [re.match(r"K\.(\w+)", k)] if m}
        _KIT_NAMES = frozenset(names)
    return _KIT_NAMES


def api_mistakes(src: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Calls to things that don't exist, which pass a syntax check and then crash in the preview: ASSET_KIT functions
    that aren't there, THREE.MathUtils functions that aren't there (sin, cos...), and animation that grows forever."""
    import difflib
    errors: list[dict[str, Any]] = []
    warnings: list[str] = []
    kits = set(re.findall(r"\b(?:const|let|var)\s+(\w+)\s*=\s*window\.ASSET_KIT\b", src)) | {"ASSET_KIT"}
    maths = set(re.findall(r"\b(?:const|let|var)\s+(\w+)\s*=\s*THREE\.MathUtils\b", src)) | {"MathUtils"}
    known = kit_names()
    lines = src.split("\n")
    for number, line in enumerate(lines, 1):
        for alias, name in re.findall(r"\b(\w+)\.(\w+)\s*\(", line):
            if alias in kits and known and name not in known:
                close = difflib.get_close_matches(name, known, n=2)
                errors.append({"line": number, "column": 0, "message": f"ASSET_KIT has no function {name}()" + (f"; did you mean {' or '.join(close)}?" if close else "; call list_asset_kit for the real ones.")})
            elif alias in maths and name not in MATH_UTILS:
                errors.append({"line": number, "column": 0, "message": f"THREE.MathUtils has no {name}(); use Math.{name}() for plain maths." if hasattr(__import__("math"), name) else f"THREE.MathUtils has no {name}()."})
        if re.search(r"getObjectByProperty\(\s*['\"]\w+\.\w+", line):
            warnings.append(f"Line {number}: getObjectByProperty can't search a nested property like userData.x; keep references to the parts in create() instead.")
        if re.search(r"\.lerp\([^)]*\bt\s*\*", line) and "sin" not in line and "cos" not in line:
            warnings.append(f"Line {number}: lerp with t (the running time) keeps growing forever, so the motion runs away; use Math.sin(t * speed) for back-and-forth motion.")
    if re.search(r"^\s*let\s+g\s*;", src, re.M) and re.search(r"\bupdate\s*\([^)]*\)\s*\{[^}]*\bg\.", src, re.S):
        warnings.append("update() uses a shared module variable instead of the obj it's given, so two copies of this asset would move as one.")
    return errors, warnings


def check_js_html(source: str, language: str = "html", target: str = "main", has_assets: bool = False) -> dict[str, Any]:
    """Validate HTML/JS syntax with Node and check Three.js/sandbox pitfalls."""
    src = str(source or "")
    errors: list[dict[str, Any]] = []
    warnings: list[str] = []
    found_errors, found_warnings = api_mistakes(src)
    errors.extend(found_errors)
    warnings.extend(found_warnings)

    if re.search(r"\beval\s*\(|\bnew\s+Function\b", src):
        warnings.append("Code uses eval() or new Function(), which is blocked in the preview sandbox.")
    if re.search(r"\bTHREE\.OrbitControls\b", src):
        warnings.append("THREE.OrbitControls is not bundled in core three.min.js r128; implement pointer drag yaw/pitch directly.")

    if target.startswith("asset:") or language == "javascript":
        errors.extend(_node_check_js(src, 0))
        if target.startswith("asset:") and "window.ASSETS" not in src and not re.search(r"\bfunction\s+(?:create|draw)\b", src):
            errors.append({"line": 1, "column": 0, "message": "Modular asset must register on window.ASSETS['name'] with create() or draw()."})
        if re.search(r"\bTHREE\.MeshStandardMaterial\b|\bTHREE\.Group\b", src) and "ASSET_KIT" not in src and target.startswith("asset:"):
            warnings.append("Consider using window.ASSET_KIT helpers (K.mat, K.sculptCuirass, K.shingledRoof, K.pineCanopy) for rich detail.")
        return {"ok": not errors, "errors": errors, "warnings": warnings}

    opened = len(re.findall(r"<script\b", src, re.I))
    closed = len(re.findall(r"</script\s*>", src, re.I))
    if opened != closed:
        errors.append({"line": 1, "column": 0, "message": f"Mismatched <script> tags ({opened} opened, {closed} closed)."})

    for m in re.finditer(r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>", src, re.I | re.S):
        line_off = src[:m.start(1)].count("\n")
        errors.extend(_node_check_js(m.group(1), line_off))

    if re.search(r"\bTHREE\.", src) and "three.min.js" not in src and not has_assets:
        errors.append({"line": 1, "column": 0, "message": 'Uses global THREE without <script crossorigin="anonymous" src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>.'})

    return {"ok": not errors, "errors": errors, "warnings": warnings}


NOTES_DIR = Path(__file__).resolve().parents[1] / "data" / "work_notes"
NOTES_LIMIT = 12000  # characters: older entries drop off the top


def work_notes(workspace_id: str, action: str = "read", text: str = "", folder: Path | None = None) -> dict[str, Any]:
    """The AI's own notes for one workspace, on disk, so they outlive a compressed or new chat."""
    path = (folder or NOTES_DIR) / (re.sub(r"[^\w.-]", "_", workspace_id)[:80] + ".md")
    current = path.read_text("utf-8") if path.exists() else ""
    if action == "read":
        return {"ok": True, "notes": current or "(no notes yet: add one when you finish a step)"}
    if action in ("add", "replace") and not text.strip():
        return {"ok": False, "error": "Give the note text."}
    if action == "add":
        current = (current.rstrip("\n") + "\n" if current else "") + time.strftime("- %Y-%m-%d %H:%M ") + " ".join(text.split())[:600] + "\n"
    elif action == "replace":
        current = text.strip()[:NOTES_LIMIT] + "\n"
    elif action == "clear":
        current = ""
    else:
        return {"ok": False, "error": f"Unknown action {action}: use read, add, replace or clear."}
    if len(current) > NOTES_LIMIT:
        current = current[-NOTES_LIMIT:].split("\n", 1)[-1]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(current, "utf-8")
    return {"ok": True, "saved": action, "entries": current.count("\n- ") + current.startswith("- ")}


async def execute_coding_tool(
    name: str,
    args: dict[str, Any],
    workspace: Any,
    patch_cb: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
) -> dict[str, Any]:
    """Execute one of the coding tools against workspace state or sandboxed compilers."""
    args = args if isinstance(args, dict) else {}
    state = getattr(workspace, "state", None) if workspace is not None else {}
    if not isinstance(state, dict):
        state = {}
    assets = state.get("assets") if isinstance(state.get("assets"), dict) else {}

    if name == "work_notes":
        return work_notes(str(getattr(workspace, "id", "") or state.get("id") or "code"), str(args.get("action") or "read"), str(args.get("text") or ""))

    if name == "list_asset_kit":
        cat = str(args.get("category") or "all").lower()
        docs = ASSET_KIT_DOCS if cat == "all" or cat not in ASSET_KIT_DOCS else {cat: ASSET_KIT_DOCS[cat]}
        return {"ok": True, "category": cat, "helpers": docs}

    if name == "inspect_project":
        main_code = str(state.get("code") or "")
        lang = str(state.get("language") or "html")
        sym_kind = "python" if lang == "python" else "rust" if lang == "rust" else "js"
        asset_summary = []
        for slug, meta in sorted(assets.items()):
            if not isinstance(meta, dict):
                continue
            acode = str(meta.get("code") or "")
            asset_summary.append({
                "slug": slug,
                "file": f"assets/{slug}.js",
                "kind": meta.get("kind") or "prop",
                "mode": meta.get("mode") or "3d",
                "status": meta.get("status") or "draft",
                "meshes": meta.get("meshes") or 0,
                "score": meta.get("score") or 0,
                "lines": acode.count("\n") + 1 if acode else 0,
            })
        warnings: list[str] = []
        if lang == "html" and main_code.strip():
            chk = await asyncio.to_thread(check_js_html, main_code, "html", "main", bool(assets))
            warnings.extend([e["message"] for e in chk["errors"]] + chk["warnings"])
        return {
            "ok": True,
            "active_file": str(state.get("active_file") or "main"),
            "main": {
                "file": "main.html" if lang == "html" else f"main.{lang}",
                "language": lang,
                "lines": main_code.count("\n") + 1 if main_code else 0,
                "bytes": len(main_code.encode("utf-8")),
                "symbols": _extract_symbols(main_code, sym_kind),
            },
            "assets": asset_summary,
            "warnings": warnings[:10],
        }

    if name == "read_code_lines":
        target, fname, src = _resolve_target(workspace, args.get("file"))
        if not src:
            return {"ok": False, "error": f"{fname} is empty or does not exist."}
        lines = src.split("\n")
        total = len(lines)
        start = max(1, min(total, int(args.get("start_line") or 1)))
        end = max(start, min(total, int(args.get("end_line") or (start + 99))))
        if end - start + 1 > 120:
            end = start + 119
        numbered = "\n".join(f"{i}| {lines[i - 1]}" for i in range(start, end + 1))
        return {"ok": True, "file": fname, "target": target, "start_line": start, "end_line": end, "total_lines": total, "content": numbered}

    if name == "search_code":
        pat = str(args.get("pattern") or "").strip()
        if not pat:
            return {"ok": False, "error": "Provide a non-empty search pattern."}
        try:
            rx = re.compile(pat, re.I)
        except re.error:
            rx = re.compile(re.escape(pat), re.I)
        scope = str(args.get("file") or "all").strip()
        buckets: list[tuple[str, str]] = []
        if scope in ("all", "main", "main.html"):
            buckets.append(("main.html", str(state.get("code") or "")))
        for slug, meta in sorted(assets.items()):
            fname = f"assets/{slug}.js"
            if scope in ("all", fname, f"asset:{slug}", slug) and isinstance(meta, dict):
                buckets.append((fname, str(meta.get("code") or "")))
        matches: list[dict[str, Any]] = []
        for fname, txt in buckets:
            for idx, ln in enumerate(txt.split("\n"), 1):
                if rx.search(ln):
                    matches.append({"file": fname, "line": idx, "text": ln[:220]})
                    if len(matches) >= 30:
                        return {"ok": True, "matches": matches, "truncated": True}
        return {"ok": True, "matches": matches, "truncated": False}

    if name == "run_python":
        code = str(args.get("code") or state.get("code") or "")
        return await asyncio.to_thread(run_python_code, code, str(args.get("tests") or ""), int(args.get("timeout") or 5))

    if name == "check_rust":
        code = str(args.get("code") or state.get("code") or "")
        return await asyncio.to_thread(check_rust_code, code, str(args.get("mode") or "check"), int(args.get("timeout") or 10))

    if name == "run_js_check":
        target, fname, src = _resolve_target(workspace, args.get("file"))
        if args.get("code") is not None:
            src = str(args.get("code") or "")
        if not src.strip():
            return {"ok": False, "error": f"{fname} has no code to check."}
        lang = "javascript" if target.startswith("asset:") or state.get("language") == "javascript" else "html"
        res = await asyncio.to_thread(check_js_html, src, lang, target, bool(assets))
        return {"file": fname, **res}

    if name == "patch_code":
        target, fname, src = _resolve_target(workspace, args.get("file"))
        if not src:
            return {"ok": False, "error": f"{fname} is empty or does not exist."}
        changes = args.get("changes")
        if not isinstance(changes, list) or not changes:
            return {"ok": False, "error": "Provide a non-empty changes list."}
        try:
            updated, locations = apply_repair(src, json.dumps({"changes": changes}))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        lang = "javascript" if target.startswith("asset:") else str(state.get("language") or "html")
        limit = MAX_ASSET_BYTES if target.startswith("asset:") else MAX_CODE_BYTES
        if len(updated.encode("utf-8")) > limit:
            return {"ok": False, "error": f"Patched {fname} exceeded the size limit ({limit} bytes); rolled back."}
        if lang == "python":
            try:
                compile(updated, fname, "exec", dont_inherit=True)
            except SyntaxError as exc:
                return {"ok": False, "rolled_back": True, "errors": [{"line": exc.lineno or 0, "message": exc.msg or "SyntaxError"}]}
        elif lang == "rust":
            chk = await asyncio.to_thread(check_rust_code, updated, "check", 10)
            if not chk["ok"]:
                return {"ok": False, "rolled_back": True, "errors": chk["errors"]}
        else:
            chk = await asyncio.to_thread(check_js_html, updated, lang, target, bool(assets))
            if not chk["ok"]:
                return {"ok": False, "rolled_back": True, "errors": chk["errors"]}

        if patch_cb is not None:
            if target.startswith("asset:"):
                slug = target[6:]
                new_assets = {k: (dict(v) if isinstance(v, dict) else v) for k, v in assets.items()}
                entry = dict(new_assets.get(slug) or {})
                entry["code"] = updated
                new_assets[slug] = entry
                await patch_cb({"assets": new_assets, "active_file": target})
            else:
                await patch_cb({"code": updated, "active_file": "main"})
        return {"ok": True, "file": fname, "edited_lines": locations, "lines": updated.count("\n") + 1}

    return {"ok": False, "error": f"Unknown coding tool: {name}"}
