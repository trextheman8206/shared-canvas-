"""Model downloads and the library: vision add-ons recognised however they're named, and search that reaches models
published in any format (their GGUF builds for this laptop, or /colab model for the Colab GPU)."""
import asyncio

import httpx
import pytest

from app import localai


def touch(path, size=16):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)
    return path


@pytest.mark.parametrize("name,projector", [
    ("mmproj-F16.gguf", True), ("mmproj-model-f16.gguf", True), ("Ternary-Bonsai-2.5-27B-mmproj-BF16.gguf", True),
    ("Qwen2.5-VL-7B-Instruct-mmproj-Q8_0.gguf", True), ("model.mmproj-q8_0.gguf", True), ("vision-projector-f16.gguf", True),
    ("Ternary-Bonsai-2.5-27B-PQ2_0.gguf", False), ("Qwen3-8B-Q4_K_M.gguf", False), ("gemma-4-12b-it-Q3_K_M.gguf", False),
])
def test_projector_names(name, projector):
    assert localai.is_projector(name) is projector


def test_a_lone_projector_is_not_a_model_and_pairs_with_its_model(tmp_path, monkeypatch):
    monkeypatch.setenv("CW_ONLY_APP_MODELS", "1")
    models_dir = tmp_path / "app" / "models"
    lone = touch(models_dir / "prism-ml" / "Ternary-Bonsai-2.5-27B-GGUF" / "Ternary-Bonsai-2.5-27B-mmproj-BF16.gguf")
    library = localai.Library(tmp_path / "app")
    assert library.scan(refresh=True) == []  # only the add-on arrived: nothing to offer, nothing that fails to load
    touch(lone.parent / "Ternary-Bonsai-2.5-27B-PQ2_0.gguf", 64)
    other = touch(models_dir / "unsloth" / "gemma-GGUF" / "gemma-Q4.gguf", 32)
    touch(other.parent / "mmproj-BF16.gguf")
    models = {m["name"]: m for m in library.scan(refresh=True)}
    assert set(models) == {"Ternary-Bonsai-2.5-27B-PQ2_0", "gemma-Q4"}
    assert models["Ternary-Bonsai-2.5-27B-PQ2_0"]["vision_file"] == str(lone)
    assert models["gemma-Q4"]["vision_file"].endswith("mmproj-BF16.gguf")


def mock_hub(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), follow_redirects=True))
    monkeypatch.setattr(localai, "nvidia_info", lambda: {"total_mb": 6144})


def test_download_list_marks_any_projector_as_vision(tmp_path, monkeypatch):
    tree = [{"type": "file", "path": "Ternary-Bonsai-2.5-27B-mmproj-BF16.gguf", "size": 870_000_000, "lfs": {"size": 870_000_000, "oid": "a" * 64}},
            {"type": "file", "path": "Ternary-Bonsai-2.5-27B-PQ2_0.gguf", "size": 7_660_000_000, "lfs": {"size": 7_660_000_000, "oid": "b" * 64}}]

    def handler(request):
        return httpx.Response(200, json=tree)
    mock_hub(monkeypatch, handler)
    downloads = localai.Downloads(localai.Library(tmp_path / "app"))
    rows = asyncio.run(downloads.files("prism-ml/Ternary-Bonsai-2.5-27B-GGUF"))
    assert {r["file"]: r["vision"] for r in rows} == {"Ternary-Bonsai-2.5-27B-mmproj-BF16.gguf": True,
                                                       "Ternary-Bonsai-2.5-27B-PQ2_0.gguf": False}
    with pytest.raises(ValueError):  # the add-on alone can't be chosen as the model to download
        asyncio.run(downloads.start("prism-ml/Ternary-Bonsai-2.5-27B-GGUF", "Ternary-Bonsai-2.5-27B-mmproj-BF16.gguf"))
    wanted = asyncio.run(downloads._wanted_files("prism-ml/Ternary-Bonsai-2.5-27B-GGUF",
                                                 next(r for r in rows if not r["vision"]), rows))
    assert [w["file"] for w in wanted] == ["Ternary-Bonsai-2.5-27B-PQ2_0.gguf", "Ternary-Bonsai-2.5-27B-mmproj-BF16.gguf"]


