"""A small HTTP JSON API so other apps - like your Shared Canvas - can use TritMind.

    from tritmind.server import serve
    srv = serve(ai, port=8790)        # prints the URL and a secret token (8765 is Shared Canvas's phone relay)
    ...
    srv.stop()

Every request (except ``GET /health``) must send the token:
``Authorization: Bearer <token>`` (or the header ``X-TritMind-Token``).

Endpoints (JSON in, JSON out - ``{"ok": true, "result": ...}``):

    GET  /health                       -> {"ok": true}
    GET  /status                       -> name, brain, memory stats, feelings
    GET  /emotions                     -> snapshot + description
    GET  /memory?q=flask&k=5           -> best matching memories
    POST /chat     {"message", "images": [data-URI | URL | path]}
    POST /code     {"task", "tests"?, "council"?}
    POST /think    {"question", "depth"?}
    POST /look     {"image", "question"?}
    POST /watch    {"source", "focus"?}
    POST /learn_frames {"frames": [data-URI...], "transcript"?, "focus"?, "source"?}   (screen-watching)
    POST /debate   {"code", "task"?, "tests"?}
    POST /teach    {"text", "tags"?}
    POST /sleep    {}

Safety: the server binds to 127.0.0.1 by default (only this computer). Requests are
handled one at a time. Risky actions that would normally ask you first are
**refused** in server mode unless ``allow_dangerous=True``.
"""
from __future__ import annotations

import dataclasses
import hmac
import json
import secrets
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

MAX_BODY = 25 * 1024 * 1024  # images can be big


def to_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return to_jsonable(obj.to_dict())
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_jsonable(dataclasses.asdict(obj))
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(v) for v in obj]
    return str(obj)


