"""The built-in model runner: finding models, downloading them safely, and the speed work around it."""
import asyncio
import hashlib
import json
import zipfile

import httpx
import pytest

from app import localai
from app.agent import PICTURE_NOTE, state_for_prompt
from app.gateway.base import ReplyStream
from app.gateway.local import LocalProvider
from app.hub import Hub
from app.main import SameMachineOnly


def touch(path, size=10):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0" * size)
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(localai.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    monkeypatch.delenv("CW_ONLY_APP_MODELS", raising=False)
    return tmp_path


def test_finds_models_from_every_app(home):
    touch(home / ".lmstudio/models/org/Big-GGUF/Big-Q4.gguf", 2000)
    touch(home / ".lmstudio/models/org/Big-GGUF/mmproj-Big.gguf")
    touch(home / ".lmstudio/models/org/Split/Split-00001-of-00002.gguf")
    touch(home / ".lmstudio/models/org/Split/Split-00002-of-00002.gguf")
    touch(home / ".cache/huggingface/hub/models--acme--Tiny/snapshots/abc/Tiny.gguf")
    touch(home / "app/models/me/Mine/Mine.gguf")
    touch(home / "app/models/me/Mine/Half.gguf.part")
    blob = touch(home / ".ollama/models/blobs/sha256-aaa")
    manifest = home / ".ollama/models/manifests/registry.ollama.ai/library/mistral/7b"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:aaa"}]}))

    found = {m["id"]: m for m in localai.Library(home / "app").scan()}
    assert set(found) == {"org/Big-GGUF/Big-Q4.gguf", "org/Split/Split-00001-of-00002.gguf", "acme/Tiny/Tiny.gguf",
                          "me/Mine/Mine.gguf", "ollama/mistral:7b"}
    assert found["org/Big-GGUF/Big-Q4.gguf"]["vision_file"].endswith("mmproj-Big.gguf")
    assert found["ollama/mistral:7b"]["path"] == str(blob)
    assert found["me/Mine/Mine.gguf"]["source"] == "app" and found["acme/Tiny/Tiny.gguf"]["source"] == "Hugging Face"


def test_only_models_that_are_safe_to_delete_can_be(home):
    """Ours and LM Studio's can be deleted (the person confirms in Models); Ollama's blobs are shared between models, so never."""
    lmstudio = touch(home / ".lmstudio/models/org/X/X.gguf")
    ours = touch(home / "app/models/me/Y/Y.gguf")
    blob = touch(home / ".ollama/models/blobs/sha256-bbb")
    manifest = home / ".ollama/models/manifests/registry.ollama.ai/library/llama/1b"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:bbb"}]}))
    library = localai.Library(home / "app")
    with pytest.raises(PermissionError):
        library.delete("ollama/llama:1b")
    assert blob.exists()
    with pytest.raises(PermissionError):
        library.delete("no/such/model.gguf")
    library.delete("org/X/X.gguf")
    assert not lmstudio.exists()
    library.delete("me/Y/Y.gguf")
    assert not ours.exists()


def serve(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), follow_redirects=True))


async def _quiet(done, total):
    pass


def test_download_resumes_and_checks_the_hash(tmp_path, monkeypatch):
    content = b"model bytes " * 1000
    digest = hashlib.sha256(content).hexdigest()
    seen = []

    def handler(request):
        seen.append(request.headers.get("range"))
        start = int((request.headers.get("range") or "bytes=0-").split("=")[1].rstrip("-"))
        return httpx.Response(206 if start else 200, content=content[start:])
    serve(monkeypatch, handler)
    dest = tmp_path / "m.gguf"
    dest.with_name("m.gguf.part").write_bytes(content[:100])
    asyncio.run(localai.fetch_file("https://x/m", dest, digest, len(content), _quiet))
    assert dest.read_bytes() == content and seen == ["bytes=100-"]
    assert not dest.with_name("m.gguf.part").exists()

    bad = tmp_path / "bad.gguf"
    with pytest.raises(RuntimeError, match="damaged"):
        asyncio.run(localai.fetch_file("https://x/m", bad, "0" * 64, None, _quiet))
    assert not bad.exists(), "a file that fails its check never gets its real name"


