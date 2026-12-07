"""Tests for per-asset modular Code workflow and batch richness scoring."""
from __future__ import annotations

import asyncio
import json
import sys
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent import Agent, should_build_modular
from app.code_workflow import (
    asset_filename,
    asset_source_from_reply,
    build_asset_prompt,
    build_prompt,
    format_assets_context,
    slugify_asset,
)
from app.gateway.base import Completion
from app.gateway.context_usage import begin_context, finish_context
from app.improve import ImprovementLoop
from app.state import Workspace


GOOD_ASSET_JS = """window.ASSETS = window.ASSETS || {};
window.ASSETS["pine_tree"] = {
  meta: { name: "pine_tree", kind: "tree", mode: "3d" },
  create(THREE, opts = {}) {
    const g = new THREE.Group();
    const trunk = new THREE.Mesh(new THREE.CylinderGeometry(0.15, 0.25, 1.2, 8), new THREE.MeshStandardMaterial({ color: 0x6b4423 }));
    g.add(trunk);
    return g;
  },
  update(obj, dt, t) { obj.rotation.y = Math.sin(t) * 0.05; }
};"""

RICH_ASSET_JS = GOOD_ASSET_JS.replace(
    "    g.add(trunk);",
    "    const c1 = new THREE.Mesh(new THREE.ConeGeometry(0.9, 1.0, 8), new THREE.MeshStandardMaterial({ color: 0x1e6b3a }));\n"
    "    const c2 = c1.clone(); const c3 = c1.clone(); const c4 = c1.clone();\n"
    "    g.add(trunk, c1, c2, c3, c4);",
)


def _stub_agent(replies: list[Completion], canvas_side_effect):
    agent = Agent.__new__(Agent)
    agent.profile = {}
    agent._turn_context = ContextVar("modular_test", default={})
    agent._actor_context = ContextVar("modular_actor", default=None)
    agent._thinking_note = lambda _: ""
    agent._set_status = agent._telemetry = agent._note_thinking = agent._broadcast_chat = AsyncMock()
    agent.code_draft = AsyncMock()
    agent.hub = AsyncMock()
    agent.gateway = SimpleNamespace(selection={"kind": "model", "provider": "local"})
    it = iter(replies)

    async def model(_tier, messages, tools):
        ctx = await begin_context(messages, tools, "Test", 16384, False)
        await finish_context(ctx, 100, 20)
        return next(it)

    agent._model = model
    agent._canvas_action = AsyncMock(side_effect=canvas_side_effect)
    return agent


def test_asset_helpers_and_prompts():
    assert slugify_asset("My Hero-01!") == "my_hero_01"
    assert slugify_asset("2fast") == "a_2fast"
    assert asset_filename("Pine Tree") == "assets/pine_tree.js"

    prompt = build_asset_prompt("pine_tree", kind="tree", mode="3d")
    assert 'window.ASSETS["pine_tree"]' in prompt
    assert "window.ASSET_KIT" in prompt
    assert "gableRoof" in prompt and "lathePart" in prompt
    assert "10 to 20+ meshes" in prompt

    extracted = asset_source_from_reply(f"```javascript\n{GOOD_ASSET_JS}\n```", "pine_tree")
    assert 'window.ASSETS["pine_tree"]' in extracted

    with pytest.raises(ValueError, match="Plain JavaScript|not HTML"):
        asset_source_from_reply("<!doctype html><html></html>", "pine_tree")

    ctx = format_assets_context({"pine_tree": {"kind": "tree", "mode": "3d", "meshes": 12, "score": 92, "dims": {"h": 3.2}}})
    assert "assets/pine_tree.js" in ctx
    assert "meshes=12" in ctx
    assert "craft=92/100" in ctx
    full_prompt = build_prompt("html", "Make a forest game", assets={"pine_tree": {"kind": "tree", "mode": "3d", "meshes": 12}})
    assert "three.min.js" in full_prompt
    assert "ASSET_KIT" in full_prompt
    assert "assets/pine_tree.js" in full_prompt


