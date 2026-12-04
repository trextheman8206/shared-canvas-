from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import re
import multiprocessing as mp
import os
import secrets
import subprocess
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from websockets.asyncio.client import connect as connect_websocket

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse, Response, JSONResponse
from starlette.background import BackgroundTask
from starlette.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from backend.inference_worker import worker_main
from backend.accounts import AccountAccessError, AccountStore, Principal, estimate_tokens
from backend.firewall import Firewall, FirewallLayer
from backend.devices import DeviceBook, build_router as build_devices_router
from backend.metrics import TokenMeter, psutil, system_snapshot
from backend.safety import Security
from backend.voice_worker import voice_worker_main

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None
if load_dotenv:
    load_dotenv()

CONTROL_TOKEN = os.getenv("CONTROL_TOKEN", "")
MESH_NODE_TOKEN = os.getenv("MESH_NODE_TOKEN", "")
ALLOWED_MODELS = [m.strip() for m in os.getenv("HF_ALLOWED_MODELS", "Qwen/Qwen2.5-1.5B-Instruct").split(",") if m.strip()]
CACHE_DIR = str(Path(os.getenv("HF_CACHE_DIR", "./model-cache")).resolve())
ALLOWED_PACKAGES = {p.strip() for p in os.getenv("ANDROID_ALLOWED_PACKAGES", "").split(",") if p.strip()}
MAX_NEW_TOKENS = min(max(int(os.getenv("MAX_NEW_TOKENS", "1024")), 1), 2048)
TELEMETRY_INTERVAL = min(max(float(os.getenv("TELEMETRY_INTERVAL_SECONDS", "1")), 0.25), 10)
CANVAS_API_BASE = os.getenv("CANVAS_API_BASE_URL", f"http://127.0.0.1:{os.getenv('CW_PORT', '8000')}").rstrip("/")
SESSION_COOKIE = "agent_session"
LOGIN_MAX_FAILURES = 8
LOGIN_LOCKOUT_SECONDS = 600
login_failures: dict[str, list[float]] = {}
SIGNUP_MAX_PER_HOUR = 10
signups: dict[str, list[float]] = {}

security = Security(CONTROL_TOKEN)
accounts = AccountStore(Path(os.getenv("CW_ACCOUNTS_FILE") or Path(__file__).resolve().parent.parent / "data" / "users.sqlite3"))
token_meter = TokenMeter()
user_websockets: dict[str, set[WebSocket]] = {}
user_token_meters: dict[str, TokenMeter] = {}
websocket_subject: dict[WebSocket, str] = {}
active_canvas_turns: dict[str, dict[str, Any]] = {}  # one running request per person; "host" for the host
active_canvas_turn_lock = asyncio.Lock()
voice_uses: dict[str, list[float]] = {}
VOICE_PER_MINUTE = 12
PHONE_HOST = "62ab20158dc44815e9f5b0dca0ac9947"  # the same on the canvas server: backend/app/chats.py
USER_MESSAGES = {"chat", "cancel", "plan_response", "plan_edit", "question_response", "load_tool", "tool_ready", "tool_event", "human_patch", "action_patch",
                 "focus", "action_result"}
USAGE_COMMANDS = ("/usage", "/cost", "/status")
USER_EVENTS = {"open_link", "chat_ack", "save_status", "chat_delta", "bugs", "chat", "agent_status", "gateway", "thinking", "telemetry", "tool_loaded", "sync", "patch", "locks",
               "invoke_action", "tools", "plan_request", "plan_resolved", "question_request", "question_resolved", "chats", "assets", "prefs", "task_plan", "tokens_live", "commands_changed", "open_section"}


class Hub:
    def __init__(self) -> None:
        self.telemetry: set[WebSocket] = set()
        self.chat: set[WebSocket] = set()
        self.mobile: dict[str, WebSocket] = {}
        self.mesh: dict[str, tuple[WebSocket, dict[str, Any]]] = {}
        self.mesh_tasks: dict[str, asyncio.Future] = {}
        self.lock = asyncio.Lock()

    async def add(self, role: str, ws: WebSocket, subject: str | None = None) -> None:
        await ws.accept()
        async with self.lock:
            if role == "telemetry":
                self.telemetry.add(ws)
            elif role == "chat":
                self.chat.add(ws)
            elif role == "mobile" and subject:
                self.mobile[subject] = ws

    async def remove(self, role: str, ws: WebSocket, subject: str | None = None) -> None:
        async with self.lock:
            if role == "telemetry":
                self.telemetry.discard(ws)
            elif role == "chat":
                self.chat.discard(ws)
            elif role == "mobile" and subject and self.mobile.get(subject) is ws:
                self.mobile.pop(subject, None)

    async def send_mobile(self, device_id: str, value: dict[str, Any]) -> bool:
        ws = self.mobile.get(device_id)
        if not ws:
            return False
        try:
            await ws.send_json(value)
            return True
        except Exception:
            self.mobile.pop(device_id, None)
            return False

    async def broadcast(self, clients: set[WebSocket], value: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for ws in tuple(clients):
            try:
                await ws.send_json(value)
            except Exception:
                stale.append(ws)
        for ws in stale:
            clients.discard(ws)


hub = Hub()


class ToolProcessRegistry:
    """Tracks only subprocesses explicitly created by a gated tool adapter."""

    def __init__(self) -> None:
        self._processes: set[subprocess.Popen] = set()
        self._lock = asyncio.Lock()

    async def register(self, process: subprocess.Popen) -> None:
        async with self._lock:
            self._processes.add(process)

    async def discard(self, process: subprocess.Popen) -> None:
        async with self._lock:
            self._processes.discard(process)

    async def kill_all(self) -> int:
        async with self._lock:
            processes = list(self._processes)
            self._processes.clear()
        async def terminate(process: subprocess.Popen) -> None:
            if process.poll() is not None:
                return
            def kill_sync() -> None:
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=2)
                    else:
                        process.kill()
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
            await asyncio.to_thread(kill_sync)
        await asyncio.gather(*(terminate(process) for process in processes), return_exceptions=True)
        return len(processes)


tool_processes = ToolProcessRegistry()


class InferenceSupervisor:
    def __init__(self) -> None:
        self.ctx = mp.get_context("spawn")
        self.process: mp.Process | None = None
        self.commands: Any = None
        self.events: Any = None
        self.cancel_event: Any = None
        self.model_id: str | None = None
        self.quantization: str | None = None
        self.state: Literal["IDLE", "GENERATING", "CANCELLED"] = "IDLE"
        self.job_id: str | None = None
        self._lock = asyncio.Lock()

    def snapshot(self) -> dict[str, Any]:
        alive = bool(self.process and self.process.is_alive())
        return {"state": self.state, "model_id": self.model_id if alive else None, "quantization": self.quantization if alive else None}

    def _stop_process(self, force: bool = True) -> None:
        if not self.process:
            return
        try:
            if self.cancel_event is not None:
                self.cancel_event.set()
            self.commands.put_nowait({"type": "shutdown"})
            self.process.join(timeout=0.35)
            if force and self.process.is_alive():
                self.process.terminate()
                self.process.join(timeout=0.75)
        except Exception:
            try:
                self.process.terminate()
                self.process.join(timeout=0.75)
            except Exception:
                pass
        self.process = None
        self.commands = None
        self.events = None
        self.cancel_event = None

    def _load_sync(self, model_id: str, quantization: str) -> None:
        self._stop_process(force=True)
        self.model_id = model_id
        self.quantization = quantization
        self.state = "IDLE"
        self.commands = self.ctx.Queue()
        self.events = self.ctx.Queue()
        self.cancel_event = self.ctx.Event()
        self.process = self.ctx.Process(
            target=worker_main,
            args=(model_id, quantization, CACHE_DIR, self.commands, self.events, self.cancel_event),
            name="agent-inference-worker",
            daemon=True,
        )
        self.process.start()
        deadline = time.monotonic() + 1200
        while time.monotonic() < deadline:
            if not self.process.is_alive():
                raise RuntimeError("Inference worker exited while loading the model")
            try:
                event = self.events.get(timeout=0.5)
            except Exception:
                continue
            if event.get("type") == "ready":
                return
            if event.get("type") == "worker_error":
                self._stop_process(force=True)
                raise RuntimeError(event.get("error", "Model worker failed to load"))
        self._stop_process(force=True)
        raise TimeoutError("Timed out waiting for model download/load")

    async def load(self, model_id: str, quantization: str) -> dict[str, Any]:
        async with self._lock:
            if self.state == "GENERATING":
                self.cancel_event.set()
                self._stop_process(force=True)
                self.state = "CANCELLED"
            await asyncio.to_thread(self._load_sync, model_id, quantization)
            return self.snapshot()

    async def generate(self, prompt: str, max_new_tokens: int, temperature: float):
        async with self._lock:
            if not self.process or not self.process.is_alive():
                raise RuntimeError("No model loaded. Choose an allowed model first.")
            if self.state == "GENERATING":
                raise RuntimeError("A generation is already active")
            job_id = str(uuid.uuid4())
            self.job_id = job_id
            self.state = "GENERATING"
            self.cancel_event.clear()
            self.commands.put({"type": "generate", "job_id": job_id, "prompt": prompt, "max_new_tokens": max_new_tokens, "temperature": temperature})

        finished = False
        try:
            while True:
                if self.state == "CANCELLED":
                    finished = True
                    yield {"type": "done", "cancelled": True}
                    return
                try:
                    event = await asyncio.to_thread(self.events.get, True, 0.4)
                except Exception:
                    if self.state == "CANCELLED":
                        finished = True
                        yield {"type": "done", "cancelled": True}
                        return
                    if not self.process or not self.process.is_alive():
                        raise RuntimeError("Inference worker stopped unexpectedly")
                    continue
                if event.get("job_id") != job_id and event.get("type") not in {"worker_error"}:
                    continue
                if event["type"] == "token_count":
                    token_meter.add_count(int(event.get("count", 0)))
                elif event["type"] == "token":
                    token_meter.add(event["text"])
                    yield {"type": "token", "text": event["text"]}
                elif event["type"] == "done":
                    finished = True
                    self.state = "CANCELLED" if event.get("cancelled") else "IDLE"
                    yield {"type": "done", "cancelled": event.get("cancelled", False)}
                    return
                elif event["type"] == "generation_error":
                    self.state = "IDLE"
                    finished = True
                    yield {"type": "error", "error": event.get("error", "generation failed")}
                    return
                elif event["type"] == "worker_error":
                    raise RuntimeError(event.get("error", "worker failed"))
        finally:
            if not finished and self.state == "GENERATING":
                # Disconnecting the client must never leave generation running in the background.
                await self.stop()
            self.job_id = None

    async def stop(self) -> None:
        was_generating = self.state == "GENERATING"
        if was_generating:
            self.state = "CANCELLED"
            await asyncio.to_thread(self._stop_process, True)
        else:
            self.state = "CANCELLED"


