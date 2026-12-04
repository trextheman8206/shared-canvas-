"""Choosing what to download, and what's in a dataset."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.studio import KINDS, ModelShop, wanted_files
from app.training import Trainer, TrainingError, _kinds_in


def file(path, size=10):
    return {"type": "file", "path": path, "size": size}


def test_a_picture_model_downloads_only_what_it_needs():
    tree = [file("model_index.json"), file("v1-5-pruned.safetensors", 7000), file("unet/config.json"), file("unet/diffusion_pytorch_model.safetensors", 3000),
            file("unet/diffusion_pytorch_model.fp16.safetensors", 1500), file("unet/diffusion_pytorch_model.bin", 3000), file("text_encoder/model.safetensors", 500),
            file("tokenizer/merges.txt"), file("README.md"), file("handler.py"), file("sample.png")]
    names = {f["path"] for f in wanted_files(tree)}
    assert names == {"model_index.json", "unet/config.json", "unet/diffusion_pytorch_model.fp16.safetensors", "text_encoder/model.safetensors", "tokenizer/merges.txt"}


def test_a_repositorys_own_code_and_unsafe_weights_never_come_along():
    names = {f["path"] for f in wanted_files([file("config.json"), file("pytorch_model.bin"), file("modeling_x.py"), file("model.ckpt")])}
    assert names == {"config.json"}


def test_only_models_this_app_can_run_are_listed():
    assert KINDS["image"]["filter"] == KINDS["video"]["filter"] == "diffusers" and KINDS["voice"]["filter"] == "transformers" and KINDS["text"]["filter"] == "gguf"


def test_a_datasets_kinds_come_from_its_files():
    assert _kinds_in({"image": {"path": "a/b.PNG"}, "text": "a dog"}) == {"image", "text"}
    assert _kinds_in({"audio": {"path": "a/b.wav"}}) == {"audio"}
    assert _kinds_in({"clip": {"path": "a/b.mp4"}}) == {"video"}
    assert _kinds_in({"question": "why", "answer": "because"}) == {"text"}


@pytest.fixture()
def shop(tmp_path):
    return ModelShop(tmp_path, SimpleNamespace(), SimpleNamespace())


def test_the_first_model_of_a_kind_is_the_one_used_until_you_choose(shop, tmp_path):
    assert shop.active("voice") is None
    (tmp_path / "voice" / "a__one").mkdir(parents=True)
    (tmp_path / "voice" / "b__two").mkdir()
    for name in ("a__one", "b__two"):  # a voice model the worker can load has its config
        (tmp_path / "voice" / name / "config.json").write_text("{}", "utf-8")
    assert shop.active("voice").name == "a__one"
    shop.choose("voice", "b__two")
    assert shop.active("voice").name == "b__two"
    assert [m["id"] for m in shop.installed() if m["active"]] == ["b__two"]
    shop.delete("voice", "b__two")
    assert shop.active("voice").name == "a__one"


@pytest.mark.parametrize("kind,name", [("voice", "../secret"), ("nope", "a"), ("image", "a/b")])
def test_model_folders_stay_in_their_place(shop, kind, name):
    with pytest.raises(ValueError):
        shop.folder(kind, name)


def test_a_half_finished_download_isnt_offered(shop, tmp_path):
    (tmp_path / "image" / "x__y.part").mkdir(parents=True)
    assert shop.active("image") is None


async def nothing(*_):
    return None


@pytest.fixture()
def trainer(tmp_path):
    return Trainer(tmp_path, tmp_path / "models", lambda: None, nothing, nothing)


def test_only_what_you_fetched_can_be_a_base(trainer, tmp_path):
    (tmp_path / "datasets").mkdir()
    (tmp_path / "datasets" / "d.jsonl").write_text("{}", "utf-8")
    with pytest.raises(TrainingError):
        trainer.start("local:missing", "d.jsonl", "n", 10)
    with pytest.raises(TrainingError):
        trainer.start("someone/anything", "d.jsonl", "n", 10)
    (tmp_path / "bases" / "org__model").mkdir(parents=True)
    (tmp_path / "bases" / "org__other.part").mkdir()
    assert "local:org__model" in [b["id"] for b in trainer.bases()]
    assert "local:org__other.part" not in [b["id"] for b in trainer.bases()]


def test_a_dataset_with_files_reports_its_whole_size(trainer, tmp_path):
    folder = tmp_path / "datasets"
    (folder / "d_files").mkdir(parents=True)
    (folder / "d_files" / "1.png").write_bytes(b"x" * 2_000_000)
    (folder / "d.jsonl").write_text(json.dumps({"image": {"path": str(folder / "d_files" / "1.png")}}) + "\n", "utf-8")
    described = trainer.local_datasets()[0]
    assert described["mb"] >= 2 and described["kinds"] == ["image"] and described["rows"] == 1
    trainer.delete_dataset("d.jsonl")
    assert not (folder / "d_files").exists() and not trainer.local_datasets()


def test_a_scratch_run_needs_a_real_kind_and_dataset(trainer, tmp_path):
    (tmp_path / "datasets").mkdir()
    (tmp_path / "datasets" / "d.jsonl").write_text("{}", "utf-8")
    with pytest.raises(TrainingError):
        trainer.start_scratch("smell", "d.jsonl", "n", 10)
    with pytest.raises(TrainingError):
        trainer.start_scratch("image", "missing.jsonl", "n", 10)


def test_the_scratch_worker_is_safe_to_load():
    source = (Path(__file__).resolve().parent.parent / "app" / "scratch_worker.py").read_text("utf-8")
    assert "weights_only=True" in source and "trust_remote_code=True" not in source
