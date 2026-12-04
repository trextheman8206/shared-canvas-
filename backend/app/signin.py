"""Nothing on this computer gets in without signing in, whether it's a person, a website or another program.

The app used to trust anything on this computer. Now every request and socket needs one of two things:
- a session from signing in with the host's name and password. It's kept in memory only, unless you choose Stay signed in
  when you close the app. Then a fingerprint of it is saved, never the session itself, and it lasts 30 days;
- the secret the app's two servers share, made fresh at each start and only ever held in their memory.

This keeps out programs that talk to the app. It can't keep out one running as the same Windows user that reads this
app's files or the servers' memory: only Windows' own accounts and your antivirus can do that.

Security additions (in front of the sign-in check):
- Host check: a visitor that isn't signed in must use a local, IP, Tailscale (.ts.net) or this computer's own name.
  This stops "DNS rebinding", where a website points its own name at 127.0.0.1 to guess the password from a browser.
  Extra names can be allowed with the CW_ALLOWED_HOSTS environment variable (comma separated).
- Origin check: sockets and changes (POST, PUT, DELETE...) coming from another website or another browser extension are
  refused even if the browser sends the cookie.
- Safety headers on every reply (nosniff, no-referrer).
- Wrong passwords, lockouts and refused requests go to the security log (backend/data/security.log).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import sys
import time
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from . import guard

COOKIE = "sc_laptop"
SESSION_HOURS = 12
REMEMBER_DAYS = 30
MAX_WRONG = 5
WRONG_WINDOW = 300.0
PUBLIC = {"/signin", "/api/auth/signin", "/api/auth/state", "/api/auth/setup"}
THIS_COMPUTER = {"127.0.0.1", "::1"}
REQUIRED = True  # the tests turn this off, except the ones about signing in. There's deliberately no setting for it.
GMAIL_BROWSER_ORIGIN = "chrome-extension://nncjbmlkifgmgianpmejokhjcjimnfjf"
GMAIL_BROWSER_PATHS = {"/api/gmail/browser/pair", "/api/gmail/browser/chat"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
SECURITY_HEADERS = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]


def gmail_browser_request(scope, headers: dict) -> bool:
    client = scope.get("client")
    return (scope["type"] == "http" and scope.get("method") == "POST" and scope["path"] in GMAIL_BROWSER_PATHS
            and bool(client and client[0] == "127.0.0.1")
            and headers.get(b"origin") == GMAIL_BROWSER_ORIGIN.encode("ascii"))


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# -- Host and Origin checks -------------------------------------------------------------------------
def _host_name(value: str) -> str:
    """'127.0.0.1:8000' -> '127.0.0.1', '[::1]:8000' -> '::1'."""
    value = str(value or "").strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def known_host(name: str) -> bool:
    """Names a browser can't be tricked into pointing at this computer by an outside website."""
    name = str(name or "").strip().lower().rstrip(".")
    if not name:
        return False
    if name == "localhost" or name.endswith((".localhost", ".ts.net")):
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    extra = {h.strip().lower() for h in os.environ.get("CW_ALLOWED_HOSTS", "").split(",") if h.strip()}
    if name in extra:
        return True
    try:
        me = socket.gethostname().strip().lower()
    except OSError:
        me = ""
    if me and name in (me, me + ".local"):
        return True
    return name == "testserver" and "pytest" in sys.modules


def origin_ok(origin: str) -> bool:
    """A page from another website, or another browser extension, may not use your session."""
    if not origin or origin == "null" or origin == GMAIL_BROWSER_ORIGIN:
        return True
    parts = urlsplit(origin)
    scheme = (parts.scheme or "").lower()
    if scheme in ("http", "https", "ws", "wss"):
        return known_host(parts.hostname or "")
    if scheme.endswith("-extension"):
        return False
    return True


def _client(scope) -> str:
    client = scope.get("client")
    return str(client[0]) if client else "?"


def _with_headers(send):
    async def wrapped(message):
        if message.get("type") == "http.response.start":
            have = {bytes(k).lower() for k, _ in message.get("headers") or []}
            extra = [(k, v) for k, v in SECURITY_HEADERS if k not in have]
            if extra:
                message = dict(message)
                message["headers"] = list(message.get("headers") or []) + extra
        await send(message)
    return wrapped


async def _refuse(scope, receive, send, status: int, detail: str) -> None:
    if scope["type"] == "websocket":
        return await send({"type": "websocket.close", "code": 4403})
    await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)