supervisor = InferenceSupervisor()


class VoiceSupervisor:
    """Persistent Whisper worker isolated from the API process and cancellable by global STOP."""

    def __init__(self) -> None:
        self.ctx = mp.get_context("spawn")
        self.process: mp.Process | None = None
        self.commands: Any = None
        self.events: Any = None
        self.loaded = False
        self.state: Literal["IDLE", "GENERATING", "CANCELLED"] = "IDLE"
        self.job_id: str | None = None
        self._lock = asyncio.Lock()

    def _start(self) -> None:
        if self.process and self.process.is_alive():
            return
        self.commands = self.ctx.Queue()
        self.events = self.ctx.Queue()
        self.process = self.ctx.Process(
            target=voice_worker_main,
            args=(os.getenv("WHISPER_MODEL", "base"), self.commands, self.events),
            name="agent-whisper-worker",
            daemon=True,
        )
        self.process.start()
        self.loaded = False

    def _stop_sync(self) -> None:
        if self.process and self.process.is_alive():
            try:
                self.commands.put_nowait({"type": "shutdown"})
                self.process.join(timeout=0.15)
                if self.process.is_alive():
                    self.process.terminate()
                    self.process.join(timeout=0.5)
            except Exception:
                try:
                    self.process.terminate()
                    self.process.join(timeout=0.5)
                except Exception:
                    pass
        self.process = None
        self.commands = None
        self.events = None
        self.loaded = False

    async def transcribe(self, path: str) -> str:
        async with self._lock:
            if self.state == "GENERATING":
                raise HTTPException(409, "Voice transcription is already active")
            self._start()
            job_id = str(uuid.uuid4())
            self.job_id = job_id
            self.state = "GENERATING"
            ready = self.loaded
            if ready:
                self.commands.put({"type": "transcribe", "job_id": job_id, "path": path})

        deadline = time.monotonic() + 300
        started = ready
        while time.monotonic() < deadline:
            if self.state == "CANCELLED":
                raise RuntimeError("Voice transcription cancelled")
            try:
                event = await asyncio.to_thread(self.events.get, True, 0.4)
            except Exception:
                if not self.process or not self.process.is_alive():
                    self.state = "IDLE"
                    raise RuntimeError("Whisper worker exited")
                continue
            if event.get("type") == "ready" and not started:
                started = True
                self.loaded = True
                self.commands.put({"type": "transcribe", "job_id": job_id, "path": path})
            elif event.get("type") == "worker_error":
                self.state = "IDLE"
                self.loaded = False
                await asyncio.to_thread(self._stop_sync)
                raise RuntimeError(event.get("error", "Whisper worker failed"))
            elif event.get("type") == "result" and event.get("job_id") == job_id:
                self.state = "IDLE"
                self.job_id = None
                return str(event.get("text", ""))
        self.state = "IDLE"
        await asyncio.to_thread(self._stop_sync)
        raise TimeoutError("Whisper transcription timed out")

    async def stop(self) -> None:
        async with self._lock:
            if self.state == "GENERATING":
                self.state = "CANCELLED"
                await asyncio.to_thread(self._stop_sync)
            else:
                self.state = "CANCELLED"


voice_supervisor = VoiceSupervisor()


class ActionSpec(BaseModel):
    kind: Literal["launch_app", "tap", "scroll", "type_text"]
    package: str | None = None
    x: float | None = Field(default=None, ge=0, le=1)
    y: float | None = Field(default=None, ge=0, le=1)
    direction: Literal["up", "down", "left", "right"] | None = None
    text: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_fields(self):
        if self.kind == "launch_app" and not self.package:
            raise ValueError("launch_app requires package")
        if self.kind == "tap" and (self.x is None or self.y is None):
            raise ValueError("tap requires normalized x and y")
        if self.kind == "scroll" and not self.direction:
            raise ValueError("scroll requires direction")
        if self.kind == "type_text" and self.text is None:
            raise ValueError("type_text requires text")
        return self


class ActionRequest(BaseModel):
    device_id: str = Field(min_length=3, max_length=80)
    action: ActionSpec
    rationale: str = Field(min_length=1, max_length=240)


class ModelSwitch(BaseModel):
    model_id: str
    quantization: Literal["4bit", "8bit"] = "4bit"


class WsTicketRequest(BaseModel):
    role: Literal["telemetry", "chat", "mobile", "canvas"]
    device_id: str | None = Field(default=None, min_length=3, max_length=80)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class PasswordChangeRequest(BaseModel):
    current: str = Field(min_length=1, max_length=128)
    new: str = Field(min_length=1, max_length=128)


class UserModerationRequest(BaseModel):
    action: Literal["quota", "kick", "timeout", "ban", "unban", "claude_on", "claude_off", "claude_limit"]
    amount: int | None = Field(default=None, ge=0, le=100_000_000)


class MeshTask(BaseModel):
    node_id: str
    kind: Literal["inference", "transcribe", "embedding"]
    payload: dict[str, Any]


