"""Zero-desktop-weights check for the Google Colab provider.

Run with Shared Canvas's own Python (no PyTorch, no ML install):
  backend\\.venv\\Scripts\\python.exe Sorrel\\scripts\\measure_desktop_weights.py            # stand-in runtime (fixture)
  backend\\.venv\\Scripts\\python.exe Sorrel\\scripts\\measure_desktop_weights.py --live     # your real Colab + Hub

It uses a clean, temporary Shared Canvas profile; snapshots app-managed files, temp folders and Hugging Face caches;
blocks every desktop Hub download (in-process and via the request guard); then connects, chats twice, ends the
runtime, reconnects and chats again. It reports weight-file bytes separately from ordinary app data.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # Shared Canvas
WEIGHT_EXT = {".safetensors", ".bin", ".pt", ".pth", ".gguf", ".ckpt", ".onnx", ".h5", ".msgpack", ".npz"}


def scan(paths: list[Path]) -> dict:
    files = {}
    for root in paths:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            try:
                if p.is_file():
                    files[str(p)] = p.stat().st_size
            except OSError:
                pass
    return files


def diff(before: dict, after: dict) -> dict:
    new = {k: v for k, v in after.items() if k not in before or after[k] != before[k]}
    weights = {k: v for k, v in new.items() if Path(k).suffix.lower() in WEIGHT_EXT}
    return {"changed_files": len(new), "changed_bytes": sum(new.values()), "weight_files": sorted(weights),
            "weight_bytes": sum(weights.values())}


def block_hub_downloads() -> None:
    os.environ["HF_HUB_OFFLINE"] = "1"
    try:
        import huggingface_hub
        import huggingface_hub.file_download as fd

        def refuse(*_a, **_k):
            raise RuntimeError("desktop Hub download blocked by measure_desktop_weights.py")
        for mod in (huggingface_hub, fd):
            for name in ("hf_hub_download", "snapshot_download"):
                if hasattr(mod, name):
                    setattr(mod, name, refuse)
    except ImportError:
        pass


async def run(live: bool, profile: Path) -> dict:
    sys.path.insert(0, str(ROOT / "backend"))
    os.environ["CW_LOCALAI_DIR"] = str(profile)
    from app import colab
    from app.gateway import colab as provider_mod
    stand_in = None
    if not live:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        py = ROOT / "TritMind" / ".venv" / "Scripts" / "python.exe"
        stand_in = subprocess.Popen([str(py), str(ROOT / "Sorrel" / "tests" / "fake_colab_runtime.py"), str(port)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = f"http://127.0.0.1:{port}"
        colab.API, colab.TOKEN_URL, colab.API_HOSTS = base, base + "/token", {"127.0.0.1"}
        import httpx
        for _ in range(200):
            try:
                httpx.get(base + "/test/state", timeout=1)
                break
            except httpx.HTTPError:
                time.sleep(0.1)
    s = colab.ColabSession(profile)
    if live:
        real = colab.ColabSession()  # copy only your encrypted Colab credentials + release IDs into the clean profile
        s.creds.save(**real.creds.load())
        for r in real.releases.data["releases"]:
            s.releases.add(r)
        if real.releases.active:
            s.releases.use(real.releases.active["id"])
    else:
        s.creds.save(client={"client_id": "fixture.apps.googleusercontent.com", "client_secret": "x"}, refresh="fixture-refresh",
                     hf_read="hf_fixturereadtokenfixturereadtoken")
        s.releases.add({"repo": "me/sorrel", "revision": "0" * 40, "variant": "sorrel-tiny-scratch", "label": "Sorrel Tiny"})
    colab.SESSION = s
    p = provider_mod.ColabProvider("colab", {"model": ""})
    replies = []
    try:
        await s.connect()
        for text in ("hi", "Turn these notes into a checklist: buy batteries, call the vet"):
            r = await p.chat_completion([{"role": "user", "content": text}], [])
            replies.append({"text": text, "reply": r.content[:200], "latency": s.latency[-1]})
        await s.stop_runtime()
        await s.connect()
        r = await p.chat_completion([{"role": "user", "content": "hello again"}], [])
        replies.append({"text": "hello again (after reconnect)", "reply": r.content[:200], "latency": s.latency[-1]})
        return {"mode": "live Colab" if live else "stand-in runtime (fixture)", "gpu": s.gpu, "release": s.loaded,
                "replies": replies, "blocked_desktop_requests": colab.GUARD.blocked}
    finally:
        if live:
            await s.stop_runtime()
        if stand_in:
            stand_in.kill()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    args = ap.parse_args()
    profile = Path(tempfile.mkdtemp(prefix="sc-colab-clean-profile-"))
    home = Path.home()
    watch = [profile, Path(tempfile.gettempdir()), home / ".cache" / "huggingface", ROOT / "backend" / "data",
             ROOT / "backend" / "model-cache", ROOT / "model-cache", home / "SharedCanvasData"]
    if os.environ.get("HF_HOME"):
        watch.append(Path(os.environ["HF_HOME"]))
    before = scan(watch)
    block_hub_downloads()
    result = asyncio.run(run(args.live, profile))
    after = scan(watch)
    d = diff(before, after)
    app_bytes = sum(v for k, v in after.items() if k.startswith(str(profile)))
    report = {**result, "watched": [str(w) for w in watch], "measured_local_weight_bytes": d["weight_bytes"],
              "new_weight_files": d["weight_files"], "ordinary_app_data_bytes_in_clean_profile": app_bytes,
              "other_changed_files_during_run": d["changed_files"]}
    print(json.dumps(report, indent=1, default=str))
    shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    main()
