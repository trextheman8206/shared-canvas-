"""The first-run welcome: its model list, and getting the model runner only when someone asks for it."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import localai  # noqa: E402
from app.notebook_studio import TEXT_DOWNLOADS  # noqa: E402


class FakeRuntime:
    def __init__(self, exe=None):
        self.exe = exe
        self.state = {"installing": False, "done": 0, "total": 0, "error": None}
        self.installs = 0

    def build(self):
        return "cuda" if self.exe else None

    async def install(self, report):
        self.installs += 1
        self.state.update(installing=True)
        await report({"stage": "runtime", **self.state})
        self.state.update(installing=False, done=10, total=10)
        await report({"stage": "runtime", **self.state})


def _client(runtime, isolated=False):
    told = []

    async def notify(update):
        told.append(update)
    runner = SimpleNamespace(isolated=isolated, notify=notify)
    app = FastAPI()
    app.include_router(localai.build_router(SimpleNamespace(runner=runner, downloads=None, runtime=runtime, lend=None)))
    return TestClient(app), told


def test_the_runner_downloads_only_when_asked_and_reports_progress():
    runtime = FakeRuntime()
    client, told = _client(runtime)
    assert client.post("/api/local/runtime").json() == {"installing": True}
    for _ in range(50):  # the install runs in the background
        if runtime.installs and told and not told[-1]["installing"]:
            break
        asyncio.run(asyncio.sleep(0.01))
    assert runtime.installs == 1
    assert told[-1] == {"stage": "runtime", "installing": False, "done": 10, "total": 10, "error": None}


def test_an_installed_runner_is_not_downloaded_again():
    runtime = FakeRuntime(exe=Path("runtime/cuda/llama-server.exe"))
    client, _ = _client(runtime)
    assert client.post("/api/local/runtime").json() == {"installed": True, "build": "cuda"}
    assert runtime.installs == 0


def test_local_isolation_never_downloads_it():
    runtime = FakeRuntime()
    client, _ = _client(runtime, isolated=True)
    assert client.post("/api/local/runtime").status_code == 409
    assert runtime.installs == 0


def test_the_starter_models_are_the_notebook_studio_list():
    """main.py's /api/local/starters hands these to the welcome: each needs what the page shows and downloads."""
    for d in TEXT_DOWNLOADS:
        assert {"id", "name", "size", "detail", "repo", "file"} <= set(d)
        assert d["file"].endswith(".gguf") and d["size"] > 0
