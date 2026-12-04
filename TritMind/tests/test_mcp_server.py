"""TritMind's MCP server: protocol, background jobs, the no-brain mode, and a run through Shared Canvas's real MCP client."""
import importlib.util
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tritmind import Config
from tritmind.agent import TritMind
from tritmind.brains import ScriptedBrain
from tritmind.mcp_server import APP_SERVER_URL, NO_BRAIN, TOOLS, Jobs, NoBrain, StdioServer, TritMindMCP, connector_config, load_settings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARED_CANVAS_CLIENT = os.path.join(os.path.dirname(ROOT), "backend", "app", "mcp_client.py")


def make_logic(tmp_path, brain=None, wait=5.0):
    settings = load_settings({"TRITMIND_DATA": str(tmp_path / "data")})
    settings.update(wait=wait)
    cfg = Config(name="Trit", brain="mock", data_dir=settings["data_dir"], verbose=False, use_council=False)
    agent = TritMind(cfg, brain=brain or ScriptedBrain(default="The answer is 4."), confirm=lambda q: False)
    return TritMindMCP(settings, agent=agent)


def test_protocol_messages(tmp_path):
    server = StdioServer(make_logic(tmp_path))
    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
    assert init["result"]["protocolVersion"] == "2024-11-05" and "tools" in init["result"]["capabilities"]
    assert server.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})["result"]["protocolVersion"] == "2025-06-18"
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    listed = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
    assert [t["name"] for t in listed] == ["watch_video", "learn_topic", "code", "debate", "think", "recall", "learn_from_bug", "feelings", "result"]
    assert all(len(t["description"]) <= 600 and t["inputSchema"]["type"] == "object" for t in listed)
    assert server.handle({"jsonrpc": "2.0", "id": 4, "method": "ping"})["result"] == {}
    assert server.handle({"jsonrpc": "2.0", "id": 5, "method": "nope"})["error"]["code"] == -32601
    called = server.handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "feelings", "arguments": {"message": "thank you!"}}})
    assert "grateful" in called["result"]["content"][0]["text"] and called["result"]["isError"] is False


def test_quick_tools_and_learning_from_a_bug(tmp_path):
    logic = make_logic(tmp_path)
    text, err = logic.call("learn_from_bug", {
        "task": "average of a list", "broken_code": "def avg(x):\n    return sum(x) / len(x)\n",
        "error": "Traceback (most recent call last):\n  File \"main.py\", line 2, in avg\nZeroDivisionError: division by zero",
        "fixed_code": "def avg(x):\n    return sum(x) / len(x) if x else 0\n"})
    assert not err and "Lesson learned" in text
    recalled, err = logic.call("recall", {"query": "average of a list of numbers"})
    assert not err and "LESSONS FROM YOUR PAST BUGS" in recalled
    unknown, err = logic.call("fly", {})
    assert err and "watch_video" in unknown


def test_long_jobs_return_a_job_id_then_a_result(tmp_path):
    logic = make_logic(tmp_path, wait=0.2)
    gate = threading.Event()
    logic._work = lambda name, args: ("slow thing", lambda: (gate.wait(5), "all done!")[1])
    first, err = logic.call("think", {"question": "q"})
    assert not err and "still working" in first and "job_" in first
    job_id = first.split('job_id="')[1].split('"')[0]
    gate.set()
    logic.settings["wait"] = 5
    second, err = logic.call("result", {"job_id": job_id})
    assert not err and second == "all done!"
    again = Jobs(logic.jobs.folder).get(job_id)  # survives a restart: read back from disk
    assert again is not None and again.text == "all done!"
    missing, err = logic.call("result", {"job_id": "job_missing"})
    assert err and "Start the request again" in missing


def test_real_think_job_with_a_scripted_brain(tmp_path):
    logic = make_logic(tmp_path, wait=20)
    text, err = logic.call("think", {"question": "What is 2+2?", "depth": 1})
    assert not err and "The answer is 4." in text and "confidence" in text


def test_without_a_key_the_brain_explains_how_to_connect(tmp_path):
    settings = load_settings({"TRITMIND_DATA": str(tmp_path / "data"), "TRITMIND_BRAIN": "openai"})  # the App server way
    assert settings["base_url"] == APP_SERVER_URL and not settings["api_key"]
    logic = TritMindMCP(settings)
    assert isinstance(logic.agent.brain, NoBrain)
    text, err = logic.call("watch_video", {"source": "https://youtu.be/dQw4w9WgXcQ"})
    assert err and text == NO_BRAIN
    assert not logic.call("feelings", {})[1] and not logic.call("recall", {"query": "x"})[1]
    learned, err = logic.call("learn_from_bug", {"broken_code": "print(x)", "error": "NameError: name 'x' is not defined", "fixed_code": "x = 1\nprint(x)"})
    assert not err and "Lesson learned" in learned  # built-in lesson templates need no brain