class ActionGate:
    def __init__(self) -> None:
        self.pending: dict[str, dict[str, Any]] = {}
        self.grants: dict[str, tuple[str, float]] = {}
        self.lock = asyncio.Lock()

    async def create(self, request: ActionRequest) -> dict[str, Any]:
        if request.action.kind == "launch_app" and request.action.package not in ALLOWED_PACKAGES:
            raise HTTPException(400, "This app package is not on ANDROID_ALLOWED_PACKAGES")
        if request.device_id not in hub.mobile:
            raise HTTPException(409, "Target phone is not connected")
        action_id = str(uuid.uuid4())
        item = {
            "action_id": action_id,
            "device_id": request.device_id,
            "action": request.action.model_dump(exclude_none=True),
            "rationale": request.rationale,
            "status": "PENDING",
            "expires_at": time.time() + 60,
        }
        async with self.lock:
            self.pending[action_id] = item
        await hub.send_mobile(request.device_id, {"type": "action_pending", **item})
        return item

    def list_pending(self) -> list[dict[str, Any]]:
        now = time.time()
        return [dict(item) for item in self.pending.values() if item["status"] == "PENDING" and item["expires_at"] >= now]

    async def decide(self, action_id: str, allow: bool, actor_device_id: str | None = None) -> dict[str, Any]:
        async with self.lock:
            item = self.pending.get(action_id)
            if not item or item["status"] != "PENDING" or item["expires_at"] < time.time():
                raise HTTPException(404, "Action is missing, expired, or already decided")
            if actor_device_id and actor_device_id != item["device_id"]:
                raise HTTPException(403, "This action belongs to another phone")
            if not allow:
                item["status"] = "DENIED"
                denied_device = item["device_id"]
                grant = None
            else:
                item["status"] = "APPROVED"
                denied_device = item["device_id"]
                grant = secrets.token_urlsafe(32)
                self.grants[grant] = (action_id, time.time() + 30)
        if not allow:
            await hub.send_mobile(denied_device, {"type": "action_denied", "action_id": action_id})
            return {"status": "DENIED", "action_id": action_id}
        await hub.send_mobile(item["device_id"], {
            "type": "execute_approved_action",
            "action_id": action_id,
            "grant": grant,
            "action": item["action"],
        })
        return {"status": "APPROVED", "action_id": action_id}

    async def consume_result(self, grant: str, action_id: str, result: dict[str, Any]) -> None:
        async with self.lock:
            record = self.grants.pop(grant, None)
            if not record or record[0] != action_id or record[1] < time.time():
                raise HTTPException(403, "Grant is invalid, expired, or already used")
            item = self.pending.get(action_id)
            if item:
                item["status"] = "COMPLETED" if result.get("ok") else "FAILED"
                item["result"] = {"ok": bool(result.get("ok")), "message": str(result.get("message", ""))[:300]}

    async def cancel_all(self) -> None:
        async with self.lock:
            for item in self.pending.values():
                if item["status"] in {"PENDING", "APPROVED"}:
                    item["status"] = "CANCELLED"
            self.grants.clear()
        for device_id in tuple(hub.mobile.keys()):
            await hub.send_mobile(device_id, {"type": "stop", "reason": "Global STOP pressed"})


action_gate = ActionGate()


class MeshCoordinator:
    def __init__(self) -> None:
        self.active: dict[str, str] = {}

    async def send_task(self, node_id: str, kind: str, payload: dict[str, Any], timeout: float = 60) -> dict[str, Any]:
        entry = hub.mesh.get(node_id)
        if not entry:
            raise HTTPException(404, "Mesh node is not connected")
        ws, _ = entry
        task_id = str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        hub.mesh_tasks[task_id] = future
        self.active[task_id] = node_id
        try:
            await ws.send_json({"type": "task", "task_id": task_id, "kind": kind, "payload": payload, "deadline_seconds": timeout})
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            raise HTTPException(504, "Mesh task timed out") from None
        finally:
            hub.mesh_tasks.pop(task_id, None)
            self.active.pop(task_id, None)

    async def cancel_all(self) -> None:
        for task_id, node_id in tuple(self.active.items()):
            entry = hub.mesh.get(node_id)
            if entry:
                try:
                    await entry[0].send_json({"type": "cancel_task", "task_id": task_id})
                except Exception:
                    pass
            future = hub.mesh_tasks.get(task_id)
            if future and not future.done():
                future.set_result({"node_id": node_id, "cancelled": True})


mesh = MeshCoordinator()


@asynccontextmanager
async def lifespan(app: FastAPI):
    Path(CACHE_DIR).mkdir(parents=True, exist_ok=True)
    if psutil:
        psutil.cpu_percent(interval=None)
    telemetry_task = asyncio.create_task(telemetry_loop())
    canvas_monitor_task = asyncio.create_task(canvas_monitor_loop())
    default_model = os.getenv("HF_DEFAULT_MODEL", "").strip()
    if default_model and default_model in ALLOWED_MODELS:
        asyncio.create_task(supervisor.load(default_model, "4bit"))
    yield
    telemetry_task.cancel()
    canvas_monitor_task.cancel()
    await asyncio.gather(telemetry_task, canvas_monitor_task, return_exceptions=True)
    await supervisor.stop()
    await voice_supervisor.stop()


class CompressPages:
    """Pages shrink a lot over Wi-Fi. Not the rest: files and streams are already compact or can't wait."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.gzip = GZipMiddleware(inner, minimum_size=1024, compresslevel=6)

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "")
        compress = scope["type"] == "http" and (path.startswith("/static/") or path in ("/mobile", "/app"))
        await (self.gzip if compress else self.inner)(scope, receive, send)


# No public API docs: this server can be reachable from the internet through a tunnel.
app = FastAPI(title="Agent Control Mesh", version="0.1.0", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
origins = [origin.strip() for origin in os.getenv("UI_ORIGINS", "http://127.0.0.1:8765,http://localhost:8765").split(",") if origin.strip()]
app.add_middleware(CompressPages)
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False, allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])


class OpenToApps:
    """/v1 is for other people's apps, which can be on any website. It only takes its own keys, never a sign-in cookie, so that's safe."""

    def __init__(self, inner) -> None:
        self.inner = inner

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not (scope["path"] == "/v1" or scope["path"].startswith("/v1/")):
            return await self.inner(scope, receive, send)
        extra = [(b"access-control-allow-origin", b"*")]
        if scope["method"] == "OPTIONS":
            await send({"type": "http.response.start", "status": 204, "headers": [*extra, (b"access-control-allow-methods", b"GET, POST, PUT, DELETE, OPTIONS"),
                                                                                  (b"access-control-allow-headers", b"Authorization, Content-Type"), (b"access-control-max-age", b"3600")]})
            return await send({"type": "http.response.body", "body": b""})

        async def with_header(message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)
        # The layer under this one answers by origin, and would add a second header. /v1 isn't compressed, so words arrive as they're made.
        scope = {**scope, "headers": [h for h in scope["headers"] if h[0] != b"origin"]}
        await self.inner(scope, receive, with_header)


app.add_middleware(OpenToApps)
firewall = Firewall(Path(os.getenv("CW_FIREWALL_FILE") or Path(__file__).resolve().parent.parent / "data" / "firewall.json"))
app.add_middleware(FirewallLayer, firewall=firewall)  # the outermost layer: first to see anything


def canvas_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The canvas server turns away anything that hasn't signed in, except its other half."""
    return {**(extra or {}), "X-Internal-Token": os.getenv("CW_INTERNAL_TOKEN", "")}


def request_session_token(request: Request) -> str:
    token = request.cookies.get(SESSION_COOKIE, "")
    if token:
        return token
    supplied = request.headers.get("authorization", "")
    prefix, _, bearer = supplied.partition(" ")
    return bearer if prefix.lower() == "bearer" else ""


async def authenticated(request: Request) -> Principal:
    token = request_session_token(request)
    if security.is_host_session(token):
        return Principal("host")
    try:
        result = accounts.account_for_token(token)
    except AccountAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    if not result:
        raise HTTPException(401, "Sign in to continue")
    return result[0]


async def owner(principal: Principal = Depends(authenticated)) -> None:
    if principal.role != "host":
        raise HTTPException(403, "Only the host can do that")


def set_session_cookie(response: Response, request: Request, token: str, max_age: int) -> None:
    response.set_cookie(SESSION_COOKIE, token, max_age=max_age, httponly=True,
                        secure=request.url.scheme == "https", samesite="lax", path="/")


async def close_user_websockets(user_id: str, reason: str) -> None:
    sockets = tuple(user_websockets.get(user_id, ()))
    for ws in sockets:
        try:
            await ws.send_json({"type": "access_revoked", "reason": reason})
            await ws.close(code=4403, reason=reason[:120])
        except Exception:
            pass


def register_user_websocket(user_id: str, ws: WebSocket) -> None:
    websocket_subject[ws] = user_id
    if user_id != "host":
        user_websockets.setdefault(user_id, set()).add(ws)


def unregister_user_websocket(user_id: str, ws: WebSocket) -> None:
    websocket_subject.pop(ws, None)
    if user_id == "host":
        return
    sockets = user_websockets.get(user_id)
    if sockets:
        sockets.discard(ws)
        if not sockets:
            user_websockets.pop(user_id, None)


def user_meter_fields(user_id: str) -> dict[str, Any]:
    """A user's overview shows the laptop's load, but only that user's own tokens."""
    meter = user_token_meters.setdefault(user_id, TokenMeter())
    return {"tokens_per_second": meter.tokens_per_second(), "last_tokens_per_second": meter.last_speed(),
            "token_history": meter.recent_text()}


def safe_gateway(gateway: Any) -> dict[str, Any]:
    """Model name and kind for a user's phone, without the host's provider and profile details."""
    gateway = gateway if isinstance(gateway, dict) else {}
    selection = gateway.get("selection") or {}
    provider = (gateway.get("providers") or {}).get(selection.get("provider")) or {}
    return {"selection": selection, "providers": {selection.get("provider"): {"kind": provider.get("kind")}}}


