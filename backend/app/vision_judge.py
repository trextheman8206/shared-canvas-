"""Layer 2 multimodal Vision Judge and vision-guided repair helpers for local Qwen3.5 GGUFs."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import subprocess
from pathlib import Path

import httpx
from PIL import Image

from . import localai

NO_WINDOW = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

VISION_JUDGE_SYSTEM = """You are a harsh visual QA judge for rendered web apps, games, and 3D scenes.
Inspect the attached screenshot alongside the user's request and Layer 1 metrics.
Reply with ONLY one valid JSON object using this exact schema:
{"verdict":"PASS"|"FAIL","matches_prompt":true|false,"framing":0-100,"placement":0-100,"texturing":0-100,"texture_diversity":0-100,"material_logic":0-100,"layout":0-100,"critique":"concrete 1-2 sentence visual diagnosis"}

Fail harshly when ANY of these hold:
- The requested subject or follow-up addition is missing, hidden, tiny, or blocked (e.g., camera clipped into a hillside, missing requested spaceship in space, unchanged broken render).
- For any character, knight, soldier, player, or humanoid figure, inspect all 6 anatomical zones systematically: (1) feet grounded at y=0, (2) legs joined solidly to feet and hips with zero gap, (3) torso/stomach bridged cleanly between hips and shoulders, (4) arms attached at shoulders, (5) hands visible at wrist ends, and (6) head/face seated on a neck with readable eyes, visor, or facial features. In `critique`, name ONLY the specific broken zone(s) for surgical repair.
- Distinct parts reuse the same monotone texture or color (e.g., wagon wheels identical wood color to cart bed, flat single-shade blocks).
- Real-world material logic is violated (e.g., a lit lantern/torch/forge/thruster made of flammable wood instead of heat-proof metal + glowing glass; floating boots/feet; flat plastic shapes).
- A game board, holes, cards, or paddle are missing, cropped offscreen, collapsed into a 1-column vertical strip, or all matching cards repeat the exact same SVG graphic.
- UI elements overlap illegibly, stay mostly blank, render half-height sidebars, show unseeded empty trackers ($0.00 with zero entries), NaN/${...} bugs, or broken image icons.
- 3D objects clip inside each other (e.g., bouncing cubes stuck inside one another) or shaded meshes appear pitch-black from missing lights."""


_ANATOMY_ASK_RE = re.compile(
    r"\b(?:knight|soldier|player|character|hero|warrior|avatar|humanoid|person|feet|foot|boots|legs|stomach|torso|waist|arms|hands|head|face)\b",
    re.I,
)


def is_character_or_anatomy_ask(ask: str, category: str = "") -> bool:
    """Return True when the prompt or category involves a humanoid/character or body-part edit."""
    return bool(_ANATOMY_ASK_RE.search(f"{ask or ''} {category or ''}"))


def find_mmproj(gguf_path: Path) -> Path | None:
    """Return the matching mmproj projector beside a GGUF, if present."""
    return localai.projector_for(Path(gguf_path))


def find_judge_gguf(models_dir: Path, fallback_gguf: Path) -> Path:
    """Prefer a dedicated SC-Judge GGUF, then frozen reference SC-Coder-v013 / v000, else fallback_gguf."""
    mdir = Path(models_dir)
    if mdir.is_dir():
        judges = sorted(p for p in mdir.glob("SC-Judge*.gguf") if not localai.is_projector(p.name))
        if judges:
            return judges[-1]
        for ref_name in ("SC-Coder-v013-Q6_K.gguf", "SC-Coder-v000-Q6_K.gguf"):
            ref = mdir / ref_name
            if ref.is_file():
                return ref
        v000_any = sorted(p for p in mdir.glob("SC-Coder-v000-*.gguf") if not localai.is_projector(p.name))
        if v000_any:
            return v000_any[0]
    return Path(fallback_gguf)


def encode_screenshot_data_url(png_path: Path, max_width: int = 512) -> str | None:
    """Resize a screenshot PNG proportionally to <= max_width and return a base64 JPEG data URL."""
    path = Path(png_path)
    if not path.is_file():
        return None
    try:
        with Image.open(path) as img:
            rgb = img.convert("RGB")
            if max_width > 0 and rgb.width > max_width:
                new_h = max(1, round(rgb.height * (max_width / rgb.width)))
                rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=85)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return None


def _clamp_score(val: object, default: int = 0) -> int:
    try:
        return max(0, min(100, int(round(float(val)))))
    except (TypeError, ValueError):
        return default


def build_vision_judge_messages(
    ask: str,
    category: str,
    shot_data_url: str,
    layer1: dict,
    *,
    prev_diff: float | None = None,
) -> list[dict]:
    """Build OpenAI multimodal messages for Layer 2 visual grading of a screenshot."""
    reasons = layer1.get("reasons") or []
    scores = layer1.get("scores") or {}
    score_bits = ", ".join(f"{k}={v}" for k, v in scores.items() if v is not None) or "none"
    reason_text = ", ".join(str(r) for r in reasons[:6]) or "none"
    diff_note = ""
    if prev_diff is not None and 0.0 <= prev_diff < 1.2:
        diff_note = f"\nWARNING: Pixel diff vs previous pass is only {prev_diff:.2f} (nearly identical to the broken render)."
    anatomy_note = ""
    if is_character_or_anatomy_ask(ask, category):
        anatomy_note = (
            "\nAnatomy check (6 zones): verify feet grounded at y=0, legs joined to hips, torso/stomach connected, "
            "arms attached at shoulders, hands at wrist ends, and head/face with clear features; name only the defective zone(s)."
        )
    text = (
        f"Category: {category or 'html'}\n"
        f"User prompt: {ask}\n"
        f"Layer 1 checks: ok={bool(layer1.get('ok'))}, reasons=[{reason_text}], scores=[{score_bits}]{diff_note}{anatomy_note}\n"
        "Inspect the screenshot carefully and return ONLY the JSON verdict object."
    )
    return [
        {"role": "system", "content": VISION_JUDGE_SYSTEM},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": shot_data_url}},
            ],
        },
    ]


def parse_vision_verdict(reply: str, category: str = "") -> dict:
    """Extract and validate a structured Vision Judge verdict from model output."""
    raw = str(reply or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I | re.S).strip()
    data: dict | None = None
    for candidate in (cleaned,):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                data = obj
                break
        except ValueError:
            pass
    if data is None:
        m = re.search(r"\{[\s\S]*\}", cleaned)
        if m:
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict):
                    data = obj
            except ValueError:
                data = None
    if data is None:
        return {
            "ok": True,
            "verdict": "SKIP",
            "critique": "unparseable vision output",
            "parse_error": True,
            "raw": raw[:400],
        }

    verdict_str = str(data.get("verdict") or "").strip().upper()
    if verdict_str not in ("PASS", "FAIL"):
        verdict_str = "FAIL" if data.get("matches_prompt") is False else "PASS"
    matches_prompt = bool(data.get("matches_prompt", verdict_str == "PASS"))
    framing = _clamp_score(data.get("framing"), 0 if verdict_str == "FAIL" else 75)
    placement = _clamp_score(data.get("placement"), 0 if verdict_str == "FAIL" else 75)
    texturing = _clamp_score(data.get("texturing"), 0 if verdict_str == "FAIL" else 75)
    texture_diversity = _clamp_score(data.get("texture_diversity"), texturing)
    material_logic = _clamp_score(data.get("material_logic"), texturing)
    layout = _clamp_score(data.get("layout"), 0 if verdict_str == "FAIL" else 75)
    critique = str(data.get("critique") or "").strip() or (
        "Visual issue detected in screenshot." if verdict_str == "FAIL" else "Screenshot matches the prompt."
    )

    cat_l = str(category or "").lower()
    ok = verdict_str == "PASS" and matches_prompt and framing >= 55
    if cat_l in ("threejs", "threejs-asset"):
        ok = ok and placement >= 55 and texturing >= 45 and texture_diversity >= 60 and material_logic >= 60
    elif cat_l:
        ok = ok and layout >= 55

    final_verdict = "PASS" if ok else "FAIL"
    if not ok:
        if cat_l in ("threejs", "threejs-asset"):
            if framing > 45 and placement > 45 and texturing > 45 and texture_diversity > 45 and material_logic > 45:
                placement = min(placement, 45)
                texturing = min(texturing, 45)
        else:
            layout = min(layout, 45)
            framing = min(framing, 45)
    return {
        "ok": ok,
        "verdict": final_verdict,
        "matches_prompt": matches_prompt,
        "framing": framing,
        "placement": placement,
        "texturing": texturing,
        "texture_diversity": texture_diversity,
        "material_logic": material_logic,
        "layout": layout,
        "critique": critique,
        "raw": raw[:400],
    }


def build_vision_repair_user_content(
    user_text: str,
    shot_data_url: str | None,
    vision_feedback: dict | None = None,
    *,
    stagnated: bool = False,
    surgical_anatomy: bool | None = None,
    polish_mode: bool = False,
) -> str | list[dict]:
    """Attach the Pass 1 screenshot and Vision Judge critique to the repair or polish user message."""
    critique = str((vision_feedback or {}).get("critique") or "").strip()
    has_critique = bool(critique and not (vision_feedback or {}).get("parse_error") and critique not in user_text)
    anatomy_mode = is_character_or_anatomy_ask(f"{user_text} {critique}") if surgical_anatomy is None else bool(surgical_anatomy)
    if not shot_data_url:
        if has_critique:
            return f"Vision Judge critique: {critique}\n\n{user_text}"
        return user_text

    if polish_mode:
        lines = ["Polish Pass: Look carefully at the attached screenshot of your working Pass 1 render and elevate its visual/structural craft."]
    else:
        lines = ["Look carefully at the attached screenshot of what your code just rendered."]
    if stagnated:
        lines.append(
            "CRITICAL: Your previous attempt looked visually identical to the broken render. Make substantial, visible geometry, camera, material, or layout changes — do NOT repeat subtle tweaks."
        )
    if has_critique:
        lines.append(f"Vision Judge critique: {critique}")
    if anatomy_mode:
        lines.append(
            "Surgical anatomy rule: fix ONLY the broken zone(s) among feet (grounded at y=0), legs, torso/stomach, arms, hands, and head/face while keeping all working parts intact."
        )
    if polish_mode:
        lines.append(
            "Keep working logic/tests intact while elevating weak textures, flat lighting, mesh collisions, proportions, empty trackers, or duplicate SVGs via targeted line edits."
        )
    else:
        lines.append(
            "Fix every visual, camera/framing, 3D placement, material logic, texture diversity, 2D grid/layout, and runtime issue you see using surgical line edits."
        )
    visual_header = "\n".join(lines)
    return [
        {"type": "image_url", "image_url": {"url": shot_data_url}},
        {"type": "text", "text": f"{visual_header}\n\n{user_text}"},
    ]


def merge_vision_verdict(layer1: dict, verdict: dict) -> dict:
    """Merge a Layer 2 Vision Judge verdict into a Layer 1 verification result."""
    out = dict(layer1)
    out["reasons"] = list(layer1.get("reasons") or [])
    out["errors"] = list(layer1.get("errors") or [])
    scores = dict(layer1.get("scores") or {})
    out["vision"] = dict(verdict)
    if verdict.get("parse_error"):
        out["scores"] = scores
        return out

    scores["vision_framing"] = verdict.get("framing")
    scores["vision_placement"] = verdict.get("placement")
    scores["vision_texturing"] = verdict.get("texturing")
    scores["vision_texture_diversity"] = verdict.get("texture_diversity")
    scores["vision_material_logic"] = verdict.get("material_logic")
    scores["vision_layout"] = verdict.get("layout")
    out["scores"] = scores

    if verdict.get("verdict") == "FAIL" and not verdict.get("ok"):
        out["ok"] = False
        if "vision_judge_failed" not in out["reasons"]:
            out["reasons"].append("vision_judge_failed")
        if scores.get("overall") is not None:
            scores["overall"] = min(int(scores["overall"]), 45)
        critique = str(verdict.get("critique") or "").strip()
        if critique:
            msg = f"Vision Judge saw in screenshot: {critique}"
            if msg not in out["errors"]:
                out["errors"].append(msg)
    return out


async def stop_llama_server(proc: subprocess.Popen | None) -> None:
    """Terminate a managed llama-server process cleanly."""
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            await asyncio.to_thread(proc.wait, 10)
        except Exception:
            proc.kill()


async def _spawn_and_wait(cmd: list[str], port: int) -> subprocess.Popen:
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
    )
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            for _ in range(180):
                if proc.poll() is not None:
                    raise RuntimeError(f"llama-server exited early with code {proc.returncode}")
                try:
                    r = await client.get(f"http://127.0.0.1:{port}/health")
                    if r.status_code == 200:
                        return proc
                except Exception:
                    pass
                await asyncio.sleep(0.5)
        raise RuntimeError("llama-server failed health check within 90s")
    except Exception:
        await stop_llama_server(proc)
        raise


async def start_llama_server(
    exe: Path,
    gguf_path: Path,
    port: int,
    *,
    context: int = 32768,
    mmproj: Path | None = None,
    image_max_tokens: int = 512,
    no_mmproj_offload: bool = False,
    gpu_layers: int | None = 99,
    kv_cache: str | None = "q8",
) -> subprocess.Popen:
    """Start llama-server with flash-attn + q8_0 KV cache (text loads lock --fit off -ngl 99; vision loads use --fit on + mmproj fallback)."""
    opts = {}
    if mmproj is None:
        if gpu_layers is not None:
            opts["gpu_layers"] = gpu_layers
        if kv_cache:
            opts["kv_cache"] = kv_cache
    elif kv_cache and exe.parent.name == "cuda":
        opts["kv_cache"] = kv_cache
    base_cmd = [
        str(exe),
        "--host", "127.0.0.1",
        "--port", str(port),
        "-m", str(gguf_path),
        "--no-webui",
        *localai.load_flags(opts, context),
    ]
    if mmproj is None:
        try:
            return await _spawn_and_wait(base_cmd, port)
        except RuntimeError:
            if opts.get("kv_cache"):
                fallback_cmd = [
                    str(exe), "--host", "127.0.0.1", "--port", str(port),
                    "-m", str(gguf_path), "--no-webui",
                    *localai.load_flags({k: v for k, v in opts.items() if k != "kv_cache"}, context),
                ]
                return await _spawn_and_wait(fallback_cmd, port)
            raise

    vision_flags = ["--mmproj", str(mmproj), "--image-max-tokens", str(image_max_tokens)]
    if no_mmproj_offload:
        return await _spawn_and_wait([*base_cmd, *vision_flags, "--no-mmproj-offload"], port)

    try:
        return await _spawn_and_wait([*base_cmd, *vision_flags], port)
    except RuntimeError:
        return await _spawn_and_wait([*base_cmd, *vision_flags, "--no-mmproj-offload"], port)


async def judge_screenshots_with_server(
    exe: Path,
    judge_gguf: Path,
    mmproj: Path,
    port: int,
    entries: list[dict],
) -> dict[str, dict]:
    """Run Layer 2 Vision Judge sequentially over rendered PNGs on a temporary llama-server."""
    if not entries:
        return {}
    proc = await start_llama_server(
        exe, judge_gguf, port, context=4096, mmproj=mmproj, image_max_tokens=512,
    )
    verdicts: dict[str, dict] = {}
    try:
        async with httpx.AsyncClient(timeout=180) as client:
            for item in entries:
                pid = str(item["id"])
                shot_url = encode_screenshot_data_url(Path(item["png_path"]), max_width=512)
                if not shot_url:
                    continue
                messages = build_vision_judge_messages(
                    str(item.get("ask") or ""),
                    str(item.get("category") or ""),
                    shot_url,
                    item.get("layer1") or {},
                    prev_diff=item.get("prev_diff"),
                )
                payload = {
                    "model": "shared-canvas",
                    "messages": messages,
                    "temperature": 0.1,
                    "top_p": 0.9,
                    "seed": 42,
                    "max_tokens": 260,
                    "chat_template_kwargs": {"enable_thinking": False},
                }
                try:
                    resp = await client.post(f"http://127.0.0.1:{port}/v1/chat/completions", json=payload)
                    resp.raise_for_status()
                    choice = (resp.json().get("choices") or [{}])[0]
                    reply = str((choice.get("message") or {}).get("content") or "")
                    verdicts[pid] = parse_vision_verdict(reply, str(item.get("category") or ""))
                except Exception as exc:
                    verdicts[pid] = {
                        "ok": True,
                        "verdict": "SKIP",
                        "critique": f"vision judge request failed: {str(exc)[:120]}",
                        "parse_error": True,
                    }
    finally:
        await stop_llama_server(proc)
    return verdicts