class Sessions:
    def __init__(self) -> None:
        self.live: dict[str, float] = {}
        self.remembered: dict[str, float] = {}  # fingerprints of the sessions you chose to stay signed in with
        self.path: Path | None = None
        self.wrong: list[float] = []

    def load(self, path: Path) -> None:
        self.path = path
        try:
            saved = json.loads(path.read_text("utf-8"))
            self.remembered = {str(k): float(v) for k, v in saved.items() if float(v) > time.time()}
        except (OSError, ValueError, AttributeError):
            self.remembered = {}

    def _save(self) -> None:
        if not self.path:
            return
        if self.remembered:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            part = self.path.with_suffix(".tmp")
            part.write_text(json.dumps(self.remembered), "utf-8")
            part.replace(self.path)
        else:
            self.path.unlink(missing_ok=True)

    def remember(self, token: str) -> bool:
        """Stay signed in. False if this isn't a real session."""
        if not self.valid(token):
            return False
        mark = _fingerprint(token)
        self.live.pop(mark, None)
        self.remembered[mark] = time.time() + REMEMBER_DAYS * 86400
        self._save()
        return True

    def end_unremembered(self) -> None:
        self.live.clear()

    def new(self) -> str:
        token = secrets.token_urlsafe(32)
        self.live[_fingerprint(token)] = time.time() + SESSION_HOURS * 3600
        return token

    def valid(self, token: str) -> bool:
        if not token:
            return False
        mark = _fingerprint(token)
        for store in (self.live, self.remembered):
            found = store.get(mark)
            if found is not None:
                if found >= time.time():
                    return True
                store.pop(mark, None)
                if store is self.remembered:
                    self._save()
        return False

    def end(self, token: str) -> None:
        self.live.pop(_fingerprint(token), None)
        if self.remembered.pop(_fingerprint(token), None) is not None:
            self._save()

    def end_all(self) -> None:
        self.live.clear()
        self.remembered.clear()
        self._save()

    def locked(self) -> bool:
        now = time.monotonic()
        self.wrong = [t for t in self.wrong if now - t < WRONG_WINDOW]
        return len(self.wrong) >= MAX_WRONG


sessions = Sessions()


def _cookie(headers: dict) -> str:
    for part in headers.get(b"cookie", b"").decode("latin-1").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value
    return ""


cli_bridge_ok = lambda key: False  # noqa: E731  set by main: is this a running AI program's own key?


def cli_bridge_request(path: str, headers: dict) -> bool:
    """A signed-in AI program (Claude Code, Codex, Gemini CLI) asking to use a tool. It has a key for that one run,
    good only at this one address, and only while the run lasts."""
    return path == "/internal/cli_bridge" and cli_bridge_ok(headers.get(b"x-cli-bridge", b"").decode("latin-1"))


def from_our_server(token: str) -> bool:
    expected = os.environ.get("CW_INTERNAL_TOKEN", "")
    return bool(expected and token and hmac.compare_digest(token, expected))


class SignInRequired:
    def __init__(self, inner) -> None:
        self.inner = inner

    async def __call__(self, scope, receive, send) -> None:
        if not REQUIRED or scope["type"] not in ("http", "websocket"):
            return await self.inner(scope, receive, send)
        path, headers = scope["path"], dict(scope["headers"])
        if scope["type"] == "http":
            send = _with_headers(send)
        program = cli_bridge_request(path, headers) or from_our_server(headers.get(b"x-internal-token", b"").decode("latin-1"))
        session = sessions.valid(_cookie(headers))
        if not program:
            host = headers.get(b"host", b"").decode("latin-1")
            if not session and not known_host(_host_name(host)):
                guard.log("blocked_unknown_host", host=host, path=path, client=_client(scope))
                return await _refuse(scope, receive, send, 421, "This address isn't allowed. Open the app from this computer or your Tailscale devices.")
            origin = headers.get(b"origin", b"").decode("latin-1")
            changes = scope["type"] == "websocket" or scope.get("method", "GET") not in SAFE_METHODS
            if changes and not origin_ok(origin):
                guard.log("blocked_foreign_origin", origin=origin, path=path, client=_client(scope))
                return await _refuse(scope, receive, send, 403, "Requests from other websites aren't allowed.")
        if path in PUBLIC or gmail_browser_request(scope, headers) or session or program:
            return await self.inner(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 4401})
        if path.startswith(("/api/", "/internal/")):
            response = JSONResponse({"detail": "Sign in to continue"}, status_code=401)
        elif path == "/" or scope["method"] == "GET" and "." not in path.rsplit("/", 1)[-1]:
            target = {"/gmail-assistant": "/signin?gmail=1", "/colab": "/signin?colab=1"}.get(path, "/signin")
            response = JSONResponse({}, status_code=303, headers={"Location": target})
        else:
            response = JSONResponse({"detail": "Sign in to continue"}, status_code=401)
        await response(scope, receive, send)