async def telemetry_loop() -> None:
    while True:
        try:
            if not hub.telemetry:  # nobody's looking at the overview: nothing to measure for
                await asyncio.sleep(TELEMETRY_INTERVAL)
                continue
            # A sensor that falls back to nvidia-smi must not stall chat and API requests.
            snap = await asyncio.to_thread(system_snapshot, token_meter, supervisor.state, supervisor.model_id)
            snap.update(supervisor.snapshot())
            snap["voice_state"] = voice_supervisor.state
            if snap.get("cpu_temperature_c") is None:
                snap["cpu_temperature_c"] = ((await laptop_stats()).get("cpu") or {}).get("temp_c")
            stale: list[WebSocket] = []
            for ws in tuple(hub.telemetry):
                subject = websocket_subject.get(ws, "host")
                payload = snap
                if subject != "host":
                    payload = {**snap, **user_meter_fields(subject)}
                try:
                    await ws.send_json(payload)
                except Exception:
                    stale.append(ws)
            for ws in stale:
                hub.telemetry.discard(ws)
        except Exception:
            # One unavailable OS/GPU sensor must not silently kill future telemetry updates.
            pass
        await asyncio.sleep(TELEMETRY_INTERVAL)


async def canvas_monitor_loop() -> None:
    """Observe the local Shared Canvas event stream so host overview metrics include desktop chat too."""
    url = CANVAS_API_BASE.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/ws"
    active_actors: dict[str, float] = {}
    while True:
        try:
            async with connect_websocket(url, open_timeout=5, max_size=8 * 1024 * 1024, additional_headers=canvas_headers()) as upstream:
                async for raw in upstream:
                    # Only finished replies and status changes count. Live words arrive many times a second.
                    if '"chat_delta"' in raw[:40] or '"telemetry"' in raw[:40]:
                        continue
                    try:
                        data = json.loads(raw)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if not isinstance(data, dict):
                        continue
                    actor = str(data.get("actor_id") or "host")
                    actor = "host" if actor == PHONE_HOST else actor
                    meter = token_meter if actor == "host" else user_token_meters.setdefault(actor, TokenMeter())
                    if data.get("type") == "agent_status":
                        status = data.get("status")
                        if status != "idle" and actor not in active_actors:
                            active_actors[actor] = time.monotonic()
                            meter.add_count(0)
                        elif status == "idle" and actor in active_actors:
                            active_actors.pop(actor, None)
                    elif data.get("type") == "chat" and data.get("role") == "assistant":
                        text = str(data.get("text", ""))[:40000]
                        if text:
                            tokens = estimate_tokens(text)
                            meter.add(text)
                            start_t = active_actors.pop(actor, None)
                            duration = (time.monotonic() - start_t) if start_t else 1.5
                            meter.record_generation(tokens, duration)
                            if actor != "host":
                                token_meter.add(text)
                                token_meter.record_generation(tokens, duration)
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(2)


class VersionedStatic(StaticFiles):
    """Phone pages ask for /static/mobile.js?v=14, so a browser can keep a file until the version changes."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if scope.get("query_string", b"").startswith(b"v="):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


@app.get("/")
async def home():
    return RedirectResponse("/mobile")


@app.get("/dashboard")
async def dashboard():
    return FileResponse(Path(__file__).parent.parent / "frontend" / "index.html")


@app.get("/mobile")
async def mobile_dashboard():
    # Always rechecked: this page names the file versions, and those are kept by the browser for good. The version is worked
    # out from the files, so a change reaches every phone without anyone having to remember to number it.
    page = (FRONTEND_DIR / "mobile.html").read_text("utf-8")
    page = re.sub(r"(/static/(?:mobile(?:_hub)?\.(?:js|css)|jsqr\.js))\?v=\d+", lambda m: f"{m.group(1)}?v={frontend_build()}", page)
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


FRONTEND_DIR = Path(__file__).parent.parent / "frontend"
_build_cache = (0.0, "")


def frontend_build() -> str:
    global _build_cache
    if time.monotonic() - _build_cache[0] > 5:
        digest = hashlib.sha256()
        for path in sorted(FRONTEND_DIR.glob("mobile*")):
            digest.update(path.read_bytes())
        _build_cache = (time.monotonic(), digest.hexdigest()[:12])
    return _build_cache[1]


@app.get("/api/build")
async def build_id():
    return {"build": frontend_build()}


app.mount("/static", VersionedStatic(directory=Path(__file__).parent.parent / "frontend"), name="static")


@app.get("/api/status")
async def status(principal: Principal = Depends(authenticated)):
    meter = token_meter if principal.role == "host" else user_token_meters.setdefault(principal.user_id, TokenMeter())
    result = system_snapshot(meter, supervisor.state, supervisor.model_id)
    result.update(supervisor.snapshot())
    result["voice_state"] = voice_supervisor.state
    if principal.role == "user":
        account = accounts.get_user(principal.user_id) or {}
        result["account"] = {"role": "user", "user_id": principal.user_id, "username": principal.username,
                             "used_tokens": account.get("used_tokens", 0),
                             "daily_limit": account.get("daily_limit", 0),
                             "remaining_tokens": max(0, account.get("daily_limit", 0) - account.get("used_tokens", 0)),
                             "credits_are_estimated": True}
    else:
        result["account"] = {"role": "host", "username": principal.username}
    return result


def recent(attempts: dict[str, list[float]], client: str, window: float) -> list[float]:
    if len(attempts) > 10_000:
        attempts.clear()
    now = time.monotonic()
    return [at for at in attempts.get(client, ()) if now - at < window]


def visitor(request: Request) -> str:
    return request.client.host if request.client else "unknown"  # the real visitor, also through a tunnel


def start_session(response: Response, request: Request, user_id: str) -> None:
    session, _ = accounts.create_session(user_id)
    set_session_cookie(response, request, session, 30 * 24 * 60 * 60)


@app.post("/api/auth/login")
async def login(body: LoginRequest, request: Request, response: Response):
    client = visitor(request)
    failures = recent(login_failures, client, LOGIN_LOCKOUT_SECONDS)
    if len(failures) >= LOGIN_MAX_FAILURES:
        raise HTTPException(429, "Too many wrong tries; wait a few minutes and try again")
    try:
        account = await asyncio.to_thread(accounts.authenticate, body.username.strip(), body.password)
    except AccountAccessError as exc:
        if "Wrong" in str(exc):
            login_failures[client] = [*failures, time.monotonic()]
            raise HTTPException(401, str(exc)) from exc
        raise HTTPException(403, str(exc)) from exc
    login_failures.pop(client, None)
    start_session(response, request, account["user_id"])
    return {"ok": True, "role": account["role"], "username": account["username"]}


SIGNIN_SECONDS = 120
signin_codes: dict[str, float] = {}


def came_through_tunnel(request: Request) -> bool:
    """Cloudflare adds this to everything it carries, and a visitor can't take it off."""
    return bool(request.headers.get("cf-connecting-ip") or request.headers.get("cf-ray"))


def _from_this_app(request: Request) -> None:
    supplied, expected = request.headers.get("x-internal-token", ""), os.environ.get("CW_INTERNAL_TOKEN", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(403, "Not allowed")


@app.post("/internal/check-host")
async def internal_check_host(body: dict, request: Request):
    """Signing in on the laptop itself: the host's account, and nobody else's."""
    _from_this_app(request)
    try:
        account = await asyncio.to_thread(accounts.authenticate, str(body.get("username", "")).strip(), str(body.get("password", "")))
    except AccountAccessError:
        return {"ok": False}
    return {"ok": account["role"] == "host"}


@app.post("/internal/first-host")
async def internal_first_host(body: dict, request: Request):
    """A new laptop with no host yet: say so, or make the host from the laptop's sign-in page."""
    _from_this_app(request)
    if body.get("check"):
        return {"needed": not await asyncio.to_thread(accounts.has_host)}
    try:
        account = await asyncio.to_thread(accounts.create_first_host, str(body.get("username", "")).strip(), str(body.get("password", "")))
    except AccountAccessError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "username": account["username"]}


@app.post("/internal/firewall")
async def internal_firewall(body: dict, request: Request):
    _from_this_app(request)
    try:
        return firewall.change(body) if body else firewall.describe()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/internal/signin-code")
async def internal_signin_code(request: Request):
    """For the code on the laptop's own screen. Works once, soon runs out, and only signs in as the host."""
    _from_this_app(request)
    now = time.monotonic()
    for old, until in list(signin_codes.items()):
        if until < now:
            signin_codes.pop(old, None)
    code = secrets.token_urlsafe(16)  # short enough for an easy-to-scan code, and it only lasts two minutes
    signin_codes[code] = now + SIGNIN_SECONDS
    return {"token": code, "seconds": SIGNIN_SECONDS}


