"""Stronger SC-Coder training: LoRA shape options, folding a version into a new base, near-copy dedup, and
self-sampling (rejection sampling with real checks)."""
from __future__ import annotations

import json
import re
from datetime import datetime
from types import SimpleNamespace

import pytest

from app import coder_train_worker as worker
from app import improve
from app.improve import near_dup_key, row_hash
from test_improve import _make_loop  # pytest puts this folder on the path


def _row(ask: str, answer: str, cat: str = "html-app") -> dict:
    return {"messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": ask},
                         {"role": "assistant", "content": answer}], "category": cat}


def test_target_sets_add_the_mlp_and_leave_the_guesser_alone():
    mlp = "model.language_model.layers.3.mlp.down_proj"
    attn = "model.language_model.layers.0.linear_attn.in_proj_qkv"
    assert re.match(worker.ALL_LINEAR, mlp) and not re.match(worker.TARGETS, mlp)
    assert re.match(worker.ALL_LINEAR, attn) and re.match(worker.TARGETS, attn)
    for rx in worker.TARGET_SETS.values():
        assert not re.match(rx, "mtp.layers.0.mlp.down_proj"), "the built-in guesser isn't LoRA-trained"


def test_adapter_stacks(tmp_path):
    old, older = tmp_path / "v013", tmp_path / "v011"
    for d in (old, older):
        d.mkdir()
        (d / "adapter_config.json").write_text(json.dumps({"r": 16, "target_modules": worker.TARGETS}), "utf-8")
    assert worker.adapter_shape(old) == (16, "attention")
    # same shape: keep training the top adapter
    assert worker.plan_stack([str(old)], True, None, None) == (str(old), False, [])
    assert worker.plan_stack([str(old)], True, 16, "attention") == (str(old), False, [])
    # a new shape: a fresh adapter on top, everything below frozen
    assert worker.plan_stack([str(older), str(old)], True, 32, "all") == (None, True, [str(older), str(old)])
    # nothing yet: a fresh one; checking a model: everything frozen
    assert worker.plan_stack([], True, 32, "all") == (None, True, [])
    assert worker.plan_stack([str(old)], False, 32, "all") == (None, False, [str(old)])


def test_rank_flag_is_parsed_not_ignored(monkeypatch):
    seen = {}
    monkeypatch.setattr(worker, "train", lambda a: seen.update(rank=a.rank, targets=a.targets))
    monkeypatch.setattr("sys.argv", ["w", "--base", "b", "--data", "d", "--rank", "32", "--targets", "all"])
    worker.main()
    assert seen == {"rank": 32, "targets": "all"}


def test_near_copies_share_a_key():
    a = _row("Make a  Pricing page", "<html>\n  <body>\n    <p style='color:#fff'>Hi</p> <!-- note -->\n  </body>\n</html>")
    b = _row("make a pricing page", "<html><body><p style='color:#fff'>Hi</p></body></html>")
    c = _row("make a pricing page", "<html><body><p style='color:#000'>Hi</p></body></html>")
    url = _row("x", "<script src='https://cdn.example/a.js'></script>")
    url2 = _row("x", "<script src='https://cdn.example/b.js'></script>")
    assert near_dup_key(a) == near_dup_key(b)
    assert near_dup_key(a) != near_dup_key(c), "a colour is code, not a comment"
    assert near_dup_key(url) != near_dup_key(url2), "a web address is not a // comment"


def test_batch_counts_near_copies_once_and_never_a_held_out_twin(tmp_path):
    loop = _make_loop(tmp_path)
    held = _row("held task", "<html>HELD</html>")
    (loop.dir / "eval" / "html-app.jsonl").write_text(json.dumps(held) + "\n", "utf-8")
    rows = [_row("task one", "<html>ONE</html>"), _row("Task  one", "<html>\n ONE\n</html>"),
            _row("held  task", "<html> HELD </html>"), _row("task two", "<html>TWO</html>")]
    (loop.dir / "verified" / "v.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf-8")
    info = loop.build_batch(loop.dir / "batches" / "b.jsonl", max_rows=10, replay=0.0)
    written = [json.loads(ln) for ln in (loop.dir / "batches" / "b.jsonl").read_text("utf-8").splitlines()]
    assert info["untrained"] == 2 and info["near_copies"] == 2
    answers = sorted(re.sub(r"\s", "", r["messages"][-1]["content"]) for r in written)
    assert answers == ["<html>ONE</html>", "<html>TWO</html>"], "one of each pair, nothing like the held-out task"
    assert len(info["hashes"]) == 4, "near-copies are marked covered with their twin"


