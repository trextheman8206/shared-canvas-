"""A stand-in for llama.cpp's llama-server, for tests: same command-line flags, /health and /v1/chat/completions.

Environment: FAKE_LLAMA_RECORD (file to write the command line to), FAKE_LLAMA_FAIL (exit at once with an error),
FAKE_LLAMA_DELAY (seconds before each answer), FAKE_LLAMA_START (seconds before /health answers).
"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

argv = sys.argv[1:]


def flag(name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


if os.environ.get("FAKE_LLAMA_RECORD"):
    with open(os.environ["FAKE_LLAMA_RECORD"], "w", encoding="utf-8") as fh:
        json.dump({"argv": argv, "pid": os.getpid()}, fh)
if os.environ.get("FAKE_LLAMA_FAIL"):
    print("ggml_cuda_init: failed to allocate 3000 MiB on device 0: out of memory", flush=True)
    sys.exit(1)
KEY = flag("--api-key")
READY_AT = time.time() + float(os.environ.get("FAKE_LLAMA_START") or 0)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200 if time.time() >= READY_AT else 503, {"status": "ok" if time.time() >= READY_AT else "loading"})
        self._send(404, {"error": "no route"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._send(401, {"error": {"message": "Invalid API Key"}})
        time.sleep(float(os.environ.get("FAKE_LLAMA_DELAY") or 0))
        if body.get("tools"):
            msg = {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": body["tools"][0]["function"]["name"], "arguments": json.dumps({"text": "hi"})}}]}
            finish = "tool_calls"
        else:
            msg, finish = {"role": "assistant", "content": f"fake answer from {os.getpid()}"}, "stop"
        self._send(200, {"choices": [{"message": msg, "finish_reason": finish}], "usage": {"completion_tokens": 3}})


if __name__ == "__main__":
    print(f"main: server is listening on http://127.0.0.1:{flag('--port')}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", int(flag("--port"))), Handler).serve_forever()