def test_unzip_refuses_paths_outside_the_folder(tmp_path):
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("../../evil.txt", "x")
    with pytest.raises(RuntimeError, match="unsafe"):
        localai.safe_extract(archive, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_hugging_face_listing_and_safe_names(tmp_path, monkeypatch):
    monkeypatch.setattr(localai, "nvidia_info", lambda: {"driver": 590, "total_mb": 6144, "free_mb": 5000})
    tree = [{"type": "file", "path": "M-Q4.gguf", "size": 4_000_000_000, "lfs": {"oid": "a" * 64, "size": 4_000_000_000}},
            {"type": "file", "path": "M-Q8.gguf", "size": 9_000_000_000, "lfs": {"oid": "b" * 64, "size": 9_000_000_000}},
            {"type": "file", "path": "mini.gguf", "size": 500_000_000},
            {"type": "file", "path": "mmproj-F16.gguf", "size": 900_000_000},
            {"type": "file", "path": "README.md", "size": 10}]
    serve(monkeypatch, lambda request: httpx.Response(200, json=tree))
    downloads = localai.Downloads(localai.Library(tmp_path))
    files = {f["file"]: f for f in asyncio.run(downloads.files("org/M-GGUF"))}
    assert "README.md" not in files and files["mmproj-F16.gguf"]["vision"]
    assert files["M-Q4.gguf"]["fit"] == "gpu" and files["M-Q8.gguf"]["fit"] == "slow" and files["mini.gguf"]["mini"]
    for bad in ("../evil/x", "a/b/c", "org name/x"):
        with pytest.raises(ValueError):
            asyncio.run(downloads.files(bad))
    with pytest.raises(ValueError, match="isn't in this model"):
        asyncio.run(downloads.start("org/M-GGUF", "../../../etc.gguf"))


def test_mini_ai_choice(home, monkeypatch):
    # Sizes are scaled down so this never writes gigabytes to the disk.
    monkeypatch.setattr(localai, "gpu_room", lambda: 1000)
    monkeypatch.setattr(localai, "MINI_MAX_BYTES", 100)
    touch(home / ".lmstudio/models/org/Qwen2.5-Coder-14B/Qwen2.5-Coder-14B-Q4.gguf", 5000)
    touch(home / ".lmstudio/models/org/Qwen2.5-4B/Qwen2.5-4B-Q4.gguf", 500)
    touch(home / "app/models/q/Qwen2.5-Coder-0.5B.gguf")
    touch(home / "app/models/g/Gemma-3-270m.gguf")
    library = localai.Library(home / "app")
    runner = localai.Runner(home / "app", localai.Runtime(home / "app"), library)
    model = library.find("org/Qwen2.5-Coder-14B/Qwen2.5-Coder-14B-Q4.gguf")
    assert runner.pick_mini(model)["name"] == "Qwen2.5-Coder-0.5B", "same family, and the model is big enough to gain"
    assert runner.pick_mini(library.find("org/Qwen2.5-4B/Qwen2.5-4B-Q4.gguf")) is None, "too quick already to gain"
    runner.settings["mini"] = "off"
    assert runner.pick_mini(model) is None and localai.speed_flags(None, runner.speed_mode()) == []
    runner.settings["mini"] = "repeat"
    assert localai.speed_flags(None, runner.speed_mode()) == ["--spec-type", "ngram-mod"]
    flags = localai.speed_flags(library.find("q/Qwen2.5-Coder-0.5B.gguf"), "on")
    assert "-md" in flags and "draft-simple" in flags


def tiny_gguf(path, numbers: dict) -> None:
    """Just a GGUF header with whole-number metadata: enough for the metadata reader."""
    import struct
    path.parent.mkdir(parents=True, exist_ok=True)
    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(numbers))
    for key, value in numbers.items():
        out += struct.pack("<Q", len(key)) + key.encode() + struct.pack("<II", 4, value)
    path.write_bytes(out)


def test_download_list_leaves_out_speed_up_add_ons(monkeypatch):
    tree = [{"type": "file", "path": "MTP/mtp-Qwen4-35B-A3B-Q4_K.gguf", "size": 1_570_000_000},
            {"type": "file", "path": "MTP/mtp-Qwen4-35B-A3B-BF16.gguf", "size": 3_770_000_000},
            {"type": "file", "path": "dspark-Inkling-2-Mini-Q8_0.gguf", "size": 504_000_000},
            {"type": "file", "path": "UD-IQ1_S/Qwen4-35B-A3B-UD-IQ1_S-00001-of-00002.gguf", "size": 9_750_000_000},
            {"type": "file", "path": "UD-IQ1_S/Qwen4-35B-A3B-UD-IQ1_S-00002-of-00002.gguf", "size": 11_520_000_000}]
    serve(monkeypatch, lambda request: httpx.Response(200, json=tree))
    from pathlib import Path
    files = asyncio.run(localai.Downloads(localai.Library(Path("x"))).files("unsloth/Qwen4-35B-A3B-GGUF"))
    assert [f["file"] for f in files] == ["UD-IQ1_S/Qwen4-35B-A3B-UD-IQ1_S-00001-of-00002.gguf"]
    assert files[0]["size"] == 21_270_000_000, "both parts of a split model count"
    assert localai.is_drafter_file("dspark-Inkling-2-Mini-Q8_0.gguf") and not localai.is_drafter_file("Inkling-2-Mini-Uncensored-AD-IQ3_S.gguf")


