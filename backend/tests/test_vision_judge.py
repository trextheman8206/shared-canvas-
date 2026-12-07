"""Tests for backend/app/vision_judge.py."""
from __future__ import annotations

from PIL import Image

from app.vision_judge import (
    VISION_JUDGE_SYSTEM,
    build_vision_judge_messages,
    build_vision_repair_user_content,
    encode_screenshot_data_url,
    is_character_or_anatomy_ask,
    merge_vision_verdict,
    parse_vision_verdict,
)


def test_parse_vision_verdict_clean_and_fenced():
    raw = """```json
    {"verdict": "PASS", "matches_prompt": true, "framing": 88, "placement": 90, "texturing": 82, "layout": 92, "critique": "Clean island and windmill visible."}
    ```"""
    v = parse_vision_verdict(raw, "threejs")
    assert v["ok"] is True
    assert v["verdict"] == "PASS"
    assert v["framing"] == 88
    assert v["placement"] == 90
    assert v["texturing"] == 82


def test_parse_vision_verdict_fails_on_low_framing_or_placement():
    raw = '{"verdict": "PASS", "matches_prompt": true, "framing": 25, "placement": 40, "texturing": 70, "layout": 80, "critique": "Camera is clipped into the green hillside; windmill missing."}'
    v = parse_vision_verdict(raw, "threejs")
    assert v["ok"] is False
    assert v["verdict"] == "FAIL"

    raw_bad_game = '{"verdict": "FAIL", "matches_prompt": false, "framing": 60, "placement": 70, "texturing": 70, "layout": 20, "critique": "Cards collapsed into a 1-column strip."}'
    v2 = parse_vision_verdict(raw_bad_game, "game")
    assert v2["ok"] is False
    assert v2["verdict"] == "FAIL"


def test_parse_vision_verdict_unparseable_skips_safely():
    v = parse_vision_verdict("I cannot evaluate this image right now.", "html")
    assert v["ok"] is True
    assert v["verdict"] == "SKIP"
    assert v["parse_error"] is True


def test_encode_screenshot_resizes_and_builds_multimodal_payloads(tmp_path):
    png = tmp_path / "shot.png"
    Image.new("RGB", (960, 640), (30, 80, 140)).save(png, format="PNG")
    url = encode_screenshot_data_url(png, max_width=512)
    assert url is not None
    assert url.startswith("data:image/jpeg;base64,")

    msgs = build_vision_judge_messages(
        "build a 3D windmill island",
        "threejs",
        url,
        {"ok": True, "reasons": [], "scores": {"placement": 100, "texturing": 35}},
    )
    assert len(msgs) == 2
    assert isinstance(msgs[1]["content"], list)
    assert msgs[1]["content"][1]["type"] == "image_url"

    repair_mm = build_vision_repair_user_content(
        "Fix the camera framing.",
        url,
        {"verdict": "FAIL", "critique": "Camera clipped into green slope."},
    )
    assert isinstance(repair_mm, list)
    assert repair_mm[0]["type"] == "image_url"
    assert "Camera clipped into green slope." in repair_mm[1]["text"]

    repair_txt = build_vision_repair_user_content(
        "Fix the syntax error.",
        None,
        {"verdict": "FAIL", "critique": "Missing board holes."},
    )
    assert isinstance(repair_txt, str)
    assert "Missing board holes." in repair_txt


def test_merge_vision_verdict_flips_ok_false():
    layer1 = {
        "ok": True,
        "reasons": [],
        "errors": [],
        "scores": {"placement": 100, "texturing": 35, "layout": 100, "playability": None, "overall": 78},
    }
    verdict = {
        "ok": False,
        "verdict": "FAIL",
        "matches_prompt": False,
        "framing": 20,
        "placement": 40,
        "texturing": 30,
        "layout": 70,
        "critique": "Camera only shows a green slope; windmill is offscreen.",
    }
    merged = merge_vision_verdict(layer1, verdict)
    assert merged["ok"] is False
    assert "vision_judge_failed" in merged["reasons"]
    assert any("green slope" in e for e in merged["errors"])
    assert merged["scores"]["vision_framing"] == 20