def test_settings_file_and_environment(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "shared_canvas.json").write_text(json.dumps({"api_key": "sc-from-file", "model": "shared-canvas"}))
    s = load_settings({"TRITMIND_DATA": str(data), "TRITMIND_WAIT": "500", "TRITMIND_VISION": "yes"})
    assert s["api_key"] == "sc-from-file" and s["wait"] == 55.0 and s["vision"] is True
    cfg = connector_config()["mcpServers"]["TritMind"]
    assert cfg["args"][0].endswith("shared_canvas_mcp.py") and os.path.exists(cfg["args"][0])


# --------------------------------------------------------------------------- a stand-in for Shared Canvas's App server
class FakeAppServer:
    """Behaves like Shared Canvas's App server: a key, model "shared-canvas", text only, 2 requests at a time."""

    def __init__(self, key="sc-test"):
        self.requests, self.running, self.peak = [], 0, 0
        lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.headers.get("Authorization") != f"Bearer {key}":
                    return self.reply(401, {"error": {"message": "That key isn't right."}})
                self.reply(200, {"object": "list", "data": [{"id": "shared-canvas"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.headers.get("Authorization") != f"Bearer {key}":
                    return self.reply(401, {"error": {"message": "That key isn't right."}})
                if any(isinstance(m.get("content"), list) for m in body["messages"]):
                    return self.reply(400, {"error": {"message": "This server only takes text."}})
                with lock:
                    if outer.running >= 2:
                        return self.reply(429, {"error": {"message": "Too many requests: 2 at a time"}})
                    outer.running += 1
                    outer.peak = max(outer.peak, outer.running)
                try:
                    outer.requests.append(body)
                    time.sleep(0.05)
                    prompt = body["messages"][-1]["content"]
                    text = "TritMind is connected." if "connected" in prompt else "The answer is 4."
                    self.reply(200, {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                                     "usage": {"completion_tokens": 5}})
                finally:
                    with lock:
                        outer.running -= 1

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self):
        self.httpd.shutdown()


@pytest.mark.skipif(not os.path.exists(SHARED_CANVAS_CLIENT), reason="Shared Canvas isn't installed next to TritMind")
def test_through_shared_canvas_real_mcp_client(tmp_path):
    spec = importlib.util.spec_from_file_location("shared_canvas_mcp_client", SHARED_CANVAS_CLIENT)
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    import socket

    with socket.socket() as probe:  # a free port for this test's TritMind service
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {"TRITMIND_DATA": str(tmp_path / "data"), "TRITMIND_BASE_URL": "", "TRITMIND_API_KEY": "sc-test", "TRITMIND_WAIT": "40",
           "TRITMIND_SERVICE_PORT": str(port)}
    app = FakeAppServer()
    env["TRITMIND_BASE_URL"] = app.url
    old_env = {k: os.environ.get(k) for k in env}
    os.environ.update(env)  # the connector starts the service, which inherits these
    try:
        server = client.MCPServer({
            "name": "TritMind", "command": sys.executable, "args": [os.path.join(ROOT, "shared_canvas_mcp.py")], "env": env,
        })
        server.start()
        try:
            assert [t["name"] for t in server.tools] == [t["name"] for t in TOOLS]
            feelings = server.call("feelings", {"message": "hi, you're awesome"})
            assert "happy" in feelings or "proud" in feelings
            answer = server.call("think", {"question": "What is 2+2?", "depth": 1})
            assert "The answer is 4." in answer
            lesson = server.call("learn_from_bug", {"task": "greeting", "broken_code": "print(nmae)",
                                                     "error": "NameError: name 'nmae' is not defined", "fixed_code": "name = 'a'\nprint(name)"})
            assert "Lesson learned" in lesson
            assert "LESSONS" in server.call("recall", {"query": "print a greeting name"})
            with pytest.raises(RuntimeError):
                server.call("fly", {})  # unknown tool -> isError -> Shared Canvas raises
        finally:
            server.stop()
        from tritmind.service import call_service, is_running, service_info

        info = service_info(str(tmp_path / "data"))
        assert is_running(info)  # the connector started the one TritMind service and forwarded every call to it
        call_service(info, "/api/shutdown", {})
    finally:
        app.close()
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    assert app.requests and all(r["model"] == "shared-canvas" for r in app.requests)
    assert all("chat_template_kwargs" in r for r in app.requests)  # the thinking switch is always sent...
    quick = [r for r in app.requests if r["chat_template_kwargs"]["enable_thinking"] is False]
    assert quick and all("reasoning_budget_tokens" not in r for r in quick)  # ...and a budget only when thinking is on
    assert all(r["reasoning_budget_tokens"] == 1536 for r in app.requests if r["chat_template_kwargs"]["enable_thinking"])
    assert app.peak <= 2
    assert os.path.exists(tmp_path / "data" / "tritmind-mcp.log") and os.path.exists(tmp_path / "data" / "tritmind-service.log")
