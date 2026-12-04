"""Tests for backend/app/improve.py."""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import improve
from app.improve import ImprovementLoop, decide, in_window, row_hash


class _FakeVerifier:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def verify_html(self, html: str, kind: str = "html", save_to=None):
        ok = "BROKEN" not in html
        return {"ok": ok, "reasons": [] if ok else ["runtime_errors"], "errors": [], "blank": not ok, "animated": True}


class _StubProfiles:
    def __init__(self):
        self.agents = [{"id": "nova", "name": "Nova", "models": {}}]
        self.active = self.agents[0]

    def get(self, agent_id: str):
        return next((a for a in self.agents if a["id"] == agent_id), None)

    def upsert(self, data: dict):
        for i, a in enumerate(self.agents):
            if a["id"] == data.get("id"):
                self.agents[i] = data
                return data
        self.agents.append(data)
        return data


class _StubHub:
    def __init__(self):
        self.messages = []

    async def broadcast(self, msg: dict):
        self.messages.append(msg)


def _make_loop(tmp_path: Path, *, now=None, idle=lambda: 9999.0, busy=False, task=None):
    train_root = tmp_path / "training"
    (train_root / "datasets").mkdir(parents=True, exist_ok=True)
    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    trainer = SimpleNamespace(root=train_root, models_dir=models_dir, task=task, python="x", runtime_dir=lambda: None)
    gateway = SimpleNamespace(selection={})
    hub = _StubHub()
    profiles = _StubProfiles()
    agent = SimpleNamespace(busy=busy)

    async def noop(*args, **kwargs):
        return []

    return ImprovementLoop(
        trainer, gateway, hub, noop, noop, profiles, agent,
        tmp_path / "improve", Path(sys.executable),
        accounts_path=tmp_path / "ai_accounts.json",
        now_fn=now or (lambda: datetime(2026, 11, 29, 2, 30)),
        idle_fn=idle,
    )


def test_decide_table():
    base = {"eval_losses": {"html": 1.0, "css": 1.0}, "bench_pass": 10, "bench_by_cat": {"html-app": 2, "game": 2}}

    # Loss regression > 3% rejects
    ok, _ = decide({"eval_losses": {"html": 1.04, "css": 0.9}, "bench_pass": 12, "bench_by_cat": {"html-app": 3, "game": 2}}, base)
    assert ok is False

    # Bench regression rejects
    ok, _ = decide({"eval_losses": {"html": 0.9, "css": 0.9}, "bench_pass": 9, "bench_by_cat": {"html-app": 2, "game": 2}}, base)
    assert ok is False

    # Category drop > 1 rejects
    ok, _ = decide({"eval_losses": {"html": 0.9, "css": 0.9}, "bench_pass": 12, "bench_by_cat": {"html-app": 0, "game": 4}}, base)
    assert ok is False

    # Loss improved >= 0.5% accepts
    ok, _ = decide({"eval_losses": {"html": 0.99, "css": 0.99}, "bench_pass": 10, "bench_by_cat": {"html-app": 2, "game": 2}}, base)
    assert ok is True

    # Bench improved accepts even if loss flat
    ok, _ = decide({"eval_losses": {"html": 1.0, "css": 1.0}, "bench_pass": 11, "bench_by_cat": {"html-app": 2, "game": 2}}, base)
    assert ok is True

    # Flat metrics reject
    ok, _ = decide({"eval_losses": {"html": 1.0, "css": 1.0}, "bench_pass": 10, "bench_by_cat": {"html-app": 2, "game": 2}}, base)
    assert ok is False


def test_window_and_can_run_cycle(tmp_path):
    assert in_window(datetime(2026, 11, 29, 2, 0), [1, 7]) is True
    assert in_window(datetime(2026, 11, 29, 10, 0), [1, 7]) is False
    assert in_window(datetime(2026, 11, 29, 23, 0), [22, 5]) is True

    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 11, 29, 12, 0))
    assert loop.can_run_cycle() == (False, "outside nightly window")

    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 11, 29, 2, 0), idle=lambda: 60.0)
    assert loop.can_run_cycle() == (False, "user active")

    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 11, 29, 2, 0), busy=True)
    assert loop.can_run_cycle() == (False, "agent busy")

    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 11, 29, 2, 0), task=SimpleNamespace(done=lambda: False))
    assert loop.can_run_cycle() == (False, "trainer busy")

    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 11, 29, 2, 0))
    loop._save_json("versions.json", {"v000": {"version": "v000"}})
    assert loop.can_run_cycle() == (False, "too few new verified rows")


