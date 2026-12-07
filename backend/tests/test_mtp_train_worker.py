"""The guesser trainer's file handling: swapping the guesser block between GGUFs. (Training itself needs the
training environment's PyTorch and a GPU; it is proven by running it, see LOCAL-AI-GUIDE-2026-12-06.md.)"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

GGUF_PY = Path.home() / "SharedCanvasData" / "training" / "converter" / "gguf-py"
np = pytest.importorskip("numpy")
if not GGUF_PY.is_dir():
    pytest.skip("the GGUF converter isn't installed", allow_module_level=True)
sys.path.insert(0, str(GGUF_PY))
gguf = pytest.importorskip("gguf")

from app import mtp_train_worker  # noqa: E402


def _tiny(path: Path, fill: float, extra_key: str | None = None) -> None:
    w = gguf.GGUFWriter(str(path), arch="qwen35")
    w.add_block_count(2)
    w.add_uint32("qwen35.nextn_predict_layers", 1)
    if extra_key:
        w.add_string(extra_key, "kept")
    w.add_tensor("blk.0.attn_q.weight", np.full((4, 8), 1.0, dtype=np.float32))
    w.add_tensor("blk.1.nextn.eh_proj.weight", np.full((4, 8), fill, dtype=np.float32))
    w.add_tensor("blk.1.attn_q.weight", np.full((2, 8), fill, dtype=np.float16))
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()


def test_splice_swaps_only_the_guesser_block(tmp_path):
    main, donor, out = tmp_path / "main.gguf", tmp_path / "donor.gguf", tmp_path / "out.gguf"
    _tiny(main, 2.0, extra_key="general.name")
    _tiny(donor, 7.0)
    mtp_train_worker.splice(SimpleNamespace(splice=str(main), donor=str(donor), out=str(out), gguf_py=str(GGUF_PY)))
    r = gguf.GGUFReader(str(out))
    tensors = {t.name: t for t in r.tensors}
    assert float(tensors["blk.0.attn_q.weight"].data.flat[0]) == 1.0, "the model itself is untouched"
    assert float(tensors["blk.1.nextn.eh_proj.weight"].data.flat[0]) == 7.0
    assert float(tensors["blk.1.attn_q.weight"].data.flat[0]) == 7.0
    assert r.fields["general.name"].contents() == "kept" and r.fields["qwen35.nextn_predict_layers"].contents() == 1


def test_splice_refuses_mismatched_blocks(tmp_path):
    main, donor = tmp_path / "main.gguf", tmp_path / "donor.gguf"
    _tiny(main, 2.0)
    w = gguf.GGUFWriter(str(donor), arch="qwen35")
    w.add_block_count(2)
    w.add_tensor("blk.1.nextn.eh_proj.weight", np.zeros((4, 8), dtype=np.float32))
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()
    with pytest.raises(SystemExit, match="don't match"):
        mtp_train_worker.splice(SimpleNamespace(splice=str(main), donor=str(donor), out=str(tmp_path / "o.gguf"), gguf_py=str(GGUF_PY)))
