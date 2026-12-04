"""TritNet - the from-scratch ternary network. Skips the torch parts where torch isn't installed."""
import os

import pytest

from tritmind import tritnet
from tritmind.memory import MemoryStore
from tritmind.trits import unpack_trits


def test_tokenizer_round_trip():
    tok = tritnet.ByteTokenizer()
    ids = tok.encode("héllo 🔺", add_bos=True, add_eos=True)
    assert ids[0] == 256 and ids[-1] == 257 and max(ids) < 259
    assert tok.decode(ids) == "héllo 🔺"


def test_examples_from_memory():
    memory = MemoryStore(None)
    memory.add("lesson", "guard empty lists", data={"bad": "return sum(x)/len(x)", "good": "return sum(x)/len(x) if x else 0"})
    memory.add("episode", "task", data={"code": "print(1)", "passed": True}, dedupe=False)
    memory.add("episode", "task2", data={"code": "print(y)", "passed": False}, dedupe=False)
    labels = sorted(label for _, label in tritnet.examples_from_memory(memory))
    assert labels.count(1) >= 2 and labels.count(0) >= 2


def test_gut_degrades_without_torch(tmp_path, monkeypatch):
    monkeypatch.setattr(tritnet, "torch", None, raising=False)
    monkeypatch.setattr(tritnet, "TORCH_AVAILABLE", False, raising=False)
    gut = tritnet.GutInstinct(str(tmp_path))
    assert gut.predict_risk("print(1)") is None and not gut.available


torch = pytest.importorskip("torch") if tritnet.TORCH_AVAILABLE else None
needs_torch = pytest.mark.skipif(not tritnet.TORCH_AVAILABLE, reason="needs torch")


@needs_torch
def test_bitlinear_weights_are_ternary():
    torch.manual_seed(0)
    layer = tritnet.BitLinear(16, 8)
    trits, scale = layer.ternary_weight()
    assert set(torch.unique(trits).tolist()) <= {-1, 0, 1} and scale > 0
    eff = layer.effective_weight() if hasattr(layer, "effective_weight") else trits.float() * scale
    assert len(torch.unique(eff.detach())) <= 3
    out = layer(torch.randn(2, 5, 16))
    out.sum().backward()
    assert layer.weight.grad is not None  # straight-through estimator lets gradients flow


@needs_torch
def test_lm_and_risk_training_and_save_load(tmp_path):
    cfg = tritnet.TritNetConfig(d_model=48, n_layers=2, n_heads=4, d_ff=96, max_len=64)
    gut = tritnet.GutInstinct(str(tmp_path), config=cfg, device="cpu")
    report = gut.train_lm(["def add(a, b):\n    return a + b\n" * 8], steps=60, lr=5e-3, batch_size=8, seq_len=48)
    assert report["loss"][-1] < report["loss"][0]
    buggy = [(f"x = [1, 2]\nprint(x[{i + 5}])  # index error\n", 1) for i in range(12)]
    fine = [(f"x = [1, 2]\nprint(x[{i % 2}])\n", 0) for i in range(12)]
    stats = gut.train_on_examples(buggy + fine, epochs=40, lr=5e-3, batch_size=8)
    assert stats["accuracy"] > 0.8 and gut.is_trained
    risk_bad, risk_ok = gut.predict_risk("x = [1, 2]\nprint(x[9])  # index error\n"), gut.predict_risk("x = [1, 2]\nprint(x[0])\n")
    assert 0 <= risk_ok < risk_bad <= 1
    assert isinstance(gut.generate("def ", max_new_tokens=20), str)
    gut.save()
    again = tritnet.GutInstinct(str(tmp_path), config=cfg, device="cpu")
    assert again.load() and again.is_trained
    assert abs(again.predict_risk("x = [1, 2]\nprint(x[0])\n") - risk_ok) < 1e-4
    stats = tritnet.ternary_stats(gut.model if hasattr(gut, "model") else gut)
    assert abs(stats["neg"] + stats["zero"] + stats["pos"] - 1) < 1e-6
    path = str(tmp_path / "net.trits")
    assert gut.export_ternary(path) > 0 and os.path.getsize(path) > 0


@needs_torch
def test_stdlib_corpus():
    texts = tritnet.stdlib_corpus(max_files=5, max_chars=50_000)
    assert texts and all(isinstance(t, str) for t in texts) and sum(map(len, texts)) <= 60_000