def test_build_batch_balance_replay_and_exclusions(tmp_path):
    loop = _make_loop(tmp_path)
    eval_row = {"messages": [{"role": "user", "content": "e"}, {"role": "assistant", "content": "<!doctype html><html>eval</html>"}], "category": "html-app"}
    (loop.dir / "eval" / "html-app.jsonl").write_text(json.dumps(eval_row) + "\n", encoding="utf-8")

    trained_rows = [
        {"messages": [{"role": "user", "content": f"t{i}"}, {"role": "assistant", "content": f"<!doctype html><html>t{i}</html>"}], "category": "game"}
        for i in range(4)
    ]
    untrained_rows = [
        {"messages": [{"role": "user", "content": f"h{i}"}, {"role": "assistant", "content": f"<!doctype html><html>h{i}</html>"}], "category": "html-app"}
        for i in range(4)
    ] + [
        {"messages": [{"role": "user", "content": f"c{i}"}, {"role": "assistant", "content": f"<!doctype html><html>c{i}</html>"}], "category": "css-layout"}
        for i in range(4)
    ]
    all_v = [eval_row, *trained_rows, *untrained_rows]
    (loop.dir / "verified" / "v.jsonl").write_text("\n".join(json.dumps(r) for r in all_v) + "\n", encoding="utf-8")
    loop._append_hashes("trained_hashes.txt", [row_hash(r) for r in trained_rows])

    batch_out = loop.dir / "batches" / "b.jsonl"
    info = loop.build_batch(batch_out, max_rows=4, replay=0.5, seed=1)
    assert info["untrained"] == 4
    assert info["replay"] == 2
    assert info["total"] == 6

    written = [json.loads(ln) for ln in batch_out.read_text("utf-8").splitlines()]
    written_hashes = {row_hash(r) for r in written}
    assert row_hash(eval_row) not in written_hashes
    cats = [r["category"] for r in written if row_hash(r) not in {row_hash(x) for x in trained_rows}]
    assert cats.count("html-app") == 2 and cats.count("css-layout") == 2


def test_seed_split_and_rejects(tmp_path, monkeypatch):
    monkeypatch.setattr(improve, "Verifier", _FakeVerifier)
    loop = _make_loop(tmp_path)
    ds = loop.trainer.root / "datasets" / "code-html.jsonl"
    rows = []
    for i in range(52):
        body = "<!doctype html><html>BROKEN</html>" if i == 1 else f"<!doctype html><html><body>app {i}</body></html>"
        rows.append({"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": f"ask {i}\n\nCurrent source:\n"}, {"role": "assistant", "content": body}]})
    ds.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    res = loop._seed_sync(limit=0)
    assert res["passed"] == 51
    assert res["rejected"] == 1
    assert res["eval"] == 2  # idx 0 and idx 50
    assert (loop.dir / "eval" / "html-app.jsonl").exists()
    assert (loop.dir / "rejects" / "seed-code-html.jsonl").exists()


@pytest.mark.asyncio
async def test_youtube_approve_to_used(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path)
    (tmp_path / "ai_accounts.json").write_text(json.dumps({"accounts": [{"id": "c1", "brand": "claude"}]}), encoding="utf-8")
    loop.settings["claude_account"] = "c1"
    loop._save_json("youtube.json", [{"url": "https://youtu.be/x", "title": "T", "category": "threejs", "topics": ["cubes"], "status": "pending"}])
    loop.review_youtube(0, True)
    assert loop._load_json("youtube.json", [])[0]["status"] == "approved"

    class _FakeProc:
        pid = 1234
        def poll(self):
            return 0
        def wait(self):
            return 0

    monkeypatch.setattr(improve.subprocess, "Popen", lambda *a, **kw: _FakeProc())
    res = await loop.run_synthetic(want_override=6)
    assert res["kind"] == "threejs"
    assert loop._load_json("youtube.json", [])[0]["status"] == "used"


def test_retention_keeps_active_previous_v000(tmp_path):
    loop = _make_loop(tmp_path)
    for v in ("v000", "v001", "v002", "v003"):
        (loop.trainer.models_dir / f"SC-Coder-{v}-Q6_K.gguf").write_text("gguf", encoding="utf-8")
        (loop.dir / "adapters" / v).mkdir(parents=True, exist_ok=True)
    versions = {v: {"gguf": f"SC-Coder-{v}-Q6_K.gguf"} for v in ("v000", "v001", "v002", "v003")}
    loop._enforce_retention(versions, {"version": "v003", "previous": "v002"})

    for keep in ("v000", "v002", "v003"):
        assert (loop.trainer.models_dir / f"SC-Coder-{keep}-Q6_K.gguf").exists()
        assert (loop.dir / "adapters" / keep).exists()
    assert not (loop.trainer.models_dir / "SC-Coder-v001-Q6_K.gguf").exists()
    assert not (loop.dir / "adapters" / "v001").exists()