def test_parse_vision_verdict_enforces_diversity_and_material_logic():
    raw_mono = '{"verdict": "PASS", "matches_prompt": true, "framing": 85, "placement": 88, "texturing": 78, "texture_diversity": 35, "material_logic": 80, "layout": 80, "critique": "Wheels have exact same wood color as wagon bed."}'
    v1 = parse_vision_verdict(raw_mono, "threejs-asset")
    assert v1["ok"] is False
    assert v1["verdict"] == "FAIL"

    raw_wood_fire = '{"verdict": "PASS", "matches_prompt": true, "framing": 85, "placement": 88, "texturing": 78, "texture_diversity": 80, "material_logic": 25, "layout": 80, "critique": "Lit lantern housing is wood instead of metal."}'
    v2 = parse_vision_verdict(raw_wood_fire, "threejs-asset")
    assert v2["ok"] is False
    assert v2["verdict"] == "FAIL"


def test_stagnated_repair_prompt_warns_model(tmp_path):
    png = tmp_path / "s.png"
    Image.new("RGB", (200, 150), (20, 30, 40)).save(png, format="PNG")
    url = encode_screenshot_data_url(png)
    msgs = build_vision_judge_messages("wagon", "threejs-asset", url, {"ok": False}, prev_diff=0.25)
    assert "only 0.25" in msgs[1]["content"][0]["text"]
    rep = build_vision_repair_user_content("fix lantern", url, {"verdict": "FAIL", "critique": "still wood"}, stagnated=True)
    assert "visually identical" in rep[1]["text"]


def test_six_zone_anatomy_validation_and_surgical_repair(tmp_path):
    for zone in ("feet", "legs", "torso/stomach", "arms", "hands", "head/face"):
        assert zone in VISION_JUDGE_SYSTEM
    assert is_character_or_anatomy_ask("fix the knight feet", "threejs-asset") is True
    assert is_character_or_anatomy_ask("build a pomodoro timer", "html-app") is False

    png = tmp_path / "knight.png"
    Image.new("RGB", (200, 150), (30, 30, 40)).save(png, format="PNG")
    url = encode_screenshot_data_url(png)
    msgs = build_vision_judge_messages("3D soldier model", "threejs-asset", url, {"ok": True})
    assert "Anatomy check (6 zones)" in msgs[1]["content"][0]["text"]
    rep = build_vision_repair_user_content("fix knight boots", url, {"verdict": "FAIL", "critique": "feet detached"})
    assert "Surgical anatomy rule" in rep[1]["text"]
    assert "torso/stomach" in rep[1]["text"]


def test_fail_score_capping_and_polish_mode(tmp_path):
    raw_bad = '{"verdict": "FAIL", "matches_prompt": false, "framing": 100, "placement": 100, "texturing": 100, "layout": 100, "critique": "Sidebar stops halfway and gallery images are broken."}'
    v = parse_vision_verdict(raw_bad, "css-layout")
    assert v["ok"] is False
    assert v["verdict"] == "FAIL"
    assert v["layout"] <= 45 and v["framing"] <= 45

    merged = merge_vision_verdict({"ok": True, "reasons": [], "errors": [], "scores": {"overall": 100}}, v)
    assert merged["scores"]["overall"] <= 45

    png = tmp_path / "p.png"
    Image.new("RGB", (200, 150), (30, 30, 40)).save(png, format="PNG")
    url = encode_screenshot_data_url(png)
    pol = build_vision_repair_user_content("polish lighting", url, {"verdict": "FAIL", "critique": "flat lighting"}, polish_mode=True)
    assert "Polish Pass:" in pol[1]["text"]