def build_router(
    check_password: Callable[[str, str], Awaitable[bool]],
    page: Path,
    shut_down: Callable[[], Awaitable[None]] | None = None,
    *,
    prepare_exit: Callable[[], Awaitable[None]] | None = None,
    first_host: Callable[[dict], Awaitable[dict]] | None = None,
) -> APIRouter:
    router = APIRouter()

    @router.get("/signin")
    async def signin_page():
        return FileResponse(page, headers={"Cache-Control": "no-store"})

    def on_this_computer(request: Request) -> bool:
        return bool(request.client and request.client.host in THIS_COMPUTER)

    async def needs_host() -> bool:
        if not first_host:
            return False
        try:
            return bool((await first_host({"check": True})).get("needed"))
        except Exception:
            return False

    @router.get("/api/auth/state")
    async def state(request: Request):
        # A brand-new install has no host to sign in as: the page offers to make one, but only on the laptop itself.
        setup = on_this_computer(request) and await needs_host()
        return {"signed_in": sessions.valid(request.cookies.get(COOKIE, "")), "locked": sessions.locked(), "setup": setup}

    @router.post("/api/auth/setup")
    async def setup(body: dict, request: Request):
        """Make the host account on first launch, then sign straight in. Refused once there is a host, and from any
        other device: a phone on the same Wi-Fi must never be able to claim a new laptop."""
        who = request.client.host if request.client else "?"
        if not first_host or not on_this_computer(request):
            guard.log("setup_refused", client=who)
            raise HTTPException(403, "Make the host account on the laptop itself.")
        if sessions.locked():
            raise HTTPException(429, "Too many tries. Wait 5 minutes.")
        try:
            made = await first_host({"username": str(body.get("username", "")).strip()[:80], "password": str(body.get("password", ""))[:1024]})
        except Exception as e:
            raise HTTPException(503, "The sign-in service isn't ready yet. Try again in a moment.") from e
        if not made.get("ok"):
            sessions.wrong.append(time.monotonic())
            raise HTTPException(400, made.get("error") or "That didn't work.")
        guard.log("host_created", client=who)
        response = JSONResponse({"ok": True, "username": made.get("username")})
        response.set_cookie(COOKIE, sessions.new(), httponly=True, samesite="strict", path="/")
        return response

    @router.post("/api/auth/signin")
    async def signin(body: dict, request: Request):
        who = request.client.host if request.client else "?"
        if sessions.locked():
            guard.log("signin_locked_out", client=who)
            raise HTTPException(429, "Too many wrong tries. Wait 5 minutes.")
        try:
            right = await check_password(str(body.get("username", ""))[:80], str(body.get("password", ""))[:1024])
        except Exception as e:
            raise HTTPException(503, "The sign-in service isn't ready yet. Try again in a moment.") from e
        if not right:
            sessions.wrong.append(time.monotonic())
            guard.log("signin_failed", client=who, recent_wrong=len(sessions.wrong))
            raise HTTPException(401, "That isn't the host's name and password.")
        sessions.wrong.clear()
        guard.log("signin_ok", client=who)
        response = JSONResponse({"ok": True})
        # No lasting cookie: it's gone when the app closes, and the session behind it when the servers stop.
        response.set_cookie(COOKIE, sessions.new(), httponly=True, samesite="strict", path="/")
        return response

    @router.post("/api/auth/signin")
    async def signin(body: dict, request: Request):
        who = request.client.host if request.client else "?"
        if sessions.locked():
            guard.log("signin_locked_out", client=who)
            raise HTTPException(429, "Too many wrong tries. Wait 5 minutes.")
        try:
            right = await check_password(str(body.get("username", ""))[:80], str(body.get("password", ""))[:1024])
        except Exception as e:
            raise HTTPException(503, "The sign-in service isn't ready yet. Try again in a moment.") from e
        if not right:
            sessions.wrong.append(time.monotonic())
            guard.log("signin_failed", client=who, recent_wrong=len(sessions.wrong))
            raise HTTPException(401, "That isn't the host's name and password.")
        sessions.wrong.clear()
        guard.log("signin_ok", client=who)
        response = JSONResponse({"ok": True})
        # No lasting cookie: it's gone when the app closes, and the session behind it when the servers stop.
        response.set_cookie(COOKIE, sessions.new(), httponly=True, samesite="strict", path="/")
        return response

    @router.post("/api/auth/stay")
    async def stay(request: Request):
        """Stay signed in: the cookie now outlasts the window, and the session outlasts the servers."""
        token = request.cookies.get(COOKIE, "")
        if not sessions.remember(token):
            raise HTTPException(401, "Sign in to continue")
        response = JSONResponse({"ok": True, "days": REMEMBER_DAYS})
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/", max_age=REMEMBER_DAYS * 86400)
        return response

    @router.post("/api/auth/exit")
    async def sign_out_and_exit():
        """Sign out, and shut everything down."""
        sessions.end_all()
        if prepare_exit:
            await prepare_exit()
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        if shut_down:
            asyncio.create_task(shut_down())
        return response

    @router.post("/internal/sign-everyone-out")
    async def sign_everyone_out():
        """The host's password changed. The check that only the app's servers get here is in SignInRequired."""
        sessions.end_all()
        return {"ok": True}

    @router.post("/api/auth/signout")
    async def signout(request: Request):
        sessions.end(request.cookies.get(COOKIE, ""))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    return router