def test_write_asset_runs_isolated_stage_heals_and_polishes():
    ws = Workspace()
    ws.load_tool({"id": "sample-code"})
    ws.adopt({}, {"code": "", "language": "html"})
    agent = _stub_agent(
        [
            Completion(content=GOOD_ASSET_JS),          # initial build -> craft 40 -> triggers pass 1
            Completion(content=RICH_ASSET_JS),          # pass 1 -> craft 64 -> triggers pass 2
            Completion(content=RICH_ASSET_JS + "\n// polished v2"),  # pass 2 -> craft 94 -> kept!
        ],
        [
            {"ok": True, "result": {"active_file": "asset:pine_tree"}},
            {"ok": True, "result": {"ran": True, "meshes": 2, "materials": 1, "textured": False, "animated": True, "score": 40, "dims": {"w": 1.0, "h": 1.2, "d": 1.0}}},
            {"ok": True, "result": {"active_file": "asset:pine_tree"}},
            {"ok": True, "result": {"ran": True, "meshes": 6, "materials": 2, "textured": True, "animated": True, "score": 64, "dims": {"w": 1.5, "h": 2.0, "d": 1.5}}},
            {"ok": True, "result": {"active_file": "asset:pine_tree"}},
            {"ok": True, "result": {"ran": True, "meshes": 12, "materials": 4, "textured": True, "animated": True, "score": 94, "dims": {"w": 1.8, "h": 2.4, "d": 1.8}}},
        ],
    )
    res = asyncio.run(agent._write_asset(ws, {"name": "pine_tree", "kind": "tree", "task": "Make a 3D pine tree"}, None))
    assert res["ok"] is True
    assert res["meshes"] == 12
    assert res["score"] == 94
    assert ws.state["active_file"] == "asset:pine_tree"
    assert ws.state["assets"]["pine_tree"]["status"] == "ok"
    assert ws.state["assets"]["pine_tree"]["score"] == 94


def test_write_asset_polish_rolls_back_on_regression():
    ws = Workspace()
    ws.load_tool({"id": "sample-code"})
    ws.adopt({}, {"code": "", "language": "html"})
    agent = _stub_agent(
        [
            Completion(content=GOOD_ASSET_JS),
            Completion(content=RICH_ASSET_JS),  # regresses in craft score
        ],
        [
            {"ok": True, "result": {"active_file": "asset:pine_tree"}},
            {"ok": True, "result": {"ran": True, "meshes": 4, "materials": 3, "textured": True, "animated": True, "score": 68, "dims": {"w": 1.0, "h": 1.2, "d": 1.0}}},
            {"ok": True, "result": {"active_file": "asset:pine_tree"}},
            {"ok": True, "result": {"ran": True, "meshes": 2, "materials": 1, "textured": False, "animated": False, "score": 25, "dims": {"w": 1.0, "h": 1.0, "d": 1.0}}},
            {"ok": True, "result": {"ran": True, "meshes": 4, "score": 68}},
        ],
    )
    res = asyncio.run(agent._write_asset(ws, {"name": "pine_tree", "kind": "tree", "task": "Make a 3D pine tree"}, None))
    assert res["ok"] is True
    assert ws.state["assets"]["pine_tree"]["score"] == 68
    assert ws.state["assets"]["pine_tree"]["code"].strip() == GOOD_ASSET_JS.strip()


def test_maybe_write_code_routes_asset_and_build_scene():
    ws = Workspace()
    ws.load_tool({"id": "sample-code"})
    ws.adopt({}, {"code": "", "language": "html"})
    agent = _stub_agent(
        [
            Completion(content=RICH_ASSET_JS),
            Completion(content='<!doctype html><html><script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script><script>window.ASSETS.pine_tree.create(THREE);</script></html>'),
        ],
        [
            {"ok": True, "result": {"active_file": "asset:pine_tree"}},
            {"ok": True, "result": {"ran": True, "meshes": 6, "dims": {"w": 1.8, "h": 2.4, "d": 1.8}}},
            {"ok": True, "result": {"active_file": "main"}},
            {"ok": True, "result": {"ran": True}},
            {"ok": True, "result": {"message": "Found body"}},
            {"ok": False, "result": {}},  # _play_checks empty fallback shouldn't fail, wait _play_checks uses _model
        ],
    )
    # Provide clean 3rd completion for _play_checks inside _write_code
    replies = iter([
        Completion(content=RICH_ASSET_JS),
        Completion(content='<!doctype html><html><script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script><body><script>window.ASSETS.pine_tree.create(THREE);</script></body></html>'),
        Completion(content='{"checks": []}'),
    ])

    async def model(_tier, messages, tools):
        return next(replies)

    agent._model = model
    agent._canvas_action = AsyncMock(side_effect=[
        {"ok": True, "result": {"active_file": "asset:pine_tree"}},
        {"ok": True, "result": {"ran": True, "meshes": 12, "materials": 4, "textured": True, "animated": True, "score": 92, "dims": {"w": 1.8, "h": 2.4, "d": 1.8}}},
        {"ok": True, "result": {"active_file": "main"}},
        {"ok": True, "result": {"ran": True}},
        {"ok": True, "result": {"message": "Found body"}},
    ])

    history = []
    turn = {"canvas_target": {"id": "sample-code"}}
    assert asyncio.run(agent._maybe_write_code("Make a 3D pine_tree asset", history, turn, ws, None)) is True
    assert "pine_tree" in ws.state["assets"]
    assert "assets/pine_tree.js" in history[-1]["content"]

    assert asyncio.run(agent._maybe_write_code("Build scene using my assets", history, turn, ws, None)) is True
    assert ws.state["active_file"] == "main"
    assert "window.ASSETS.pine_tree.create(THREE)" in ws.state["code"]