def test_new_settings_are_checked(tmp_path):
    loop = _make_loop(tmp_path)
    assert loop.lora_shape() == (16, "attention")
    loop.update_settings({"lora_rank": "32", "lora_targets": "all", "self_samples": 20})
    assert loop.lora_shape() == (32, "all") and loop.settings["self_samples"] == 20
    for bad in ({"lora_targets": "everything"}, {"lora_rank": 1000}, {"self_samples": -1}, {"lora_rank": "x"}):
        with pytest.raises(ValueError):
            loop.update_settings(bad)


async def _run_cycle(loop, monkeypatch, *, adapter_cfg: dict | None):
    rows = [_row(f"ask {i}", f"<!doctype html><html><body>{i}</body></html>") for i in range(200)]
    (loop.dir / "verified" / "v.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf-8")
    adapter = loop.dir / "adapters" / "v001"
    adapter.mkdir(parents=True)
    (adapter / "adapter_config.json").write_text(json.dumps(adapter_cfg), "utf-8")
    base_rec = {"eval_sha1": loop._compute_eval_sha1(), "eval_losses": {"html-app": 1.0}, "bench_pass": 10,
                "bench_total": 24, "bench_by_cat": {"html-app": 2}, "status": "deployed"}
    loop._save_json("versions.json", {"v000": {"version": "v000", "gguf": "SC-Coder-v000-Q6_K.gguf", "adapter": None, **base_rec},
                                      "v001": {"version": "v001", "gguf": "SC-Coder-v001-Q6_K.gguf", "adapter": str(adapter), **base_rec}})
    loop._save_json("active.json", {"version": "v001", "previous": "v000", "gguf": "SC-Coder-v001-Q6_K.gguf"})
    cmds: list[list[str]] = []
    evals: list[tuple] = []

    async def noop(*a, **k):
        return None

    async def fake_work(cmd, **k):
        cmds.append([str(x) for x in cmd])

    async def fake_eval(_worker, adapter_dir, base=None):
        evals.append(adapter_dir)
        return {"html-app": 0.5}

    async def fake_bench(*a, **k):
        return {"bench_pass": 5, "bench_total": 24, "bench_by_cat": {"html-app": 1}, "items": []}

    loop.trainer.free_memory = noop
    loop.trainer._set = noop
    loop.trainer._work = fake_work
    loop.trainer._convert = noop
    monkeypatch.setattr(loop, "_eval_losses", fake_eval)
    monkeypatch.setattr(loop, "_bench_gguf", fake_bench)
    monkeypatch.setattr(improve.shutil, "disk_usage", lambda _: SimpleNamespace(total=10**12, used=0, free=10**12))
    await loop.cycle(force=True, deploy=True)
    return cmds, adapter, evals


@pytest.mark.asyncio
async def test_same_shape_keeps_training_the_active_adapter(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 12, 6, 2, 0))
    cmds, adapter, evals = await _run_cycle(loop, monkeypatch, adapter_cfg={"r": 16, "target_modules": worker.TARGETS})
    cand = str(loop.dir / "adapters" / "v002")
    train = next(c for c in cmds if "--rate" in c)
    assert train[train.index("--adapter-in") + 1] == str(adapter), "exactly as before"
    merge = [c for c in cmds if "--merge" in c][-1]
    assert merge[merge.index("--adapter-in") + 1] == cand and evals[-1] == cand
    assert loop._load_json("versions.json", {})["v002"]["adapter"] == cand


@pytest.mark.asyncio
async def test_new_shape_stacks_a_fresh_adapter_on_the_active_one(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path, now=lambda: datetime(2026, 12, 6, 2, 0))
    loop.update_settings({"lora_rank": 32, "lora_targets": "all"})
    cmds, adapter, evals = await _run_cycle(loop, monkeypatch, adapter_cfg={"r": 16, "target_modules": worker.TARGETS})
    cand = str(loop.dir / "adapters" / "v002")
    train = next(c for c in cmds if "--rate" in c)
    assert train[train.index("--adapter-in") + 1] == str(adapter), "the active adapter comes along, frozen"
    assert train[train.index("--rank") + 1] == "32" and train[train.index("--targets") + 1] == "all"
    assert train[train.index("--base") + 1] == str(loop.base_model_dir), "no extra model copy"
    stack = f"{adapter},{cand}"
    merge = [c for c in cmds if "--merge" in c][-1]
    assert merge[merge.index("--adapter-in") + 1] == stack and evals[-1] == stack
    rec = loop._load_json("versions.json", {})["v002"]
    assert rec["adapter"] == stack and rec["lora"] == {"rank": 32, "targets": "all"}


