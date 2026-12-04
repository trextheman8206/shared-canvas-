"""The desktop-only policy for a Shared Canvas session started in isolation mode."""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
from urllib.parse import urlsplit

MARKER = Path(__file__).resolve().parents[1] / "data" / "isolation.enabled"
MESSAGE = "Local isolation is active. This action is unavailable."
BUILTINS = frozenset(f"sample-{name}" for name in (
    "brief", "calculator", "checklist", "code", "kanban", "notebook", "notes", "planner", "table", "timer", "whiteboard",
))
TOOLS = frozenset({
    "update_element", "delete_element", "get_state", "invoke_action", "open_canvas_tool", "ask_user",
    "plan_steps", "write_code", "write_asset", "build_scene", "repair_code", "get_snippet", "notebook_studio",
    "inspect_project", "read_code_lines", "search_code", "patch_code", "run_python", "check_rust", "run_js_check", "list_asset_kit", "work_notes",
})
MESSAGES = frozenset({
    "chat", "cancel", "plan_response", "plan_continue", "plan_edit", "question_response",
    "load_tool", "tool_ready", "human_patch", "action_patch", "tool_event", "focus", "action_result",
})
TEXT_STUDIO = {"research", "summary", "qa", "quiz", "datatable", "report", "mindmap", "timeline", "slidedeck",
               "infographic", "flashcards", "studyguide", "faq", "glossary", "swot", "debate"}
GET_PATHS = frozenset({
    "/", "/index.html", "/signin", "/icon-192.png", "/favicon.ico", "/favicon-32.png", "/apple-touch-icon.png",
    "/icons.woff2", "/api/auth/state", "/api/agent/state", "/api/firewall",
    "/api/settings", "/api/system", "/api/system/top", "/api/system/token-log", "/api/shortcuts",
    "/api/gateway", "/api/context", "/api/models", "/api/tools", "/api/local/status", "/api/local/history",
    "/api/local/layers", "/api/agents", "/api/memories", "/api/me/collective", "/api/me/prefs",
    "/api/me/chats", "/api/me/chats_search", "/api/me/commands", "/api/me/assets", "/api/me/avatar",
})
POST_PATHS = frozenset({
    "/api/auth/signin", "/api/auth/stay", "/api/auth/signout", "/api/auth/exit", "/api/app/close",
    "/api/gateway/select", "/api/context/compact", "/api/local/unload", "/api/local/model_options",
    "/api/me/prefs", "/api/me/chats", "/api/me/folders", "/api/me/assets", "/api/chat/rewind",
})
STATIC = re.compile(r"/assets/[\w.-]+\.(?:js|css|woff2?|svg|png|webp|ico|wasm)")
CHAT = re.compile(r"/api/me/chats/[a-f0-9]{12}(?:/open|/to_notebook)?")
FOLDER = re.compile(r"/api/me/folders/[a-f0-9]{12}")
ASSET = re.compile(r"/api/me/assets/[a-f0-9]{12}/file")
PORTRAIT = re.compile(r"/api/agents/[\w-]+/picture")
AGENT = re.compile(r"/api/agents/[\w-]+/activate")
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data:; "
       "frame-src 'self' about: blob:; frame-ancestors 'none'; connect-src {origin} {ws}; "
       "object-src 'none'; base-uri 'none'; form-action 'self'")


def enabled() -> bool:
    return os.environ.get("CW_ISOLATION") == "1" or MARKER.is_file()


def loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def local_url(url: str, port: int, schemes=("http", "ws")) -> bool:
    try:
        address = urlsplit(url)
        return (address.scheme in schemes and address.hostname in ("localhost", "127.0.0.1", "::1")
                and (address.port if address.port is not None else 80) == port
                and address.username is None and address.password is None)
    except ValueError:
        return False


def permitted(method: str, path: str) -> bool:
    if method in ("GET", "HEAD"):
        if tool := re.fullmatch(r"/api/tools/([\w-]+)/html", path):
            return tool[1] in BUILTINS
        return path in GET_PATHS or any(pattern.fullmatch(path) for pattern in (STATIC, ASSET, PORTRAIT))
    if method == "POST":
        return path in POST_PATHS or any(pattern.fullmatch(path) for pattern in (CHAT, FOLDER, AGENT))
    return method == "DELETE" and (CHAT.fullmatch(path) or FOLDER.fullmatch(path))