@app.post("/api/auth/qr")
async def login_with_code(body: dict, request: Request, response: Response):
    client = visitor(request)
    failures = recent(login_failures, client, LOGIN_LOCKOUT_SECONDS)
    if len(failures) >= LOGIN_MAX_FAILURES:
        raise HTTPException(429, "Too many wrong tries; wait a few minutes and try again")
    until = signin_codes.pop(str(body.get("token") or ""), None)
    host = accounts.host_account() if until and until >= time.monotonic() else None
    if not host:
        login_failures[client] = [*failures, time.monotonic()]
        raise HTTPException(401, "That code has run out or been used. Make a new one on the laptop.")
    start_session(response, request, host["user_id"])
    return {"ok": True, "role": host["role"], "username": host["username"]}


@app.post("/api/auth/register")
async def register(body: LoginRequest, request: Request, response: Response):
    """Anyone can sign up on the home network, and always as a user; the host account is only made on the laptop.
    Not through a public tunnel, unless the host has set PUBLIC_SIGNUPS: each account could use the laptop's AI, and the host's paid Claude key."""
    if came_through_tunnel(request) and os.environ.get("PUBLIC_SIGNUPS") != "1":
        raise HTTPException(403, "New accounts are closed. Ask the host to make you one on their home Wi-Fi, or to open sign-ups.")
    client = visitor(request)
    made = recent(signups, client, 3600)
    if len(made) >= SIGNUP_MAX_PER_HOUR:
        raise HTTPException(429, "Too many new accounts from this device; try again later")
    try:
        account = await asyncio.to_thread(accounts.create_account, body.username.strip(), body.password)
    except AccountAccessError as exc:
        raise HTTPException(400, str(exc)) from exc
    signups[client] = [*made, time.monotonic()]
    start_session(response, request, account["user_id"])
    return {"ok": True, "role": account["role"], "username": account["username"]}


@app.post("/api/auth/password")
async def change_password(body: PasswordChangeRequest, principal: Principal = Depends(authenticated)):
    if not principal.user_id:
        raise HTTPException(400, "Sign in with a username to change a password")
    try:
        await asyncio.to_thread(accounts.change_password, principal.user_id, body.current, body.new, principal.session_hash)
        if principal.role == "host":  # a new password means anyone who stayed signed in on the laptop signs in again
            with contextlib.suppress(Exception):
                await canvas_request("POST", "/internal/sign-everyone-out", {})
    except AccountAccessError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    token = request_session_token(request)
    if token and not security.is_host_session(token):
        accounts.revoke_session(accounts.hash_token(token))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@app.get("/api/admin/users")
async def admin_users(_: None = Depends(owner)):
    result = accounts.list_users()
    connected = set(user_websockets)
    for user in result:
        user["connected"] = user["user_id"] in connected
    return {"users": result, "credits_are_estimated": True}


@app.post("/api/admin/users/{user_id}")
async def moderate_user(user_id: str, body: UserModerationRequest, _: None = Depends(owner)):
    try:
        user = accounts.moderate(user_id, body.action, body.amount)
    except KeyError:
        raise HTTPException(404, "User not found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    reasons = {"kick": "The host signed you out", "timeout": "The host timed you out for a while",
               "ban": "The host banned this account"}
    if body.action in reasons:
        await close_user_websockets(user_id, reasons[body.action])
    return {"user": user}


@app.get("/api/admin/users/{user_id}/ai")
async def user_ai_rules(user_id: str, _: None = Depends(owner)):
    """What this person may use of the host's Claude, ChatGPT and Gemini sign-ins (kept by the canvas server)."""
    return await canvas_request("GET", f"/api/people/{user_id}/ai")


@app.post("/api/admin/users/{user_id}/ai")
async def change_user_ai_rules(user_id: str, body: dict, _: None = Depends(owner)):
    return await canvas_request("POST", f"/api/people/{user_id}/ai", body)


@app.get("/api/models")
async def models(_: None = Depends(owner)):
    return {"allowed_models": ALLOWED_MODELS, "loaded_model": supervisor.snapshot()["model_id"]}


async def canvas_request(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    """Call the loopback-only Shared Canvas API for the authenticated mobile companion."""
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.request(method, f"{CANVAS_API_BASE}{path}", json=body, headers=canvas_headers())
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Shared Canvas is unavailable; restart it from the app launcher") from exc
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not response.is_success:
        detail = payload.get("detail") if isinstance(payload, dict) else None
        raise HTTPException(response.status_code if 400 <= response.status_code < 600 else 502,
                            str(detail or "Shared Canvas rejected the request"))
    return payload


ME_RESPONSE_HEADERS = ("content-type", "content-disposition", "content-length", "x-content-type-options",
                       "content-security-policy")


wrong_keys: dict[str, list[float]] = {}
WRONG_KEYS_PER_MINUTE = 20


@app.api_route("/v1/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def app_server_proxy(path: str, request: Request):
    """Someone's app using this computer as its server. Their key is checked next door, and that's all this can reach."""
    if ".." in path or "\\" in path:
        raise HTTPException(404, "Not found")
    client_host = visitor(request)
    now = time.monotonic()
    tries = [t for t in wrong_keys.get(client_host, []) if now - t < 60]
    if len(tries) >= WRONG_KEYS_PER_MINUTE:
        return JSONResponse({"error": {"message": "Too many wrong keys. Wait a minute.", "type": "rate_limit_exceeded"}}, status_code=429)
    headers = {"X-Internal-Token": os.getenv("CW_INTERNAL_TOKEN", ""), "X-App-Authorization": request.headers.get("authorization", ""), "Content-Type": request.headers.get("content-type", "application/json")}
    client = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5))
    try:
        upstream = await client.send(client.build_request(request.method, f"{CANVAS_API_BASE}/internal/app/{path}", headers=headers, content=request.stream()), stream=True)
    except httpx.HTTPError:
        await client.aclose()
        return JSONResponse({"error": {"message": "This server isn't running right now.", "type": "server_error"}}, status_code=503)
    if upstream.status_code == 401:
        wrong_keys[client_host] = [*tries, now]

    async def finish() -> None:
        await upstream.aclose()
        await client.aclose()
    return StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code, media_type=upstream.headers.get("content-type"), background=BackgroundTask(finish))


@app.get("/studio")
async def studio_page(_: None = Depends(owner)):
    return FileResponse(Path(__file__).resolve().parents[2] / "backend" / "studio" / "studio.html", headers={"Cache-Control": "no-cache"})


@app.api_route("/api/studio/{path:path}", methods=["GET", "POST", "DELETE"])
async def studio_proxy(path: str, request: Request, _: None = Depends(owner)):
    """Finding, downloading and training models is the host's alone, on either device. Users only use what's here."""
    if ".." in path or "\\" in path:
        raise HTTPException(404, "Not found")
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5)) as client:
        try:
            upstream = await client.request(request.method, f"{CANVAS_API_BASE}/api/studio/{path}", params=request.query_params, content=await request.body(),
                                            headers=canvas_headers({k: request.headers[k] for k in ("content-type",) if k in request.headers}))
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Shared Canvas is unavailable; restart it from the app launcher") from exc
    return Response(upstream.content, status_code=upstream.status_code, media_type=upstream.headers.get("content-type"))


@app.api_route("/api/me/{path:path}", methods=["GET", "POST", "DELETE"])
async def me_proxy(path: str, request: Request, principal: Principal = Depends(authenticated)):
    """Everyone's own chats, tools, APIs, MCP servers and files live on the canvas server, which trusts
    `actor`, so it's set here from the checked sign-in and never taken from the request."""
    if ".." in path or "\\" in path:
        raise HTTPException(404, "Not found")
    params = [(key, value) for key, value in request.query_params.multi_items() if key not in ("actor", "reporter")]
    if principal.role == "user":
        params.append(("actor", principal.user_id))
        if path == "bugs":
            params.append(("reporter", principal.username))
    else:
        params.append(("actor", PHONE_HOST))  # the host's phone: the host, with its own things
    client = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5))
    headers = canvas_headers({key: request.headers[key] for key in ("content-type",) if key in request.headers})
    try:
        upstream = await client.send(client.build_request(request.method, f"{CANVAS_API_BASE}/api/me/{path}", params=params,
                                                          headers=headers, content=request.stream()), stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(503, "Shared Canvas is unavailable; restart it from the app launcher") from exc

    async def finish() -> None:
        await upstream.aclose()
        await client.aclose()
    return StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code,
                             headers={key: upstream.headers[key] for key in ME_RESPONSE_HEADERS if key in upstream.headers},
                             background=BackgroundTask(finish))


@app.get("/api/canvas/models")
async def canvas_models(_: None = Depends(owner)):
    return await canvas_request("GET", "/api/models")


