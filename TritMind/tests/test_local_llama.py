"""TritMind's own model (brains.local_llama), with a stand-in for llama-server: no graphics card or model file needed."""
import json
import os
import subprocess
import sys
import textwrap
import time

import pytest

from tritmind.brains.base import BrainError, Message, ToolSpec
from tritmind.brains.local_llama import (PREFERRED_MODELS, THINKING_BUDGET, LlamaServer, LocalLlamaBrain, ensure_runtime,
                                         find_model, find_runtime_source)
from tritmind.mcp_server import NO_BRAIN, NoBrain, TritMindMCP, load_settings, make_brain

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_llama_server.py")
NOTE = ToolSpec("add_note", "Add a note.", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]})


def make(tmp_path, monkeypatch, **kwargs):
    record = tmp_path / "argv.json"
    monkeypatch.setenv("FAKE_LLAMA_RECORD", str(record))
    model = tmp_path / "TwIL-LM3-Q4_K_M.gguf"
    model.write_bytes(b"GGUF")
    server = LlamaServer([sys.executable, FAKE], model, str(tmp_path / "data"), start_seconds=20, **kwargs)
    return server, LocalLlamaBrain(server), record


def alive_pid(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes

    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    k32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
    k32.CloseHandle(ctypes.c_void_p(handle))
    return code.value == 259  # STILL_ACTIVE


def test_starts_on_first_message_reuses_it_and_uses_its_key(tmp_path, monkeypatch):
    server, brain, record = make(tmp_path, monkeypatch)
    try:
        assert not server.alive() and server.starts == 0  # nothing runs until a message needs it
        first = brain.chat([Message.user("hi")])
        second = brain.chat([Message.user("hi again")])
        assert first.text.startswith("fake answer from") and first.text == second.text  # same process both times
        assert server.starts == 1 and server.alive()
        argv = json.loads(record.read_text())["argv"]
        for want in (["--host", "127.0.0.1"], ["--api-key", server.key], ["-m", str(server.model)], ["--alias", "tritmind"],
                     ["--reasoning-budget", str(THINKING_BUDGET)], ["--fit", "on"], ["-np", "1"]):
            i = argv.index(want[0])
            assert argv[i:i + 2] == want, (want, argv)
        assert "--no-webui" in argv and "--jinja" in argv
        # The key matters: a request without it is refused (the brain always sends it).
        bad = LocalLlamaBrain(server)
        bad.api_key = "wrong"
        with pytest.raises(BrainError, match="401"):
            bad.chat([Message.user("hi")])
    finally:
        server.close()
    assert not server.alive()


def test_tool_calls_come_back(tmp_path, monkeypatch):
    server, brain, _ = make(tmp_path, monkeypatch)
    try:
        reply = brain.chat([Message.user("add a note")], tools=[NOTE])
        assert [(c.name, c.arguments) for c in reply.tool_calls] == [("add_note", {"text": "hi"})]
    finally:
        server.close()


def test_unloads_when_idle_and_starts_again(tmp_path, monkeypatch):
    server, brain, _ = make(tmp_path, monkeypatch, idle_minutes=0.01)  # 0.6 s
    try:
        brain.chat([Message.user("hi")])
        deadline = time.time() + 10
        while server.alive() and time.time() < deadline:
            time.sleep(0.1)
        assert not server.alive(), "it should unload after being idle"
        brain.chat([Message.user("hi")])
        assert server.starts == 2
    finally:
        server.close()


def test_never_unloaded_in_the_middle_of_an_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LLAMA_DELAY", "2.0")  # each answer takes 2 s, idle limit 0.6 s
    server, brain, _ = make(tmp_path, monkeypatch, idle_minutes=0.01)
    try:
        reply = brain.chat([Message.user("a slow one")])
        assert reply.text.startswith("fake answer") and server.starts == 1
    finally:
        server.close()


def test_restarts_after_a_crash(tmp_path, monkeypatch):
    server, brain, _ = make(tmp_path, monkeypatch)
    try:
        brain.chat([Message.user("hi")])
        server.proc.kill()
        server.proc.wait(10)
        assert brain.chat([Message.user("hi")]).text.startswith("fake answer") and server.starts == 2
    finally:
        server.close()


def test_a_failed_start_says_why(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LLAMA_FAIL", "1")
    server, brain, _ = make(tmp_path, monkeypatch)
    try:
        with pytest.raises(BrainError) as err:
            brain.chat([Message.user("hi")])
        assert "didn't start" in str(err.value) and "out of memory" in str(err.value)
        assert not server.alive()
    finally:
        server.close()


def test_waits_while_the_model_loads(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LLAMA_START", "1.5")  # /health says "loading" for 1.5 s
    server, brain, _ = make(tmp_path, monkeypatch)
    try:
        assert brain.chat([Message.user("hi")]).text.startswith("fake answer")
    finally:
        server.close()


@pytest.mark.skipif(os.name != "nt", reason="the job object is Windows-only")
def test_the_engine_ends_when_tritmind_is_killed(tmp_path):
    """Even if TritMind's process dies without cleaning up, its model doesn't keep holding the graphics card."""
    record = tmp_path / "argv.json"
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    child = textwrap.dedent(f"""
        import os, sys, json
        sys.path.insert(0, {root!r})
        os.environ["FAKE_LLAMA_RECORD"] = {str(record)!r}
        from pathlib import Path
        from tritmind.brains.local_llama import LlamaServer
        model = Path({str(tmp_path / "m.gguf")!r}); model.write_bytes(b"GGUF")
        server = LlamaServer([sys.executable, {FAKE!r}], model, {str(tmp_path / "d")!r})
        with server.in_use():
            print(json.load(open({str(record)!r}))["pid"], flush=True)
        os._exit(0)  # no atexit, no cleanup: like a crash
    """)
    run = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    pid = int(run.stdout.strip().splitlines()[-1])
    deadline = time.time() + 10
    while alive_pid(pid) and time.time() < deadline:
        time.sleep(0.2)
    assert not alive_pid(pid), "the engine outlived TritMind"


def test_finds_the_engine_and_copies_it_once(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    for build in ("b100/cuda", "b12081/cuda", "b12081/cpu", "prism-b99999-x/cuda"):
        (runtime / build).mkdir(parents=True)
        (runtime / build / ("llama-server.exe" if os.name == "nt" else "llama-server")).write_text(build)
    (runtime / "b12081" / "cuda" / "ggml-cuda.dll").write_text("dll")
    source = find_runtime_source(runtime)
    assert source == runtime / "b12081" / "cuda"  # newest stock build, CUDA first; prism builds are skipped
    exe = ensure_runtime(tmp_path / "mine", source)
    assert exe.parent == tmp_path / "mine" / "llama-b12081-cuda" and (exe.parent / "ggml-cuda.dll").is_file()
    stamp = (exe.parent / ".complete").stat().st_mtime_ns
    assert ensure_runtime(tmp_path / "mine", source) == exe and (exe.parent / ".complete").stat().st_mtime_ns == stamp  # not again
    (exe.parent / ".complete").unlink()  # an interrupted copy is redone
    assert ensure_runtime(tmp_path / "mine", source) == exe and (exe.parent / ".complete").is_file()
    assert find_runtime_source(tmp_path / "nowhere") is None
    import tritmind.brains.local_llama as local_llama

    monkeypatch.setattr(local_llama, "find_runtime_source", lambda root=None: None)  # a computer without Shared Canvas's engine
    with pytest.raises(BrainError, match="couldn't find llama.cpp"):
        ensure_runtime(tmp_path / "x")
    assert not (tmp_path / "x").exists()


def test_finds_a_model_in_preference_order(tmp_path):
    a, b = tmp_path / "a" / "deep", tmp_path / "b"
    a.mkdir(parents=True)
    b.mkdir()
    (a / PREFERRED_MODELS[1]).write_bytes(b"x")
    (b / PREFERRED_MODELS[0]).write_bytes(b"x")
    (b / "mmproj-TwIL.gguf").write_bytes(b"x")
    assert find_model(folders=[a, b]) == b / PREFERRED_MODELS[0]
    assert find_model(PREFERRED_MODELS[1], folders=[a, b]) == a / PREFERRED_MODELS[1]
    assert find_model(str(a / PREFERRED_MODELS[1]), folders=[]) == a / PREFERRED_MODELS[1]  # a full path
    assert find_model("missing.gguf", folders=[a, b]) is None and find_model(folders=[tmp_path / "none"]) is None


def test_settings_pick_its_own_model_unless_an_app_server_key_is_set(tmp_path):
    data = tmp_path / "data"
    assert load_settings({"TRITMIND_DATA": str(data)})["brain"] == "local"
    assert load_settings({"TRITMIND_DATA": str(data), "TRITMIND_API_KEY": "sc-x"})["brain"] == "openai"
    assert load_settings({"TRITMIND_DATA": str(data), "TRITMIND_BRAIN": "none"})["brain"] == "none"
    data.mkdir()
    (data / "shared_canvas.json").write_text(json.dumps({"api_key": "sc-saved"}))
    assert load_settings({"TRITMIND_DATA": str(data)})["brain"] == "openai"  # set up with 'Connect to Shared Canvas.bat'
    s = load_settings({"TRITMIND_DATA": str(tmp_path / "d2"), "TRITMIND_LOCAL_MODEL": "x.gguf", "TRITMIND_LOCAL_IDLE_MINUTES": "3"})
    assert s["local_model"] == "x.gguf" and s["local_idle_minutes"] == 3.0


def test_setup_keeps_its_own_model_or_tests_a_pasted_key_on_the_app_server(tmp_path, monkeypatch, capsys):
    import types

    import tritmind.mcp_server as m
    import tritmind.service as service

    monkeypatch.setenv("TRITMIND_DATA", str(tmp_path / "data"))
    for name in ("TRITMIND_BRAIN", "TRITMIND_API_KEY", "TRITMIND_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    restarts = []
    monkeypatch.setattr(service, "install_model_provider", lambda data_dir, shared_canvas=None: (True, "listed with Models"))
    monkeypatch.setattr(service, "restart_service", lambda data_dir, **kw: restarts.append(data_dir) or {"url": "x"})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: None)  # no clipboard in tests
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "")
    assert m.setup() == 0
    out = capsys.readouterr().out
    assert "keeping TritMind's own model" in out and not (tmp_path / "data" / "shared_canvas.json").exists()
    assert len(restarts) == 1  # the service is restarted so the settings take effect

    seen = {}

    def fake_make_brain(settings, log=None):
        seen.update(settings)
        return types.SimpleNamespace(chat=lambda *a, **k: types.SimpleNamespace(text="TritMind is connected.", thinking=""))

    monkeypatch.setattr("getpass.getpass", lambda prompt="": "sc-test")
    monkeypatch.setattr(m, "_probe", lambda base_url, key: (True, "the key works"))
    monkeypatch.setattr(m, "make_brain", fake_make_brain)
    assert m.setup() == 0
    assert seen["brain"] == "openai" and seen["api_key"] == "sc-test"  # the key is tried on the App server, not the local model
    saved = json.loads((tmp_path / "data" / "shared_canvas.json").read_text())
    assert saved["brain"] == "openai" and saved["api_key"] == "sc-test" and len(restarts) == 2


def test_a_missing_model_explains_what_to_do(tmp_path):
    settings = load_settings({"TRITMIND_DATA": str(tmp_path / "data"), "TRITMIND_LOCAL_MODEL": "no-such-model.gguf"})
    brain = make_brain(settings)
    assert isinstance(brain, NoBrain) and "couldn't find its model file" in brain.why and brain.why != NO_BRAIN
    logic = TritMindMCP(settings)
    text, err = logic.call("think", {"question": "2+2?"})
    assert err and "couldn't find its model file" in text