def test_models_with_their_own_guesser(tmp_path):
    own, plain = tmp_path / "own.gguf", tmp_path / "plain.gguf"
    tiny_gguf(own, {"qwen35.block_count": 33, "qwen35.nextn_predict_layers": 1, "qwen35.full_attention_interval": 4})
    tiny_gguf(plain, {"qwen2.block_count": 28})
    assert localai.has_built_in_guesser(str(own)) and not localai.has_built_in_guesser(str(plain))
    assert localai.sampling_for(str(own))["top_k"] == 20 and localai.sampling_for(str(own))["repeat_penalty"] == 1.0
    assert localai.sampling_for(str(plain)) == {}, "other families keep the runner's defaults"
    assert localai.speed_flags(None, "on", True) == ["--spec-type", "draft-mtp"]
    assert localai.speed_flags(None, "off", True) == [], "off stays off"
    assert "draft-simple" in localai.speed_flags({"path": "mini.gguf"}, "on", True), "a chosen mini model still wins"
    assert localai.speed_flags(None, "on") == ["--spec-type", "ngram-mod"], "other models keep the repeat guesser"


def test_provider_says_when_there_is_no_model(home):
    runner = localai.Runner(home / "app", localai.Runtime(home / "app"), localai.Library(home / "app"))
    provider = LocalProvider("local", {"base_url": "http://x/v1", "model": ""})
    LocalProvider.runner, saved = runner, LocalProvider.runner
    try:
        assert provider.available() == (False, "no model downloaded yet")
    finally:
        LocalProvider.runner = saved


def test_pictures_stay_out_of_the_prompt():
    state = {"app": {"comps": [{"props": {"src": "data:image/jpeg;base64," + "A" * 5000, "text": "hello"}}]}, "short": "data:x"}
    slim = state_for_prompt(state)
    assert slim["app"]["comps"][0]["props"] == {"src": PICTURE_NOTE, "text": "hello"} and slim["short"] == "data:x"
    assert state["app"]["comps"][0]["props"]["src"].startswith("data:"), "the real state isn't touched"


def test_broadcast_encodes_once_and_filters():
    class Socket:
        def __init__(self):
            self.got = []

        async def send_text(self, text):
            self.got.append(text)

    async def go():
        hub = Hub()
        host, user = Socket(), Socket()
        hub._clients, hub._send_locks = {"a": host, "b": user}, {"a": asyncio.Lock(), "b": asyncio.Lock()}
        hub._actors = {"b": "someone"}
        await hub.broadcast({"type": "chat", "text": "é"})
        await hub.broadcast({"type": "chat", "actor_id": "someone"})
        return host, user
    host, user = asyncio.run(go())
    assert len(host.got) == 2 and len(user.got) == 1 and "é" in host.got[0]


def test_stream_still_stops_exactly_at_the_limit_when_throttled():
    from app.gateway.base import ReplyLimitReached
    sent = []

    async def send(m):
        sent.append(m["text"])

    async def go():
        stream = ReplyStream(send, limit=5, every=60)  # would otherwise send only the first word
        for word in ["word "] * 20:
            await stream.feed(word)
    with pytest.raises(ReplyLimitReached) as e:
        asyncio.run(go())
    assert len(e.value.text) == 20


@pytest.mark.parametrize("origin,allowed", [(None, True), ("http://localhost:8000", True), ("http://127.0.0.1:5173", True),
                                            ("https://evil.example", False), ("http://localhost.evil.example", False)])
def test_other_websites_cannot_talk_to_this_server(origin, allowed):
    calls, sent = [], []

    async def inner(scope, receive, send):
        calls.append(scope["type"])

    async def send(message):
        sent.append(message)

    headers = [(b"origin", origin.encode())] if origin else []
    for kind in ("http", "websocket"):
        asyncio.run(SameMachineOnly(inner)({"type": kind, "headers": headers}, None, send))
    assert bool(calls) is allowed
    assert all(m.get("status") == 403 or m.get("code") == 4403 or m.get("type") == "http.response.body" for m in sent)