@app.get("/api/canvas/gateway")
async def canvas_gateway(_: None = Depends(owner)):
    return await phone_gateway()


async def phone_gateway() -> dict[str, Any]:
    """Which model the phone uses is the phone's own choice. Until it makes one, the laptop picks for each request."""
    gateway = await canvas_request("GET", "/api/gateway")
    prefs = await canvas_request("GET", f"/api/me/prefs?actor={PHONE_HOST}")
    chosen = prefs.get("model")
    gateway["selection"] = {"kind": "model", "status": "ready", **chosen} if chosen else {"kind": "profile", "profile": "auto"}
    return gateway


@app.post("/api/canvas/gateway/select")
async def canvas_select_model(body: dict[str, Any], _: None = Depends(owner)):
    provider = str(body.get("provider", ""))[:80]
    model = str(body.get("model", ""))[:300]
    if not provider or not model:
        raise HTTPException(400, "provider and model are required")
    await canvas_request("POST", f"/api/me/prefs?actor={PHONE_HOST}", {"model": {"provider": provider, "model": model}})
    return await phone_gateway()


@app.get("/api/canvas/thinking")
async def canvas_thinking(_: None = Depends(owner)):
    settings = await canvas_request("GET", "/api/settings")
    prefs = await canvas_request("GET", f"/api/me/prefs?actor={PHONE_HOST}")
    return {"thinking": prefs.get("thinking", "medium"),
            "thinking_modes": settings.get("thinking_modes", {})}


@app.post("/api/canvas/thinking")
async def canvas_set_thinking(body: dict[str, Any], _: None = Depends(owner)):
    thinking = str(body.get("thinking", ""))
    if thinking not in {"off", "low", "medium", "high", "extra", "max"}:
        raise HTTPException(400, "thinking must be off, low, medium, high, extra or max")
    await canvas_request("POST", f"/api/me/prefs?actor={PHONE_HOST}", {"thinking": thinking})
    return {"thinking": thinking, "thinking_modes": {}}


@app.post("/switch_model")
@app.post("/api/switch_model")
async def switch_model(body: ModelSwitch, _: None = Depends(owner)):
    if body.model_id not in ALLOWED_MODELS:
        raise HTTPException(400, "model_id must be included in HF_ALLOWED_MODELS")
    try:
        result = await supervisor.load(body.model_id, body.quantization)
        return {"ok": True, **result}
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc


@app.post("/api/stop")
async def stop(_: None = Depends(owner)):
    results = await asyncio.gather(supervisor.stop(), voice_supervisor.stop(), tool_processes.kill_all(), action_gate.cancel_all(), mesh.cancel_all(), return_exceptions=True)
    killed = results[2] if isinstance(results[2], int) else 0
    return {"ok": True, "generation_state": supervisor.state, "terminated_tool_processes": killed}


@app.post("/api/ws-ticket")
async def ws_ticket(body: WsTicketRequest, principal: Principal = Depends(authenticated)):
    if principal.role == "user" and body.role not in {"telemetry", "canvas"}:
        raise HTTPException(403, "Users can open telemetry and chat sessions only")
    if body.role == "mobile" and not body.device_id:
        raise HTTPException(400, "device_id is required for a mobile ticket")
    subject = body.device_id if body.role == "mobile" else (principal.user_id if principal.role == "user" else "host")
    return {"ticket": security.issue_ticket(body.role, subject), "expires_in_seconds": 30}


