"""TEST FIXTURE: a stand-in for Google's Colab runtime API and a Colab Jupyter server, on 127.0.0.1.

It speaks the same wire format Shared Canvas uses against colaboratory.googleapis.com (runtimespecs, runtimes,
long-running operations) and against the runtime's Jupyter server (sessions API + kernel channels websocket with the
X-Colab-Runtime-Proxy-Token header). Code sent to a kernel really runs here, including the real sorrel.serve.

Labeled differences from real Colab: the "GPU" is this process's CPU, and the model is a micro Sorrel network with
random weights built in memory (nothing is downloaded or saved), so its text replies are gibberish. A stopwatch
request returns a scripted tool call so tool handling can be checked.
Run: python fake_colab_runtime.py <port>
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sys
import threading
import time
import uuid
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sorrel import serve  # noqa: E402

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8931
app = FastAPI()
STATE = {"gen": 0, "runtime": None, "token": None, "expires": 0.0, "kernels": {}, "sessions": [], "events": [],
         "bootstraps": 0, "loads": [], "chats": 0, "sockets": set()}
TOKEN_LIFETIME = 150  # seconds; Shared Canvas refreshes within 120 s of expiry, so it refreshes often here


def _fixture_load(self, repo_id, revision, variant, token=None, quantize="auto", max_context=None, **kind_fields):
    import torch
    from sorrel.data import starter_corpus
    from sorrel.model import Sorrel, SorrelConfig
    from sorrel.tokenizer import train_tokenizer
    if self.release and self.release["revision"] == revision:
        return {"type": "loaded", "already": True, **self.release, **serve.gpu_info()}
    STATE["loads"].append({"repo": repo_id, "revision": revision, "variant": variant, "had_token": bool(token or serve.os.environ.get("HF_READ_TOKEN")),
                           **({"kind": kind_fields["kind"]} if kind_fields.get("kind") else {})})
    tok = train_tokenizer([d["text"] for d in starter_corpus(200)], 500)
    torch.manual_seed(0)
    self.model = Sorrel(SorrelConfig(name="fixture-micro", vocab_size=tok.vocab_size, d_model=32, n_layers=2, n_heads=4, d_ff=64, max_seq_len=128)).eval()
    self.tok = tok
    self.generation["max_new_tokens"] = 16
    kind = kind_fields.get("kind") or "scratch"
    self.release = {"repo": repo_id, "revision": revision, "variant": variant or "", "kind": kind, "abilities": [],
                    "release_id": f"{variant}@{revision}" if variant else f"{repo_id}@{revision}"}
    self.done.clear()
    return {"type": "loaded", "seconds": 0.1, "precision": "float32 (fixture)", "quantization": "none", "context": 128, **self.release, **serve.gpu_info()}


_real_chat = serve.Server._chat_scratch


def _fixture_chat(self, req, started):
    STATE["chats"] += 1
    STATE.setdefault("requests", []).append({k: req.get(k) for k in ("id", "tools", "messages")})
    user_text = [m.get("content") for m in req.get("messages", []) if m.get("role") == "user"]
    text = " ".join(t if isinstance(t, str) else " ".join(p.get("text", "") for p in t) for t in user_text)[-200:].lower()
    last_role = (req.get("messages") or [{}])[-1].get("role")
    if (self.release or {}).get("kind") == "hf":  # a Hugging Face model sees the app's own tools and writes calls as text
        if "stopwatch" in text and last_role == "user" and req.get("tools"):
            return {"content": '<tool_call>\n{"name": "invoke_action", "arguments": {"name": "add_timer", "args": {"kind": "stopwatch", "start": true}}}\n</tool_call>',
                    "tool_calls": [], "usage": {}}, 0.01
        return {"content": f"<think>fixture reasoning</think>Hello from {self.release['repo']} (fixture).", "tool_calls": [], "usage": {}}, 0.01
    if "stopwatch" in text and not text.strip().startswith(("how", "what", "where")) and last_role == "user":
        return {"content": "", "tool_calls": [{"name": "start_stopwatch", "arguments": {}}], "usage": {}}, 0.01
    return _real_chat(self, req, started)


serve.Server.load = _fixture_load
serve.Server._chat_scratch = _fixture_chat
serve.gpu_info = lambda: {"gpu": "FIXTURE-CPU (not a GPU)", "vram_total_gb": 0, "vram_free_gb": 0}


def _runtime_body():
    rt = STATE["runtime"]
    if not rt:
        return None
    if time.time() > STATE["expires"] - 5:
        STATE["token"], STATE["expires"] = uuid.uuid4().hex, time.time() + TOKEN_LIFETIME
    from datetime import datetime, timezone
    return {**rt, "connectionInfo": {"url": f"http://127.0.0.1:{PORT}/rt/{STATE['gen']}", "token": STATE["token"],
                                     "expireTime": datetime.fromtimestamp(STATE["expires"], timezone.utc).isoformat().replace("+00:00", "Z")}}


@app.post("/token")
async def token(request: Request):
    form = dict(await request.form())
    if form.get("grant_type") != "refresh_token" or form.get("refresh_token") != "fixture-refresh":
        raise HTTPException(400, "invalid_grant")
    return {"access_token": "fixture-access-" + uuid.uuid4().hex[:6], "expires_in": 3600}


def _auth(request: Request):
    if not request.headers.get("authorization", "").startswith("Bearer fixture-access-"):
        raise HTTPException(401)


@app.get("/v1beta/runtimespecs")
async def specs(request: Request):
    _auth(request)
    return {"runtimeSpecs": [{"key": {"variant": "VARIANT_CPU", "accelerator": "NONE", "shape": "SHAPE_STANDARD"}, "eligible": True},
                             {"key": {"variant": "VARIANT_GPU", "accelerator": "T4", "shape": "SHAPE_STANDARD"}, "eligible": True},
                             {"key": {"variant": "VARIANT_GPU", "accelerator": "A100", "shape": "SHAPE_STANDARD"}, "eligible": False}]}


@app.get("/v1beta/runtimes")
async def list_runtimes(request: Request):
    _auth(request)
    return {"runtimes": [{"name": STATE["runtime"]["name"]}] if STATE["runtime"] else []}


@app.post("/v1beta/runtimes")
async def create(request: Request, runtimeId: str = "rt", requestId: str = ""):
    _auth(request)
    body = await request.json()
    STATE["gen"] += 1
    STATE["runtime"] = {"name": f"runtimes/{runtimeId}", "runtimeSpec": body["runtimeSpec"]}
    STATE["expires"] = 0
    STATE["events"].append("create")
    return {"name": f"operations/op-{STATE['gen']}", "done": False}


@app.get("/v1/operations/{op}:wait")
async def wait(op: str, request: Request):
    _auth(request)
    return {"name": f"operations/{op}", "done": True, "response": _runtime_body()}


@app.get("/v1beta/runtimes/{rid}")
async def get_runtime(rid: str, request: Request):
    _auth(request)
    body = _runtime_body()
    if not body or body["name"] != f"runtimes/{rid}":
        raise HTTPException(404, detail={"error": {"status": "NOT_FOUND", "message": "runtime not found"}})
    return body


@app.delete("/v1beta/runtimes/{rid}")
async def delete(rid: str, request: Request):
    _auth(request)
    await _kill()
    return {"name": "operations/del", "done": True}


async def _kill():
    STATE["runtime"], STATE["kernels"], STATE["sessions"] = None, {}, []
    STATE["events"].append("killed")
    for ws in list(STATE["sockets"]):
        with contextlib.suppress(Exception):
            await ws.close()


@app.post("/test/kill")
async def kill():
    await _kill()
    return {"ok": True}


@app.get("/test/state")
async def state():
    return {k: v for k, v in STATE.items() if k not in ("kernels", "sockets", "token")}


def _proxy(request_headers, gen: int):
    if not STATE["runtime"] or gen != STATE["gen"]:
        raise HTTPException(404)
    if request_headers.get("x-colab-runtime-proxy-token") != STATE["token"]:
        raise HTTPException(401)


@app.get("/rt/{gen}/api/sessions")
async def sessions(gen: int, request: Request):
    _proxy(request.headers, gen)
    return STATE["sessions"]


@app.post("/rt/{gen}/api/sessions")
async def new_session(gen: int, request: Request):
    _proxy(request.headers, gen)
    body = await request.json()
    kid = uuid.uuid4().hex
    STATE["kernels"][kid] = {"ns": {"__name__": "__main__"}}
    s = {"id": uuid.uuid4().hex, "path": body["path"], "kernel": {"id": kid, "name": "python3"}}
    STATE["sessions"].append(s)
    return s


@app.post("/rt/{gen}/api/kernels/{kid}/interrupt")
async def interrupt(gen: int, kid: str, request: Request):
    _proxy(request.headers, gen)
    return {}


class _Stream(io.TextIOBase):
    def __init__(self, loop, queue):
        self.loop, self.queue = loop, queue

    def write(self, s):
        if s:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, s)
        return len(s)


_exec_lock = threading.Lock()


def _run(code: str, ns: dict, out: _Stream) -> str | None:
    if code.lstrip().startswith("if globals().get('_SORREL_PKG')"):
        STATE["bootstraps"] += 1
        code = f"import sys\nsys.path.insert(0, {str(ROOT)!r})\nfrom sorrel.serve import sorrel_call\n"
    with _exec_lock:
        saved = sys.stdout
        sys.stdout = out
        try:
            exec(compile(code, "<kernel>", "exec"), ns)
            return None
        except Exception as e:  # reported like a Jupyter error message
            return f"{type(e).__name__}|{e}"
        finally:
            sys.stdout = saved


@app.websocket("/rt/{gen}/api/kernels/{kid}/channels")
async def channels(ws: WebSocket, gen: int, kid: str):
    if not STATE["runtime"] or gen != STATE["gen"] or ws.headers.get("x-colab-runtime-proxy-token") != STATE["token"] or kid not in STATE["kernels"]:
        await ws.close(code=4401)
        return
    await ws.accept()
    STATE["sockets"].add(ws)
    loop = asyncio.get_running_loop()
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            parent = msg["header"]
            q: asyncio.Queue = asyncio.Queue()
            job = loop.run_in_executor(None, _run, msg["content"]["code"], STATE["kernels"][kid]["ns"], _Stream(loop, q))

            async def send(kind, content):
                await ws.send_text(json.dumps({"msg_type": kind, "header": {"msg_type": kind, "msg_id": uuid.uuid4().hex},
                                               "parent_header": parent, "content": content, "channel": "iopub"}))

            await send("status", {"execution_state": "busy"})
            while not job.done() or not q.empty():
                try:
                    text = await asyncio.wait_for(q.get(), 0.05)
                    await send("stream", {"name": "stdout", "text": text})
                except asyncio.TimeoutError:
                    pass
            err = job.result()
            if err:
                name, _, value = err.partition("|")
                await send("error", {"ename": name, "evalue": value, "traceback": []})
            await send("status", {"execution_state": "idle"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        STATE["sockets"].discard(ws)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