def test_search_reaches_models_in_any_format(tmp_path, monkeypatch):
    listing = [
        {"id": "Qwen/Qwen3-8B", "downloads": 9, "likes": 1, "tags": ["transformers"], "pipeline_tag": "text-generation", "library_name": "transformers"},
        {"id": "unsloth/Qwen3-8B-GGUF", "downloads": 8, "likes": 1, "tags": ["gguf"], "pipeline_tag": "text-generation"},
        {"id": "Qwen/Qwen3-Embedding-8B", "downloads": 7, "likes": 1, "tags": [], "pipeline_tag": "feature-extraction"},
        {"id": "someone/obscure-llm", "downloads": 1, "likes": 0, "tags": [], "pipeline_tag": "text-generation"},
    ]

    def handler(request):
        filters = request.url.params.get_list("filter")
        if any(f.startswith("base_model:quantized:") for f in filters):
            base = next(f for f in filters if f.startswith("base_model:quantized:")).split(":", 2)[2]
            return httpx.Response(200, json=[{"id": "unsloth/Qwen3-8B-GGUF"}] if base == "Qwen/Qwen3-8B" else [])
        return httpx.Response(200, json=listing)
    mock_hub(monkeypatch, handler)
    rows = asyncio.run(localai.Downloads(localai.Library(tmp_path / "app")).search("qwen3"))
    assert [r["id"] for r in rows] == ["unsloth/Qwen3-8B-GGUF"]  # the transformers model is offered as its GGUF build, once
    assert rows[0]["build_of"] == "Qwen/Qwen3-8B"


def test_video_models_in_their_makers_format_get_the_diffusers_copy(tmp_path, monkeypatch):
    """Wan2.1's original release can't be loaded by the media worker; its -Diffusers copy can. AnimateLCM is only an
    add-on: refused before downloading anything."""
    from app import studio
    fetched = []

    def handler(request):
        path = request.url.path
        if path.endswith("/tree/main") or "/tree/" in path:
            repo = path.split("/api/models/")[1].split("/tree/")[0]
            if repo == "Wan-AI/Wan2.1-T2V-1.3B":
                return httpx.Response(200, json=[{"type": "file", "path": "Wan2.1_VAE.pth", "size": 5}, {"type": "file", "path": "config.json", "size": 2}])
            if repo == "wangfuyun/AnimateLCM":  # a motion add-on: diffusers weights, but no pipeline (model_index.json)
                return httpx.Response(200, json=[{"type": "file", "path": "config.json", "size": 2},
                                                 {"type": "file", "path": "diffusion_pytorch_model.safetensors", "size": 4}])
            return httpx.Response(200, json=[{"type": "file", "path": "model_index.json", "size": 2},
                                             {"type": "file", "path": "transformer/diffusion_pytorch_model.safetensors", "size": 4}])
        if path == "/api/models/Wan-AI/Wan2.1-T2V-1.3B-Diffusers":
            return httpx.Response(200, json={"siblings": [{"rfilename": "model_index.json"}]})
        if path.startswith("/api/models/"):
            return httpx.Response(401, json={})
        if path == "/api/models":
            return httpx.Response(200, json=[])
        fetched.append(path)
        return httpx.Response(200, content=b"x" * 4)
    mock_hub(monkeypatch, handler)

    async def fake_fetch(url, dest, digest, size, progress, headers, client=None):
        fetched.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"{}")
    monkeypatch.setattr(studio, "fetch_file", fake_fetch)
    shop = studio.ModelShop(tmp_path / "media", trainer=None, downloads=localai.Downloads(localai.Library(tmp_path / "app")))

    async def go():
        job = shop.start("Wan-AI/Wan2.1-T2V-1.3B", shop.root / "video" / "Wan-AI__Wan2.1-T2V-1.3B", "Wan 2.1")
        await shop.tasks[job["id"]]
        assert job["state"] == "done" and job["repo"] == "Wan-AI/Wan2.1-T2V-1.3B-Diffusers" and "Diffusers" in job["note"]
        assert all("Wan2.1-T2V-1.3B-Diffusers" in u for u in fetched)
        bad = shop.start("wangfuyun/AnimateLCM", shop.root / "video" / "wangfuyun__AnimateLCM", "AnimateLCM")
        await shop.tasks[bad["id"]]
        assert bad["state"] == "error" and "makers' own format" in bad["error"]
    asyncio.run(go())


def test_a_model_without_gguf_files_explains_the_choices(tmp_path, monkeypatch):
    def handler(request):
        if "/tree/" in request.url.path:
            return httpx.Response(200, json=[{"type": "file", "path": "model-00001-of-00004.safetensors", "size": 5}])
        return httpx.Response(200, json=[{"id": "bartowski/Qwen_Qwen3-8B-GGUF"}])
    mock_hub(monkeypatch, handler)
    with pytest.raises(ValueError) as err:
        asyncio.run(localai.Downloads(localai.Library(tmp_path / "app")).files("Qwen/Qwen3-8B"))
    assert "bartowski/Qwen_Qwen3-8B-GGUF" in str(err.value) and "/colab model Qwen/Qwen3-8B" in str(err.value)