def permitted_event(tool: str | None, name: str, msg: dict) -> bool:
    if tool == "sample-code":
        return name in ("code_check", "resume_code")
    if tool != "sample-notebook" or name != "notebook":
        return False
    op = msg.get("op")
    if op in ("studio_models", "studio_generate"):
        data = msg.get("input")
        return isinstance(data, dict) and str(data.get("kind")) in TEXT_STUDIO
    return op in ("create", "open", "delete", "all_search", "all_overview", "studio_overview",
                  "studio_save_note", "studio_save_source", "studio_cancel")


class LocalBoundary:
    def __init__(self, inner, *, port: int, relay: bool = False) -> None:
        self.inner, self.port, self.relay = inner, port, relay

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.inner(scope, receive, send)
        headers = dict(scope.get("headers", ()))
        host = headers.get(b"host", b"").decode("latin-1")
        origin = headers.get(b"origin", b"").decode("latin-1")
        client = scope.get("client")
        socket_request = scope["type"] == "websocket"
        path, method = scope["path"], scope.get("method")
        authorities = {f"localhost:{self.port}", f"127.0.0.1:{self.port}", f"[::1]:{self.port}"}
        local = bool(client and loopback(client[0]) and host.lower() in authorities
                     and (not origin or origin.lower() == f"http://{host.lower()}")
                     and not any(k.startswith((b"x-forwarded-", b"cf-")) or k in (b"forwarded", b"via") for k in headers))
        if self.relay:
            token = os.environ.get("CW_INTERNAL_TOKEN", "").encode()
            allowed = (not socket_request and method == "POST" and path == "/internal/check-host"
                       and token and hmac.compare_digest(token, headers.get(b"x-internal-token", b"")))
        elif socket_request:
            allowed = path == "/ws" and not scope.get("query_string") and bool(origin)
        else:
            allowed = permitted(method, path)
        if not local or not allowed:
            if socket_request:
                return await send({"type": "websocket.close", "code": 4403})
            await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"application/json")]})
            return await send({"type": "http.response.body", "body": json.dumps({"detail": MESSAGE}).encode()})
        if self.relay or socket_request:
            return await self.inner(scope, receive, send)

        async def guarded_send(message):
            if message["type"] == "http.response.start":
                # Strict Host validation above prevents untrusted values from being used in the policy.
                csp = CSP.format(origin=f"http://{host.lower()}", ws=f"ws://{host.lower()}").encode()
                message = {**message, "headers": [*message.get("headers", ()), (b"content-security-policy", csp),
                                                   (b"x-shared-canvas-isolation", b"active")]}
            await send(message)
        await self.inner(scope, receive, guarded_send)


class ProcessFence:
    """Defence in depth for the app's Python code. Model text never executes in this interpreter."""

    def __init__(self, control_port: int = 0) -> None:
        self.control_port = control_port
        self.runner_port = lambda: 0
        self.executables: set[str] = set()

    def allow_executable(self, path: str | Path) -> None:
        self.executables.add(os.path.normcase(os.path.abspath(path)))

    def install(self) -> None:
        sys.addaudithook(self.audit)

    def audit(self, event: str, args: tuple) -> None:
        if event in ("socket.connect", "socket.sendto", "socket.bind"):
            address = args[1]
            if isinstance(address, tuple) and len(address) >= 2 and loopback(address[0]):
                if event == "socket.bind" or address[1] and address[1] in (self.control_port, self.runner_port()):
                    return
            raise PermissionError(MESSAGE)
        if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex", "socket.gethostbyaddr"):
            host = args[0]
            if host is None or host == "localhost" or isinstance(host, str) and loopback(host):
                return
            raise PermissionError(MESSAGE)
        if event == "socket.getnameinfo" and not (args[1] & socket.NI_NUMERICHOST):
            raise PermissionError(MESSAGE)
        if event == "subprocess.Popen":
            executable = args[0]
            if executable and os.path.isabs(executable) and os.path.normcase(os.path.abspath(executable)) in self.executables:
                return
            raise PermissionError(MESSAGE)
        if event in ("os.startfile", "os.startfile/2", "os.system", "os.spawn", "os.exec", "os.posix_spawn"):
            raise PermissionError(MESSAGE)