@pytest.mark.asyncio
async def test_tick_does_not_starve_cycle_when_claude_disabled(tmp_path, monkeypatch):
    import asyncio
    import time

    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 12, 1, 2, 0))
    loop.state["seeded"] = True
    loop.state["last_discovery"] = time.time()
    loop.settings["claude_account"] = "disabled"
    loop.settings["daily_synthetic"] = 0
    monkeypatch.setattr(improve.shutil, "disk_usage", lambda _: SimpleNamespace(total=200 * 1024**3, used=100 * 1024**3, free=100 * 1024**3))

    called = {"cycle": 0, "youtube": 0}

    async def spy_cycle(*args, **kwargs):
        called["cycle"] += 1
        return {"ok": True}

    async def spy_youtube(*args, **kwargs):
        called["youtube"] += 1
        return {"added": 0}

    monkeypatch.setattr(loop, "cycle", spy_cycle)
    monkeypatch.setattr(loop, "run_youtube", spy_youtube)

    await loop.tick()
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert called["youtube"] == 0
    assert called["cycle"] == 1


@pytest.mark.asyncio
async def test_rejected_cycle_preserves_trained_hashes_and_sets_date(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 12, 1, 2, 0))
    updated = loop.update_settings({"rate": 5e-5})
    assert updated["rate"] == 5e-5
    assert loop._load_json("settings.json", {})["rate"] == 5e-5

    rows = [
        {
            "messages": [
                {"role": "user", "content": f"ask {i}"},
                {"role": "assistant", "content": f"<!doctype html><html><body>{i}</body></html>"},
            ],
            "category": "html-app",
        }
        for i in range(200)
    ]
    (loop.dir / "verified" / "v.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )
    loop._save_json("versions.json", {
        "v000": {
            "version": "v000",
            "gguf": "SC-Coder-v000-Q6_K.gguf",
            "adapter": None,
            "eval_sha1": loop._compute_eval_sha1(),
            "eval_losses": {"html-app": 1.0},
            "bench_pass": 10,
            "bench_total": 24,
            "bench_by_cat": {"html-app": 2},
            "status": "deployed",
        }
    })
    loop._save_json("active.json", {"version": "v000", "previous": None, "gguf": "SC-Coder-v000-Q6_K.gguf"})

    seen_cmds = []

    async def noop_async(*args, **kwargs):
        return None

    async def fake_work(cmd, **kwargs):
        seen_cmds.append(cmd)
        return None

    async def fake_eval(*args, **kwargs):
        return {"html-app": 0.5}

    async def fake_bench(*args, **kwargs):
        return {"bench_pass": 5, "bench_total": 24, "bench_by_cat": {"html-app": 1}, "items": []}

    loop.trainer.free_memory = noop_async
    loop.trainer._set = noop_async
    loop.trainer._work = fake_work
    loop.trainer._convert = noop_async
    monkeypatch.setattr(loop, "_eval_losses", fake_eval)
    monkeypatch.setattr(loop, "_bench_gguf", fake_bench)
    monkeypatch.setattr(improve.shutil, "disk_usage", lambda _: SimpleNamespace(total=10**12, used=0, free=10**12))

    res = await loop.cycle(force=False, deploy=True)
    assert res["accepted"] is False
    assert not (loop.dir / "trained_hashes.txt").exists()
    assert loop.state["last_cycle_date"] == "2026-12-01"
    assert loop._load_json("state.json", {})["last_cycle_date"] == "2026-12-01"
    train_cmd = next(c for c in seen_cmds if "--rate" in c)
    assert train_cmd[train_cmd.index("--rate") + 1] == "5e-05"


def test_build_batch_caps_tools_at_12_percent(tmp_path):
    loop = _make_loop(tmp_path)
    rows = [
        {"messages": [{"role": "user", "content": f"t{i}"}, {"role": "assistant", "content": f'{{"changes":[{{"line":1,"replace":"{i}"}}]}}'}], "category": "tools"}
        for i in range(100)
    ] + [
        {"messages": [{"role": "user", "content": f"h{i}"}, {"role": "assistant", "content": f"<!doctype html><html><body>{i}</body></html>"}], "category": "html-app"}
        for i in range(200)
    ]
    (loop.dir / "verified" / "mix.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    batch_out = loop.dir / "batches" / "cap.jsonl"
    info = loop.build_batch(batch_out, max_rows=200, replay=0.0, seed=1)
    assert info["untrained"] == 200
    written = [json.loads(ln) for ln in batch_out.read_text("utf-8").splitlines()]
    tools_count = sum(1 for r in written if r.get("category") == "tools")
    assert tools_count <= max(20, int(200 * 0.12))


def test_strip_self_tests():
    # Pattern A: IIFE selfTest preserving trailing init call
    iife_html = (
        "<!doctype html><html><body><script>\n"
        "function commit(){}\n"
        "(function selfTest(){\n"
        "  console.assert(1 === 1, 'ok');\n"
        "  grid = bak; commit();\n"
        "})();\n"
        "</script></body></html>"
    )
    out_a = improve.strip_self_tests(iife_html)
    assert "console.assert" not in out_a
    assert "commit();" in out_a

    # Pattern B1: trailing clicks + asserts removed
    css_html = (
        "<!doctype html><html><body><script>\n"
        "btn.addEventListener('click', () => {});\n"
        "\n"
        "// checks\n"
        "btn.click();\n"
        "console.assert(true, 'a');\n"
        "btn.click();\n"
        "console.assert(true, 'b');\n"
        "</script></body></html>"
    )
    out_b1 = improve.strip_self_tests(css_html)
    assert "console.assert" not in out_b1
    assert "btn.click()" not in out_b1
    assert "btn.addEventListener" in out_b1

    # Pattern B2: tail ending in setup() preserves setup()
    tail_init_html = (
        "<!doctype html><html><body><script>\n"
        "function setup(){}\n"
        "console.assert(1 === 1, 'a');\n"
        "setup();\n"
        "</script></body></html>"
    )
    out_b2 = improve.strip_self_tests(tail_init_html)
    assert "console.assert" not in out_b2
    assert "setup();" in out_b2

    # Pattern C: three.js asserts before animate()
    three_html = (
        "<!doctype html><html><body>"
        "<script src='https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js'></script>"
        "<script>\n"
        "const balls = [1, 2];\n"
        "console.assert(balls.length === 2, 'two balls');\n"
        "function animate() {\n"
        "  requestAnimationFrame(animate);\n"
        "}\n"
        "animate();\n"
        "</script></body></html>"
    )
    out_c = improve.strip_self_tests(three_html)
    assert "console.assert" not in out_c
    assert "function animate()" in out_c and "requestAnimationFrame(animate)" in out_c


def test_build_batch_weights_threejs_2x(tmp_path):
    loop = _make_loop(tmp_path)
    rows = [
        {"messages": [{"role": "user", "content": f"t{i}"}, {"role": "assistant", "content": f"<!doctype html><html><body>{i}</body></html>"}], "category": "threejs"}
        for i in range(40)
    ] + [
        {"messages": [{"role": "user", "content": f"h{i}"}, {"role": "assistant", "content": f"<!doctype html><html><body>{i}</body></html>"}], "category": "html-app"}
        for i in range(40)
    ]
    (loop.dir / "verified" / "mix3d.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    batch_out = loop.dir / "batches" / "w3d.jsonl"
    info = loop.build_batch(batch_out, max_rows=30, replay=0.0, seed=1)
    assert info["untrained"] == 30
    written = [json.loads(ln) for ln in batch_out.read_text("utf-8").splitlines()]
    assert sum(1 for r in written if r.get("category") == "threejs") == 20
    assert sum(1 for r in written if r.get("category") == "html-app") == 10


def test_cross_process_cycle_lock(tmp_path):
    import os
    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 11, 29, 2, 0))
    (loop.dir / "cycle.lock").write_text(json.dumps({"pid": os.getpid(), "started": 1.0}), encoding="utf-8")
    assert loop.can_run_cycle() == (False, "cycle lock active")
    (loop.dir / "cycle.lock").write_text(json.dumps({"pid": 9999999, "started": 1.0}), encoding="utf-8")
    assert loop.can_run_cycle() == (True, "ready")
    assert not (loop.dir / "cycle.lock").exists()


def test_decide_penalizes_crashes():
    assert improve._is_bench_crash({"ok": True, "errors": [], "blank": False, "reasons": []}) is False
    assert improve._is_bench_crash({"ok": False, "errors": ["pageerror: boom"], "blank": False, "reasons": ["runtime_errors (1)"]}) is True
    assert improve._is_bench_crash({"ok": False, "errors": [], "blank": True, "reasons": ["blank_render (stddev=0.00)"]}) is True
    assert improve._is_bench_crash({"ok": False, "errors": [], "blank": False, "reasons": ["rust_compile_error"]}) is True

    active = {"eval_losses": {"html-app": 0.50}, "bench_pass": 16, "bench_crashes": 4, "bench_score": 12, "bench_by_cat": {"threejs": 3}}
    more_crashes = {"eval_losses": {"html-app": 0.45}, "bench_pass": 16, "bench_crashes": 10, "bench_score": 6, "bench_by_cat": {"threejs": 3}}
    ok, reason = decide(more_crashes, active)
    assert ok is False and "crash penalties" in reason

    fewer_crashes = {"eval_losses": {"html-app": 0.50}, "bench_pass": 16, "bench_crashes": 2, "bench_score": 14, "bench_by_cat": {"threejs": 3}}
    ok2, reason2 = decide(fewer_crashes, active)
    assert ok2 is True and "bench score improved" in reason2