class TritMindServer:
    def __init__(
        self,
        agent: Any,
        host: str = "127.0.0.1",
        port: int = 8790,
        token: str | None = None,
        cors_origins: list[str] | None = None,
        allow_dangerous: bool = False,
    ):
        self.agent = agent
        self.host, self.port = host, port
        self.token = token or secrets.token_urlsafe(24)
        self.cors_origins = list(cors_origins or [])
        self.allow_dangerous = allow_dangerous
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self._saved_confirm: Callable | None = None
        self.routes: dict[tuple[str, str], Callable[[dict, dict], Any]] = {
            ("GET", "/status"): lambda body, q: agent.status(),
            ("GET", "/emotions"): lambda body, q: {**agent.emotions.snapshot(), "describe": agent.emotions.describe()},
            ("GET", "/memory"): self._memory,
            ("POST", "/chat"): lambda b, q: {"reply": agent.chat(self._need(b, "message"), images=b.get("images") or None), "feelings": agent.emotions.describe()},
            ("POST", "/code"): lambda b, q: agent.code(self._need(b, "task"), tests=b.get("tests"), council=b.get("council")),
            ("POST", "/think"): lambda b, q: agent.think(self._need(b, "question"), depth=int(b.get("depth", 2))),
            ("POST", "/look"): lambda b, q: {"answer": agent.look(self._need(b, "image"), b.get("question") or "Describe this image in detail.")},
            ("POST", "/watch"): lambda b, q: agent.watch(self._need(b, "source"), focus=b.get("focus", "")),
            ("POST", "/learn_frames"): self._learn_frames,
            ("POST", "/debate"): lambda b, q: agent.debate(self._need(b, "code"), task=b.get("task", ""), tests=b.get("tests")),
            ("POST", "/teach"): lambda b, q: agent.teach(self._need(b, "text"), tags=b.get("tags")),
            ("POST", "/sleep"): lambda b, q: agent.sleep(),
        }
        self.httpd = ThreadingHTTPServer((host, port), self._handler_class())
        self.port = self.httpd.server_address[1]

    # ---------------------------------------------------------------- routes
    @staticmethod
    def _need(body: dict, key: str) -> Any:
        if key not in body or body[key] in (None, ""):
            raise ValueError(f"missing field '{key}'")
        return body[key]

    def _memory(self, body: dict, query: dict) -> Any:
        q = (query.get("q") or [""])[0]
        k = int((query.get("k") or ["5"])[0])
        if not q:
            return self.agent.memory.stats()
        return [{**item.to_dict(), "score": round(score, 3)} for item, score in self.agent.memory.search(q, k=k)]

    def _learn_frames(self, body: dict, query: dict) -> Any:
        if getattr(self.agent, "video", None) is None:
            raise RuntimeError("video learning is unavailable")
        return self.agent.video.learn_from_frames(
            self._need(body, "frames"), transcript=body.get("transcript"), source=body.get("source", "screen"), focus=body.get("focus", "")
        )

    # ---------------------------------------------------------------- lifecycle
    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self, background: bool = True) -> "TritMindServer":
        policy = (lambda question: True) if self.allow_dangerous else (lambda question: False)
        self._saved_confirm = getattr(self.agent, "confirm", None)
        self.agent.confirm = policy  # the sandbox asks through agent.confirm
        tools = getattr(self.agent, "tools", None)
        if tools is not None and hasattr(tools, "confirm"):
            self._saved_tools_confirm = tools.confirm
            tools.confirm = policy
        log = getattr(self.agent, "log", None)
        if log:
            log("server", f"TritMind API on {self.url}  token: {self.token}", "success")
        if background:
            self.thread = threading.Thread(target=self.httpd.serve_forever, name="tritmind-server", daemon=True)
            self.thread.start()
        else:
            self.httpd.serve_forever()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._saved_confirm is not None:
            self.agent.confirm = self._saved_confirm
        tools = getattr(self.agent, "tools", None)
        if tools is not None and hasattr(self, "_saved_tools_confirm"):
            tools.confirm = self._saved_tools_confirm

    # ---------------------------------------------------------------- HTTP plumbing
    def _handler_class(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:  # keep the notebook quiet
                return

            def _cors(self) -> None:
                origin = self.headers.get("Origin")
                if origin and (origin in server.cors_origins or "*" in server.cors_origins):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                    self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-TritMind-Token")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

            def _send(self, status: int, payload: Any) -> None:
                data = json.dumps(to_jsonable(payload), ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self._cors()
                self.end_headers()
                self.wfile.write(data)

            def _authorized(self) -> bool:
                header = self.headers.get("Authorization", "")
                token = header[7:].strip() if header.lower().startswith("bearer ") else self.headers.get("X-TritMind-Token", "")
                return bool(token) and hmac.compare_digest(token.encode(), server.token.encode())

            def do_OPTIONS(self) -> None:  # CORS preflight
                self.send_response(204)
                self._cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _handle(self, method: str) -> None:
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                if method == "GET" and path == "/health":
                    return self._send(200, {"ok": True})
                if not self._authorized():
                    return self._send(401, {"ok": False, "error": "missing or wrong token"})
                route = server.routes.get((method, path))
                if route is None:
                    return self._send(404, {"ok": False, "error": f"no route {method} {path}"})
                body: dict = {}
                if method == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    if length > MAX_BODY:
                        return self._send(413, {"ok": False, "error": "request too large"})
                    raw = self.rfile.read(length) if length else b""
                    try:
                        body = json.loads(raw.decode("utf-8") or "{}")
                    except ValueError:
                        return self._send(400, {"ok": False, "error": "body must be JSON"})
                    if not isinstance(body, dict):
                        return self._send(400, {"ok": False, "error": "body must be a JSON object"})
                try:
                    with server.lock:  # one thought at a time
                        result = route(body, urllib.parse.parse_qs(parsed.query))
                    self._send(200, {"ok": True, "result": result})
                except ValueError as exc:
                    self._send(400, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc(limit=3)})

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

        return Handler


def serve(
    agent: Any,
    host: str = "127.0.0.1",
    port: int = 8790,
    token: str | None = None,
    cors_origins: list[str] | None = None,
    allow_dangerous: bool = False,
    background: bool = True,
) -> TritMindServer:
    """Start the API (in a background thread by default) and return the server object."""
    return TritMindServer(agent, host=host, port=port, token=token, cors_origins=cors_origins, allow_dangerous=allow_dangerous).start(background)
