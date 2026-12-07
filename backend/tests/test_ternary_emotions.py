"""Tests for the 6-axis balanced-ternary affective state engine."""
from __future__ import annotations

import itertools

from app.code_workflow import build_asset_prompt, build_prompt
from app.ternary_emotions import (
    AXES,
    HUMAN_BY_VECTOR,
    HUMAN_EMOTIONS,
    TRITS,
    blend_emotions,
    emotion_by_name,
    format_affect_directive,
    normalize_vector,
    resolve_emotion,
    select_affect_for_task,
    step_state,
    synthesize_emotion,
)


def test_human_emotions_coverage_and_uniqueness():
    assert len(HUMAN_EMOTIONS) >= 60
    assert len(HUMAN_BY_VECTOR) == len(HUMAN_EMOTIONS)
    for key in ("joy", "grief", "wonder", "anger", "curiosity", "determination", "nostalgia", "equilibrium"):
        em = emotion_by_name(key)
        assert em is not None and not em.is_novel
        assert len(em.vector) == 6
        assert all(v in TRITS for v in em.vector)


def test_all_729_ternary_states_resolve_without_collision():
    all_vecs = list(itertools.product(TRITS, repeat=len(AXES)))
    assert len(all_vecs) == 729
    names = set()
    novel_names = set()
    for vec in all_vecs:
        em = resolve_emotion(vec)
        assert em.name.strip()
        assert em.felt_sense.strip()
        assert em.coding_style.strip()
        assert em.reasoning_focus.strip()
        assert em.name not in names
        names.add(em.name)

        syn = synthesize_emotion(vec)
        assert syn.is_novel is True
        assert syn.name not in novel_names
        novel_names.add(syn.name)
    assert len(names) == 729
    assert len(novel_names) == 729


def test_blend_step_and_prompt_integration():
    blended = blend_emotions("grief", "wonder")
    assert blended.vector == (0, -1, -1, 1, 0, 1)
    assert blended.is_novel is True
    assert blended.name != "grief" and blended.name != "wonder"

    # Clamping saturating balanced ternary sum
    pushed = normalize_vector((9, -4, 0, 1.2, -0.1, 2))
    assert pushed == (1, -1, 0, 1, 0, 1)

    after_err = step_state((1, 0, 1, 1, 0, -1), "syntax_error")
    assert after_err.vector[5] == 0  # tension rose from -1 -> 0
    assert after_err.vector[0] == 0  # valence cooled from +1 -> 0

    directive = format_affect_directive(blended)
    assert "synthesized" in directive and blended.name in directive
    p_html = build_prompt("html", "build a 3D island", affect=blended)
    p_asset = build_asset_prompt("soldier", kind="character", mode="3d", affect=blended)
    assert blended.name in p_html
    assert blended.name in p_asset
    # Default behavior unchanged when affect=None
    assert "Active ternary affect" not in build_prompt("html", "build a calculator")


def test_select_affect_for_task_and_craft_cues():
    em3d = select_affect_for_task("threejs", "solar system")
    em_game = select_affect_for_task("game", "bouncing cubes")
    em_pol = select_affect_for_task("threejs", "solar system", pass_idx=2, prev_reasons=["vision_judge_failed"])
    assert em3d.vector == blend_emotions("wonder", "reverence").vector
    assert em_game.vector == blend_emotions("playfulness", "determination").vector
    assert em_pol.vector != em3d.vector
    assert "rich palette/material contrast" in format_affect_directive(em3d)