def test_richness_score_and_batch_priority(tmp_path: Path):
    train_root = tmp_path / "training"
    (train_root / "datasets").mkdir(parents=True, exist_ok=True)
    trainer = SimpleNamespace(root=train_root, models_dir=tmp_path / "models", task=None, python="x", runtime_dir=lambda: None)
    loop = ImprovementLoop(
        trainer, SimpleNamespace(selection={}), SimpleNamespace(messages=[]),
        AsyncMock(), AsyncMock(), SimpleNamespace(agents=[{"id": "a", "models": {}}], active={"id": "a", "models": {}}),
        SimpleNamespace(busy=False), tmp_path / "improve", Path(sys.executable),
    )

    bare = "<!doctype html><html><script>new THREE.BoxGeometry();</script></html>"
    rich_game = ("<!doctype html><html><script>" + "DirectionalLight HemisphereLight Shadow Fog Group MeshStandardMaterial ConeGeometry "
                 "score game over wasd addEventListener " + ("x" * 3800) + "</script></html>")
    assert loop.code_richness_score("threejs", "3D forest runner game", rich_game) > loop.code_richness_score("threejs", "cube", bare)

    rows = [
        {"messages": [{"role": "user", "content": "simple cube 1"}, {"role": "assistant", "content": bare + "//1"}], "category": "threejs"},
        {"messages": [{"role": "user", "content": "simple cube 2"}, {"role": "assistant", "content": bare + "//2"}], "category": "threejs"},
        {"messages": [{"role": "user", "content": "3D forest coin collector game"}, {"role": "assistant", "content": rich_game}], "category": "threejs"},
        *[{"messages": [{"role": "user", "content": f"2d game {i}"}, {"role": "assistant", "content": f"<!doctype html><html><script>requestAnimationFrame score lives {'y'*3200}//{i}</script></html>"}], "category": "game"} for i in range(4)],
        *[{"messages": [{"role": "user", "content": f"app {i}"}, {"role": "assistant", "content": f"<!doctype html><html><body>app {i}</body></html>"}], "category": "html-app"} for i in range(4)],
    ]
    (loop.dir / "verified" / "pool.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    out = loop.dir / "batches" / "rich.jsonl"
    loop.build_batch(out, max_rows=5, replay=0.0, seed=1)
    selected = [json.loads(ln) for ln in out.read_text("utf-8").splitlines()]
    three_asks = [r["messages"][0]["content"] for r in selected if r["category"] == "threejs"]
    assert three_asks and "3D forest coin collector game" in three_asks


def test_broad_game_modular_breakdown_and_character_anatomy():
    assert should_build_modular("build a 3D war game with player, guns, trees, and rocks") is True
    assert should_build_modular("create an open world rpg game with a hero, weapons, trees, boulders, and huts in the forest") is True
    assert should_build_modular("make a snake game") is False
    assert should_build_modular("build a calculator") is False
    assert should_build_modular("build a 3D war game", has_assets=True) is False

    char_prompt = build_asset_prompt("soldier", kind="character", mode="3d")
    for zone in ("feet", "legs", "torso & stomach", "arms", "hands", "head/face"):
        assert zone in char_prompt