def test_retention_keeps_every_adapter_in_a_kept_stack(tmp_path):
    loop = _make_loop(tmp_path)
    for v in ("v011", "v013", "v016", "v009"):
        (loop.dir / "adapters" / v).mkdir(parents=True)
    a = lambda v: str(loop.dir / "adapters" / v)  # noqa: E731
    versions = {"v000": {"adapter": None}, "v013": {"adapter": a("v013")}, "v016": {"adapter": f"{a('v011')},{a('v016')}"},
                "v009": {"adapter": a("v009")}}
    loop._enforce_retention(versions, {"version": "v016", "previous": "v013"})
    assert sorted(p.name for p in (loop.dir / "adapters").iterdir()) == ["v011", "v013", "v016"]


def test_practice_prompts_skip_benchmark_and_held_out_tasks(tmp_path):
    loop = _make_loop(tmp_path)
    bench = json.loads(improve.BENCH_FILE.read_text("utf-8"))
    bench_ask = next(p["ask"] for p in bench if p["category"] == "html-app")
    held = _row("held out page", "<html>h</html>")
    (loop.dir / "eval" / "html-app.jsonl").write_text(json.dumps(held) + "\n", "utf-8")
    rows = [_row(bench_ask, "<html>b</html>"), _row("held out  page", "<html>h2</html>"), _row("a fresh page", "<html>f</html>"),
            _row("sum a list in python", "print(sum([1, 2]))", "python"), _row("x", "{}", "tools")]
    (loop.dir / "verified" / "v.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf-8")
    loop._save_json("versions.json", {"v000": {"bench_by_cat": {"html-app": 4, "python": 0}}})
    loop._save_json("active.json", {"version": "v000"})
    pool = loop.self_sample_pool(10)
    assert [p["ask"] for p in pool] == ["sum a list in python", "a fresh page"], "weakest category first, no test tasks"
    assert pool[0]["messages"][-1]["role"] == "user", "the model answers the row's own question"


def test_only_passing_answers_are_kept(tmp_path):
    loop = _make_loop(tmp_path)
    item = {"messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "double a number"}],
            "category": "python", "ask": "double a number", "ask_id": "abc"}
    good = "def double(x):\n    return x * 2\n\nassert double(4) == 8\nprint(double(4))\n"
    res = loop._check_self_samples([(item, ["print(1 / 0)\n", good, good, ""])], "SC-Coder-test.gguf")
    assert res["kept"] == 1 and res["passed_samples"] == 1 and res["samples"] == 4
    kept = [json.loads(ln) for f in (loop.dir / "verified").glob("self-*.jsonl") for ln in f.read_text("utf-8").splitlines()]
    assert kept[0]["messages"][-1]["content"] == good and kept[0]["source"] == "self"
    assert row_hash(kept[0]) in loop._load_hashes("verified_hashes.txt")
    assert "abc" in loop._load_hashes("self_sampled_asks.txt"), "the same task isn't practised again"


@pytest.mark.asyncio
async def test_self_samples_end_to_end_with_a_stand_in_model(tmp_path, monkeypatch):
    loop = _make_loop(tmp_path)
    rows = [_row(f"python task {i}", f"print({i})", "python") for i in range(3)]
    (loop.dir / "verified" / "v.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf-8")
    runtime = tmp_path / "rt"
    runtime.mkdir()
    (runtime / "llama-server.exe").write_text("", "utf-8")
    loop.trainer.runtime_dir = lambda: runtime
    gguf = loop.trainer.models_dir / "SC-Coder-v000-Q6_K.gguf"
    gguf.write_text("", "utf-8")
    replies = iter(["```python\nprint(undefined_name)\n```", "```python\nprint(2 + 2)\n```"] * 10)
    started = []

    async def fake_start(*a, **k):
        started.append(a)
        return "proc"

    async def fake_stop(proc):
        started.append("stopped")

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, url, json):
            assert json["top_k"] == 20 and json["repeat_penalty"] == 1.0
            body = {"choices": [{"message": {"content": next(replies)}, "finish_reason": "stop"}]}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)

    monkeypatch.setattr(improve, "start_llama_server", fake_start)
    monkeypatch.setattr(improve, "stop_llama_server", fake_stop)
    monkeypatch.setattr(improve.httpx, "AsyncClient", FakeClient)
    res = await loop.run_self_samples(2, tries=2, gguf=gguf)
    assert res["prompts"] == 2 and res["samples"] == 4 and res["kept"] == 2 and res["pass_rate"] == 0.5
    assert started[-1] == "stopped", "the model is unloaded before the checks run"