@app.websocket("/ws/canvas")
async def canvas_ws(ws: WebSocket):
    """Relay an authenticated phone session into Shared Canvas's real agent WebSocket."""
    ticket = await security.accept_ws(ws, "canvas")
    if not ticket:
        return
    subject = ticket.subject or "host"
    if subject != "host":
        account = accounts.get_user(subject)
        if not account or account["status"] == "banned" or account["blocked_until"] > time.time():
            await ws.close(code=4403, reason="Account access was revoked")
            return
    await ws.accept()
    # The host's phone has a workspace of its own: its chats, tools and apps aren't the laptop's. The laptop is its server.
    actor = PHONE_HOST if subject == "host" else subject
    canvas_ws_url = CANVAS_API_BASE.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + f"/ws?actor_id={actor}"
    register_user_websocket(subject, ws)

    async def start_turn(text: str = "", claude: bool = False) -> tuple[bool, str | None, int | None]:
        """Only what the AI writes counts against a user's daily limit, so nothing is charged up front.
        Returns how many reply tokens they have left, which the agent cuts the reply off at."""
        remaining = None
        free = False
        if claude and subject != "host":  # the special line to Claude has its own switch and its own limit
            status = accounts.claude_status(subject)
            if not status["enabled"]:
                return False, "The host has turned off Claude for your account.", None
            if status["remaining"] <= 0:
                return False, f"You've used today's {status['limit']:,} Claude tokens. They come back tomorrow, or ask the host for more.", None
            async with active_canvas_turn_lock:
                if subject in active_canvas_turns:
                    return False, "Your last request is still running; wait for it or cancel it", None
                active_canvas_turns[subject] = {"actor_id": subject, "free": True, "claude": True, "output": [], "seen": set(),
                                                "input_tokens": estimate_tokens(text)}
            return True, None, max(1, status["remaining"] - estimate_tokens(text))
        if subject != "host" and not claude:  # running on a device of their own costs the host nothing
            try:
                free = bool((await canvas_request("GET", f"/api/me/prefs?actor={subject}")).get("compute"))
            except HTTPException:
                pass
        async with active_canvas_turn_lock:
            # People don't wait for each other. The only limit is one request per user at a time.
            if subject != "host" and subject in active_canvas_turns:
                return False, "Your last request is still running; wait for it or cancel it", None
            if subject != "host" and not free:
                try:
                    remaining = accounts.reserve_tokens(subject, 0)["remaining_tokens"]
                except AccountAccessError as exc:
                    return False, str(exc), None
            active_canvas_turns[subject] = {"actor_id": None if subject == "host" else subject, "free": free,
                                            "output": [], "seen": set(), "input_tokens": 0}
        return True, None, remaining

    async def collect_turn_event(data: dict[str, Any]) -> None:
        """Bill a finished turn. The overview's token meters are fed by canvas_monitor_loop alone."""
        if data.get("type") not in ("chat", "agent_status"):
            return
        finished: dict[str, Any] | None = None
        actor_id = data.get("actor_id")
        async with active_canvas_turn_lock:
            actor_id = None if actor_id == PHONE_HOST else actor_id
            turn = active_canvas_turns.get(actor_id or "host")
            if not turn:
                return
            if data.get("type") == "chat" and data.get("role") in {"assistant", "system"}:
                text = str(data.get("text", ""))[:40000]
                marker = (data.get("role"), text)
                if text and marker not in turn["seen"]:
                    turn["seen"].add(marker)
                    if data.get("role") == "assistant":
                        turn["output"].append(text)
            if data.get("type") == "agent_status" and data.get("status") == "idle":
                finished = active_canvas_turns.pop(actor_id or "host")
        if finished is not None and finished["actor_id"]:
            if data.get("rejected"):
                accounts.refund_tokens(finished["actor_id"], finished["input_tokens"])
            elif finished.get("claude"):
                accounts.charge_claude(finished["actor_id"], finished["input_tokens"] + estimate_tokens("\n".join(finished["output"])))
            elif not finished.get("free"):
                accounts.charge_tokens(finished["actor_id"], estimate_tokens("\n".join(finished["output"])))

    try:
        async with connect_websocket(canvas_ws_url, open_timeout=8, max_size=8 * 1024 * 1024, compression=None, additional_headers=canvas_headers()) as upstream:
            async def phone_to_canvas() -> None:
                async def receipt(data, ok, error=None):
                    message_id = data.get('message_id')
                    if isinstance(message_id, str) and 1 <= len(message_id) <= 100:
                        await ws.send_json({'type': 'chat_ack', 'message_id': message_id, 'ok': ok, 'error': error})
                    elif error:
                        await ws.send_json({'type': 'error', 'error': error})

                while True:
                    raw = await ws.receive_text()
                    try:
                        data = json.loads(raw)
                    except (TypeError, json.JSONDecodeError):
                        await ws.send_json({"type": "error", "error": "Invalid chat message"})
                        continue
                    kind = data.get("type") if isinstance(data, dict) else None
                    if subject != "host" and kind not in USER_MESSAGES:
                        await ws.send_json({"type": "error", "error": "That isn't available from a user account"})
                        continue
                    if kind == "chat":
                        text = str(data.get("text", "")).strip()[:8000]
                        if not text:
                            await receipt(data, False, "Message cannot be empty")
                            continue
                        data["text"] = text
                        data.pop("reply_limit", None)  # never taken from the phone
                        if subject != "host":
                            data["actor_id"] = subject
                        if text.split()[0].lower() in USAGE_COMMANDS and subject != "host":
                            account = accounts.get_user(subject) or {}
                            used, limit = account.get("used_tokens", 0), account.get("daily_limit", 0)
                            claude = accounts.claude_status(subject)
                            await ws.send_json({"type": "chat", "role": "notice", "text": f"You've used {used:,} of your {limit:,} reply tokens today. "
                                                f"{max(0, limit - used):,} left. They come back tomorrow, or ask the host for more."
                                                + (f"\nClaude: {claude['used']:,} of {claude['limit']:,} used." if claude["enabled"] else "\nClaude is off for your account.")})
                            await receipt(data, True)
                            continue
                        if not re.match(r"/[a-zA-Z][a-zA-Z0-9]*(\s|$)", text):  # commands don't use the AI, so they always work
                            ok, error, remaining = await start_turn(text, data.get("claude") is True)
                            if not ok:
                                await receipt(data, False, error)
                                continue
                            if remaining is not None:
                                data["reply_limit"] = remaining
                    elif kind == "tool_event" and data.get("name") == "ask" and subject != "host":
                        # A tool asking the AI is a message like any other: it counts against their tokens.
                        text = str(data.get("text", "")).strip()[:8000]
                        ok, error, remaining = await start_turn(text)
                        if not ok:
                            await ws.send_json({"type": "error", "error": error})
                            continue
                        data = {"type": "chat", "text": text, "actor_id": subject, **({"reply_limit": remaining} if remaining is not None else {})}
                    elif kind == "cancel" and subject != "host":
                        async with active_canvas_turn_lock:
                            if subject not in active_canvas_turns:
                                await ws.send_json({"type": "error", "error": "You do not have an active request to cancel"})
                                continue
                    await upstream.send(json.dumps(data, separators=(",", ":")))

            async def canvas_to_phone() -> None:
                async for message in upstream:
                    if isinstance(message, str) and message.startswith(('{"type": "invoke_action"', '{"type":"invoke_action"')):
                        await ws.send_text(message)  # goes to this one connection only, so there's nothing to check or bill
                        continue
                    try:
                        data = json.loads(message)
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if not isinstance(data, dict):
                        continue
                    await collect_turn_event(data)
                    kind = data.get("type")
                    if kind == "loop_tick":
                        if data.get("actor_id") == actor:
                            ok, error, remaining = await start_turn()
                            if ok:
                                await upstream.send(json.dumps({"type": "chat", "text": str(data.get("text", ""))[:8000], "actor_id": actor,
                                                                **({"reply_limit": remaining} if remaining is not None else {})}))
                            elif "reply tokens" in str(error):
                                await upstream.send(json.dumps({"type": "chat", "text": "/loop stop", "actor_id": subject}))
                                await ws.send_json({"type": "error", "error": f"Your loop stopped. {error}"})
                        continue
                    if subject != "host":
                        if kind == "hello":
                            safe = {"type": "hello", "history": data.get("history", []),
                                    "agent": data.get("agent", {}), "gateway": safe_gateway(data.get("gateway")),
                                    "settings": {"thinking": (data.get("settings") or {}).get("thinking", "medium")},
                                    "claude": accounts.claude_status(subject),
                                    **{key: data.get(key) for key in ("client_id", "prefs", "chats", "plans", "questions", "task_plans", "tools", "canvas")}}
                            await ws.send_json(safe)
                            continue
                        if kind not in USER_EVENTS:
                            continue
                        # invoke_action goes to one connection only, and gateway has no secrets after safe_gateway.
                        if kind not in {"gateway", "invoke_action"} and data.get("actor_id") != subject:
                            continue
                        if kind == "telemetry" and data.get("stage") not in {"thinking", "action", "interrupt"}:
                            continue  # routing details name the host's providers
                        if kind == "gateway":
                            data = {"type": "gateway", "gateway": safe_gateway(data.get("gateway"))}
                        if kind == "agent_status" and data.get("status") == "idle":
                            # Any relay may bill the turn first, so read the balance rather than carry it.
                            account = accounts.get_user(subject) or {}
                            used = account.get("used_tokens", 0)
                            data["usage"] = {"role": "user", "used_tokens": used,
                                             "daily_limit": account.get("daily_limit", 0),
                                             "remaining_tokens": max(0, account.get("daily_limit", 0) - used)}
                    elif data.get("actor_id") not in (None, PHONE_HOST):
                        continue  # a user's private conversation stays out of the host's chat
                    await ws.send_json(data)

            tasks = [asyncio.create_task(phone_to_canvas()), asyncio.create_task(canvas_to_phone())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            async with active_canvas_turn_lock:
                owns_turn = active_canvas_turns.pop(subject, None) is not None  # otherwise they stay locked out
            if owns_turn and subject != "host":
                # Disconnecting the initiating phone must not leave its model turn running.
                # The host's turn keeps going: it may have stepped away while the agent works.
                try:
                    await upstream.send(json.dumps({"type": "cancel"}, separators=(",", ":")))
                except Exception:
                    pass
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                if not task.cancelled() and task.exception():
                    raise task.exception()
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await ws.send_json({"type": "bridge_error", "error": "Could not connect to Shared Canvas. Restart the laptop server and reconnect."})
        except Exception:
            pass
    finally:
        try:
            await ws.close()
        except Exception:
            pass
        unregister_user_websocket(subject, ws)


@app.websocket("/ws/telemetry")
async def telemetry_ws(ws: WebSocket):
    ticket = await security.accept_ws(ws, "telemetry")
    if not ticket:
        return
    subject = ticket.subject or "host"
    if subject != "host":
        account = accounts.get_user(subject)
        if not account or account["status"] == "banned" or account["blocked_until"] > time.time():
            await ws.close(code=4403, reason="Account access was revoked")
            return
    await hub.add("telemetry", ws)
    register_user_websocket(subject, ws)
    try:
        initial = system_snapshot(token_meter, supervisor.state, supervisor.model_id)
        if subject != "host":
            initial.update(user_meter_fields(subject))
        initial.update(supervisor.snapshot())
        initial["voice_state"] = voice_supervisor.state
        await ws.send_json(initial)
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove("telemetry", ws)
        unregister_user_websocket(subject, ws)


@app.websocket("/ws/chat")
async def chat_ws(ws: WebSocket):
    ticket = await security.accept_ws(ws, "chat")
    if not ticket:
        return
    await hub.add("chat", ws)
    try:
        while True:
            data = await ws.receive_json()
            if data.get("type") != "prompt":
                await ws.send_json({"type": "error", "error": "Expected a prompt message"})
                continue
            prompt = str(data.get("text", "")).strip()
            if not prompt or len(prompt) > 12000:
                await ws.send_json({"type": "error", "error": "Prompt must be 1 to 12000 characters"})
                continue
            requested_tokens = int(data.get("max_new_tokens", 512))
            requested_tokens = min(max(requested_tokens, 1), MAX_NEW_TOKENS)
            temperature = min(max(float(data.get("temperature", 0.7)), 0), 1.5)
            await ws.send_json({"type": "generation_state", "state": "GENERATING"})
            stream = supervisor.generate(prompt, requested_tokens, temperature)
            try:
                async for event in stream:
                    await ws.send_json(event)
            finally:
                await stream.aclose()
            await ws.send_json({"type": "generation_state", "state": supervisor.state})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        try:
            await ws.send_json({"type": "error", "error": str(exc)})
        except Exception:
            pass
    finally:
        await hub.remove("chat", ws)


@app.post("/api/actions/request")
async def request_action(body: ActionRequest, _: None = Depends(owner)):
    return await action_gate.create(body)


async def propose_mobile_action_from_agent(tool_input: dict[str, Any]) -> dict[str, Any]:
    """Register this function as a structured agent tool; it can propose, never approve or execute."""
    parsed = ActionRequest.model_validate(tool_input)
    return await action_gate.create(parsed)


@app.get("/api/actions/pending")
async def pending_actions(_: None = Depends(owner)):
    return {"actions": action_gate.list_pending()}


@app.get("/api/mobile/devices")
async def mobile_devices(_: None = Depends(owner)):
    return {"devices": [{"device_id": device_id, "connected": True} for device_id in hub.mobile.keys()]}


@app.post("/api/actions/{action_id}/approve")
async def approve_action(action_id: str, _: None = Depends(owner)):
    return await action_gate.decide(action_id, allow=True)


@app.post("/api/actions/{action_id}/deny")
async def deny_action(action_id: str, _: None = Depends(owner)):
    return await action_gate.decide(action_id, allow=False)


@app.websocket("/ws/mobile")
async def mobile_ws(ws: WebSocket):
    ticket = await security.accept_ws(ws, "mobile")
    if not ticket or not ticket.subject:
        return
    device_id = ticket.subject
    await hub.add("mobile", ws, device_id)
    try:
        await ws.send_json({"type": "connected", "device_id": device_id})
        while True:
            message = await ws.receive_json()
            if message.get("type") == "approve_action":
                result = await action_gate.decide(str(message.get("action_id", "")), True, actor_device_id=device_id)
                await ws.send_json({"type": "approval_result", **result})
            elif message.get("type") == "deny_action":
                result = await action_gate.decide(str(message.get("action_id", "")), False, actor_device_id=device_id)
                await ws.send_json({"type": "approval_result", **result})
            elif message.get("type") == "action_result":
                result = message.get("result", {})
                if not isinstance(result, dict):
                    raise HTTPException(400, "Action result must be an object")
                await action_gate.consume_result(str(message.get("grant", "")), str(message.get("action_id", "")), result)
            elif message.get("type") == "ping":
                await ws.send_json({"type": "pong", "time": time.time()})
    except WebSocketDisconnect:
        pass
    except HTTPException as exc:
        try:
            await ws.send_json({"type": "error", "error": exc.detail})
        except Exception:
            pass
    finally:
        await hub.remove("mobile", ws, device_id)


@app.post("/api/voice/transcribe")
async def transcribe(file: UploadFile = File(...), principal: Principal = Depends(authenticated)):
    client = principal.user_id or "host"
    used = recent(voice_uses, client, 60)
    if len(used) >= VOICE_PER_MINUTE:
        raise HTTPException(429, "Too many voice messages; wait a moment")
    voice_uses[client] = [*used, time.monotonic()]
    content = await file.read(25 * 1024 * 1024 + 1)
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(413, "Recording exceeds 25 MB")
    suffix = Path(file.filename or "recording.webm").suffix[:8] or ".webm"
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp:
            temp.write(content)
            temp_path = temp.name

        text = await voice_supervisor.transcribe(temp_path)
        return {"text": text}
    except HTTPException:
        raise
    except Exception as exc:
        if "No module named 'faster_whisper'" in str(exc):
            raise HTTPException(501, "Optional dependency missing: install faster-whisper") from None
        if "cancelled" in str(exc).lower():
            raise HTTPException(409, "Voice transcription cancelled") from None
        raise HTTPException(500, f"Local transcription failed: {exc}") from exc
    finally:
        if temp_path:
            Path(temp_path).unlink(missing_ok=True)


@app.websocket("/ws/mesh")
async def mesh_ws(ws: WebSocket):
    auth = ws.headers.get("authorization", "")
    prefix, _, supplied = auth.partition(" ")
    if prefix.lower() != "bearer" or not MESH_NODE_TOKEN or not hmac.compare_digest(supplied, MESH_NODE_TOKEN):
        await ws.close(code=4401, reason="Mesh node authentication failed")
        return
    await ws.accept()
    node_id: str | None = None
    node_capabilities: dict[str, Any] = {}
    try:
        hello = await asyncio.wait_for(ws.receive_json(), timeout=10)
        if hello.get("type") != "hello":
            await ws.close(code=4400, reason="First frame must be hello")
            return
        node_id = str(hello.get("node_id", ""))[:80]
        if len(node_id) < 3:
            await ws.close(code=4400, reason="Invalid node_id")
            return
        capabilities = hello.get("capabilities", {})
        node_capabilities = capabilities if isinstance(capabilities, dict) else {}
        hub.mesh[node_id] = (ws, node_capabilities)
        await ws.send_json({"type": "registered", "node_id": node_id})
        while True:
            message = await ws.receive_json()
            if message.get("type") == "heartbeat":
                await ws.send_json({"type": "heartbeat_ack", "time": time.time()})
            elif message.get("type") == "task_result":
                future = hub.mesh_tasks.get(str(message.get("task_id", "")))
                if future and not future.done():
                    future.set_result({"node_id": node_id, "result": message.get("result"), "error": message.get("error")})
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    finally:
        if node_id and hub.mesh.get(node_id, (None,))[0] is ws:
            hub.mesh.pop(node_id, None)


def _internal(request: Request) -> None:
    supplied, expected = request.headers.get("x-internal-token", ""), os.environ.get("CW_INTERNAL_TOKEN", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(403, "Not allowed")


async def _remove_user(user_id: str) -> None:
    """Gone from everywhere: their sign-in, their devices, and any copy of an app they had open."""
    if not accounts.delete_user(user_id):
        raise HTTPException(404, "User not found")
    await close_user_websockets(user_id, "The host removed this account")
    for device_id in [d for d, v in device_book.items.items() if v["owner"] == user_id]:
        live = device_book.live.pop(device_id, None)
        device_book.remove(device_id)
        if live:
            try:
                await live.ws.close()
            except Exception:
                pass
    try:
        await canvas_request("POST", f"/api/person_gone/{user_id}")
    except HTTPException:
        pass


@app.delete("/api/admin/users/{user_id}")
async def remove_user(user_id: str, _: None = Depends(owner)):
    await _remove_user(user_id)
    return {"ok": True}


@app.post("/internal/users")
async def internal_users(request: Request):
    """The same list of people on the laptop as on the phone."""
    _internal(request)
    result = accounts.list_users()
    for user in result:
        user["connected"] = user["user_id"] in user_websockets
    return {"users": result}


@app.post("/internal/users/{user_id}/remove")
async def internal_remove_user(user_id: str, request: Request):
    _internal(request)
    await _remove_user(user_id)
    return {"ok": True}


@app.post("/internal/users/{user_id}")
async def internal_moderate_user(user_id: str, body: UserModerationRequest, request: Request):
    _internal(request)
    return await moderate_user(user_id, body, None)


@app.post("/internal/tokens/{user_id}")
async def internal_tokens(user_id: str, body: dict, request: Request):
    """The canvas server, on this computer, for AI work outside a chat turn: what's left today, and what was spent."""
    supplied, expected = request.headers.get("x-internal-token", ""), os.environ.get("CW_INTERNAL_TOKEN", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(403, "Not allowed")
    account = accounts.get_user(user_id)
    if not account:
        raise HTTPException(404, "No such user")
    spent = body.get("spent")
    if isinstance(spent, int) and not isinstance(spent, bool) and spent > 0:
        account = accounts.charge_tokens(user_id, spent) or account
    return {"remaining": max(0, account.get("daily_limit", 0) - account.get("used_tokens", 0))}


@app.get("/api/mesh/nodes")
async def mesh_nodes(_: None = Depends(owner)):
    return {"nodes": [{"node_id": node_id, "capabilities": capabilities} for node_id, (_, capabilities) in hub.mesh.items()]}


@app.post("/api/mesh/submit")
async def mesh_submit(body: MeshTask, _: None = Depends(owner)):
    # Task payloads are data only; nodes must dispatch known task types, never eval/exec received code.
    return await mesh.send_task(body.node_id, body.kind, body.payload)


_laptop_cache: tuple[float, dict] = (0.0, {})


async def laptop_stats() -> dict:
    """The dashboard's readings, from the canvas server, at most every few seconds."""
    global _laptop_cache
    if time.monotonic() - _laptop_cache[0] > 4:
        try:
            _laptop_cache = (time.monotonic(), await canvas_request("GET", "/api/system"))
        except HTTPException:
            _laptop_cache = (time.monotonic(), {})
    return _laptop_cache[1]


def _account_name(owner: str) -> str:
    if owner == "host":
        return "Host"
    return (accounts.get_user(owner) or {}).get("username", "Someone")


def _account_allowed(owner: str) -> bool:
    if owner == "host":
        return True
    account = accounts.get_user(owner)
    return bool(account) and account["status"] != "banned" and account["blocked_until"] <= time.time()


def _public_base(request: Request) -> str:
    # Whichever address they reached it on is one that works for them: a tunnel, Tailscale or the home network.
    host = request.headers.get("host", "")
    if came_through_tunnel(request) or (re.fullmatch(r"[\w.\-]+(:\d+)?", host) and not host.startswith(("127.0.0.1", "localhost"))):
        return str(request.base_url).rstrip("/")
    return (os.getenv("PUBLIC_URL") or os.getenv("CW_PUBLIC_BASE") or str(request.base_url)).rstrip("/")


device_book = DeviceBook(Path(os.getenv("CW_DEVICES_FILE") or Path(__file__).resolve().parent.parent / "data" / "devices.json"))
app.include_router(build_devices_router(device_book, authenticated, lambda p: "host" if p.role == "host" else p.user_id,
                                        _account_name, laptop_stats, _account_allowed, _public_base))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.main:app", host="127.0.0.1", port=8765, reload=False)
