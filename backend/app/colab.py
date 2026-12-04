"""Google Colab GPU connection for Sorrel models.

Lightweight client only: this laptop never downloads, stores or loads model weights. It
  1. signs in to Google (loopback OAuth + PKCE, scope `colaboratory`), keeping the refresh token in Windows DPAPI;
  2. asks Google's Colab runtime API (colaboratory.googleapis.com/v1beta) for a GPU runtime it owns;
  3. talks to that runtime's Jupyter server with the short-lived X-Colab-Runtime-Proxy-Token, in one app-owned kernel,
     so every message reuses the one loaded model;
  4. runs exactly one fixed function there, `sorrel_call(<base64 JSON>)`; messages, attachments and settings are data.
The runtime fetches the pinned release straight from your private Hugging Face repo into the Colab VM.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import re
import secrets
import time
import uuid
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from . import localai
from .gmail import AUTH_URL, TOKEN_URL, GmailError, _Callback, _protect, save_protected

SCOPE = "https://www.googleapis.com/auth/colaboratory"
API = "https://colaboratory.googleapis.com"
RUNTIME_ID = "sharedcanvas-sorrel"
PROXY_HEADER = "X-Colab-Runtime-Proxy-Token"
RECORD_MARK = "\x1eSORREL "
SORREL_DIR = Path(__file__).resolve().parents[2] / "Sorrel" / "sorrel"
FULL_SHA = re.compile(r"[0-9a-f]{40}")
GPU_ORDER = ("L4", "T4", "A100", "G4", "H100")
API_HOSTS = {"colaboratory.googleapis.com", "oauth2.googleapis.com"}
STATES = ("signed_out", "connect", "connecting", "loading", "ready", "session_ended", "error")
ENABLE_API = "https://console.cloud.google.com/apis/library/colaboratory.googleapis.com"
SIGN_IN_STEP = "Colab panel → Sign in to Google for Colab (or type /colab signin)"
WEIGHT_EXT = {".safetensors", ".bin", ".pt", ".pth", ".gguf", ".ckpt", ".onnx", ".h5", ".msgpack", ".npz"}
RFC3339 = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)$")


def parse_rfc3339(value: str) -> float:
    """Google timestamps can carry nanoseconds ("...:00.123456789Z"); Python's parser takes at most microseconds."""
    m = RFC3339.fullmatch(str(value).strip())
    if not m:
        raise ValueError(f"not an RFC 3339 time: {value!r}")
    whole, fraction, zone = m.groups()
    text = whole + (f".{(fraction + '000000')[:6]}" if fraction else "") + ("+00:00" if zone == "Z" else zone)
    return datetime.fromisoformat(text).timestamp()


class _ColabCallbackHandler(BaseHTTPRequestHandler):
    """Google's redirect back to this laptop after you approve Colab access (same checks as the Gmail sign-in)."""

    def setup(self) -> None:
        self.request.settimeout(2)
        super().setup()

    def log_message(self, *_args) -> None:
        pass  # the URL carries an authorization code

    def do_GET(self) -> None:
        try:
            path = urlsplit(self.path)
            values = parse_qs(path.query, max_num_fields=16)
            state, code, denied = (values.get(key, []) for key in ("state", "code", "error"))
            valid = (path.path == "/" and len(state) == 1 and len(code) + len(denied) == 1
                     and (not code or len(code[0]) <= 4096)
                     and secrets.compare_digest(state[0].encode(), self.server.state.encode())
                     and self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}")
        except ValueError:
            valid = False
        if valid:
            self.server.code = code[0] if code else ""
            self.server.denied = denied[0] if denied else ""
            message = b"Google Colab sign-in finished. Return to Shared Canvas: its Colab panel shows whether it connected."
        else:
            message = b"This Google sign-in did not match the current Shared Canvas request."
        self.send_response(200 if valid else 400)
        for header, value in (("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(message))),
                              ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"), ("X-Content-Type-Options", "nosniff")):
            self.send_header(header, value)
        self.end_headers()
        self.wfile.write(message)


class _ColabCallback(_Callback):
    def __init__(self, state: str) -> None:
        HTTPServer.__init__(self, ("127.0.0.1", 0), _ColabCallbackHandler)
        self.state = state
        self.code: str | None = None
        self.denied = ""
        self.cancelled = False


class ColabError(Exception):
    def __init__(self, message: str, recover: str = "", lost: bool = False) -> None:
        super().__init__(message)
        self.recover = recover
        self.lost = lost  # the runtime is gone (not merely an expired token)


HF_METADATA = re.compile(r"/api/models(?:/[\w.-]+/[\w.-]+(?:/revision/[\w.-]+)?)?/?")


class DesktopWeightGuard:
    """Every request this client makes goes through here. Hub downloads, and any host other than Google's Colab
    API, Google sign-in and the assigned runtime, are refused. The laptop can't fetch a weight file even by
    mistake. The one Hugging Face exception is model *metadata* (GET /api/models/<repo>: size, type, pinned commit),
    which is how a model is chosen; /resolve/ and every other file path stay blocked. `blocked` counts refusals."""

    def __init__(self) -> None:
        self.runtime_hosts: set[str] = set()
        self.blocked: list[str] = []
        self.bytes_in = 0

    async def request(self, request: httpx.Request) -> None:
        host = request.url.host
        if host == "huggingface.co" and request.method == "GET" and HF_METADATA.fullmatch(request.url.path):
            return
        if host not in API_HOSTS and host not in self.runtime_hosts:
            self.blocked.append(f"{host}{request.url.path[:60]}")
            raise ColabError(f"Shared Canvas refused a desktop request to {host}: model files stay on the Hub and in Colab.")

    async def response(self, response: httpx.Response) -> None:
        self.bytes_in += int(response.headers.get("content-length") or 0)


GUARD = DesktopWeightGuard()


def _client(timeout: float = 30) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, trust_env=False,
                             event_hooks={"request": [GUARD.request], "response": [GUARD.response]})


# -- credentials (DPAPI) ---------------------------------------------------------------------------------------------

class Credentials:
    """Google OAuth client + refresh token, and the two Hugging Face tokens, encrypted for this Windows user."""

    def __init__(self, path: Path, gmail_store: Path | None = None) -> None:
        self.path, self.gmail_store = path, gmail_store
        self._data: dict | None = None
        self._access: tuple[str, float] | None = None
        self._callback: _Callback | None = None
        self.connecting: asyncio.Task | None = None
        self.problem = ""

    def _stamp(self) -> float | None:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None

    def load(self) -> dict:
        # Re-read when the file changed underneath us (save_hf_tokens.py writes it), so a later save here never
        # writes an old copy back over a token saved from outside the app.
        stamp = self._stamp()
        if self._data is None or stamp != getattr(self, "_loaded_stamp", None):
            try:
                self._data = json.loads(_protect(self.path.read_bytes(), encrypt=False))
            except FileNotFoundError:
                self._data = {}
            self._loaded_stamp = stamp
        return self._data

    def save(self, **changes) -> None:
        data = {**self.load(), **changes}
        data = {k: v for k, v in data.items() if v not in (None, "")}
        save_protected(self.path, data)
        self._data, self._loaded_stamp = data, self._stamp()

    def client(self) -> dict | None:
        """The Desktop OAuth client: one chosen for Colab, else the one already set up for Gmail."""
        if self.load().get("client"):
            return self.load()["client"]
        if self.gmail_store and self.gmail_store.exists():
            with contextlib.suppress(Exception):
                return json.loads(_protect(self.gmail_store.read_bytes(), encrypt=False)).get("client")
        return None

    def configure(self, raw: bytes) -> None:
        try:
            desktop = json.loads(raw)["installed"]
            client = {"client_id": str(desktop["client_id"]), "client_secret": str(desktop["client_secret"])}
        except (ValueError, KeyError, TypeError) as e:
            raise ColabError("Choose a Google OAuth client JSON created for a Desktop app.") from e
        self.save(client=client, project=desktop.get("project_id"))

    def status(self) -> dict:
        d = self.load()
        return {"oauth_client": bool(self.client()), "signed_in": bool(d.get("refresh")), "account": d.get("account", ""),
                "hf_read_token": bool(d.get("hf_read")), "hf_write_token": bool(d.get("hf_write")),
                "connecting": bool(self.connecting and not self.connecting.done()), "problem": self.problem,
                "project": d.get("project")}

    def begin(self) -> str:
        client = self.client()
        if not client:
            raise ColabError("Add a Google Desktop OAuth client first (the same one Gmail uses works).",
                             "Colab panel → Google sign-in → Choose OAuth client JSON")
        if self.connecting and not self.connecting.done():
            self.cancel()  # a new click replaces a sign-in page that was closed or lost
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        callback = _ColabCallback(state)
        self._callback = callback
        redirect = f"http://127.0.0.1:{callback.server_port}/"
        self.problem = ""
        self.connecting = asyncio.create_task(self._finish(callback, redirect, verifier, client))
        return AUTH_URL + "?" + urlencode({
            "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
            "scope": f"openid email {SCOPE}", "access_type": "offline", "prompt": "consent select_account",
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})

    async def _finish(self, callback: _Callback, redirect: str, verifier: str, client: dict) -> None:
        try:
            code = await asyncio.to_thread(callback.wait)
            if callback.cancelled and self._callback is not callback:
                return  # replaced by a newer sign-in
            if not code:
                raise ColabError("Google sign-in was cancelled or expired.")
            async with _client() as http:
                r = await http.post(TOKEN_URL, data={**client, "grant_type": "authorization_code", "code": code,
                                                     "redirect_uri": redirect, "code_verifier": verifier})
            if not r.is_success:
                raise ColabError("Google declined the sign-in. Check the OAuth client, then try again.")
            token = r.json()
            if SCOPE not in str(token.get("scope", "")).split():
                raise ColabError("Google did not grant Colab access. Approve the Colab permission when asked.")
            account = ""
            if token.get("id_token"):
                with contextlib.suppress(Exception):
                    part = token["id_token"].split(".")[1]
                    account = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("email", "")
            self.save(refresh=token.get("refresh_token") or self.load().get("refresh"), account=account)
            self._access = (token["access_token"], time.monotonic() + int(token.get("expires_in", 3600)) - 60)
        except ColabError as e:
            self.problem = str(e)
        except (httpx.HTTPError, OSError, ValueError, KeyError, GmailError):
            self.problem = "Could not finish Google sign-in. Try again."
        finally:
            if self._callback is callback:
                self._callback = None

    def cancel(self) -> None:
        if self._callback:
            self._callback.cancelled = True

    def sign_out(self) -> None:
        self._access = None
        self.save(refresh=None, account=None)
        self.load().pop("refresh", None)
        self.load().pop("account", None)

    async def access_token(self) -> str:
        """A fresh Google access token. Refreshing is silent; only a revoked sign-in needs you."""
        if self._access and self._access[1] > time.monotonic():
            return self._access[0]
        refresh, client = self.load().get("refresh"), self.client()
        if not refresh or not client:
            raise ColabError("Sign in to Google for Colab first.", SIGN_IN_STEP)
        try:
            async with _client() as http:
                r = await http.post(TOKEN_URL, data={**client, "grant_type": "refresh_token", "refresh_token": refresh})
        except httpx.HTTPError as e:
            raise ColabError(f"Couldn't reach Google sign-in ({type(e).__name__}).", "Check the internet connection, then retry") from e
        if r.status_code in (400, 401):
            raise ColabError("Your Google sign-in for Colab expired or was revoked (Testing-mode apps expire after 7 days).", SIGN_IN_STEP)
        r.raise_for_status()
        token = r.json()
        self._access = (token["access_token"], time.monotonic() + int(token.get("expires_in", 3600)) - 60)
        return self._access[0]

    def hf(self, kind: str) -> str:
        token = self.load().get(f"hf_{kind}")
        if not token:
            raise ColabError(f"Add your Hugging Face {'read-only' if kind == 'read' else 'write'} token in the Colab panel.",
                             "Colab panel → Hugging Face tokens")
        return token


# -- Colab runtime API ------------------------------------------------------------------------------------------------

def _api_error(r: httpx.Response) -> ColabError:
    try:
        err = r.json().get("error", {})
    except ValueError:
        err = {}
    status, message = err.get("status", ""), err.get("message", r.text[:300])
    reasons = {d.get("reason") for d in err.get("details", []) if isinstance(d, dict)}
    if "SERVICE_DISABLED" in reasons or "has not been used" in message or "is disabled" in message:
        return ColabError("The Colab API is not enabled in your Google Cloud project.",
                          f"Open {ENABLE_API}, choose the project of your OAuth client, click Enable, then Reconnect.")
    if r.status_code == 403:
        return ColabError(f"Google refused Colab runtime access: {message}",
                          "Make sure this Google account has Colab access (the runtime API may require an eligible "
                          "Colab subscription or allowlisting), then Reconnect.")
    if r.status_code == 429 or status == "RESOURCE_EXHAUSTED":
        return ColabError("Colab has no capacity for that runtime right now, or your compute units are used up.",
                          "Check Colab compute units at https://colab.research.google.com/signup, wait a few minutes or "
                          "pick another GPU in the Colab panel, then Reconnect. Your chat is kept.")
    if r.status_code == 404:
        return ColabError("The Colab runtime no longer exists.", "Reconnect", lost=True)
    return ColabError(f"Colab API error {r.status_code}: {message}", "Reconnect")


class RuntimeAPI:
    def __init__(self, creds: Credentials) -> None:
        self.creds = creds

    async def _call(self, method: str, path: str, **kw) -> dict:
        token = await self.creds.access_token()
        try:
            async with _client(kw.pop("timeout", 30)) as http:
                r = await http.request(method, API + path, headers={"Authorization": f"Bearer {token}"}, **kw)
        except httpx.HTTPError as e:
            raise ColabError(f"Couldn't reach Google's Colab API ({type(e).__name__}).", "Check the internet connection, then retry") from e
        if not r.is_success:
            raise _api_error(r)
        return r.json() if r.content else {}

    async def subscription(self) -> dict:
        return await self._call("GET", "/v1beta/subscription")

    async def specs(self) -> list[dict]:
        return (await self._call("GET", "/v1beta/runtimespecs")).get("runtimeSpecs", [])

    async def list(self) -> list[dict]:
        return (await self._call("GET", "/v1beta/runtimes")).get("runtimes", [])

    async def get(self, name: str) -> dict:
        return await self._call("GET", f"/v1beta/{name}")

    async def delete(self, name: str) -> None:
        """Ends the runtime. A runtime that is already gone counts as stopped; any other failure is raised, so the
        app never claims the GPU stopped while it is still using compute units."""
        try:
            op = await self._call("DELETE", f"/v1beta/{name}", params={"allowMissing": "true"})
        except ColabError as e:
            if e.lost:
                return
            raise
        if op.get("name") and not op.get("done"):
            op = await self.wait(op["name"], 120)
        if op.get("error"):
            raise ColabError(f"Colab didn't stop the runtime: {op['error'].get('message', '')}", "Try Stop GPU runtime again")

    async def create(self, key: dict) -> dict:
        op = await self._call("POST", "/v1beta/runtimes", params={"runtimeId": RUNTIME_ID, "requestId": str(uuid.uuid4())},
                              json={"runtimeSpec": key})
        if not op.get("done"):
            op = await self.wait(op["name"], 600)
        if op.get("error"):
            raise ColabError(f"Colab could not start the runtime: {op['error'].get('message', '')}",
                             "Try another GPU type in the Colab panel, or Reconnect later. Your chat is kept.")
        return op.get("response") or await self.get(f"runtimes/{RUNTIME_ID}")

    async def wait(self, op_name: str, seconds: int) -> dict:
        """operations.wait is best-effort and may return at once, so polls back off; a 429 here means "slow down",
        not "no capacity"."""
        deadline, attempt = time.monotonic() + seconds, 0
        while True:
            try:
                op = await self._call("GET", f"/v1/{op_name}:wait", params={"timeout": "30s"}, timeout=45)
            except ColabError as e:
                if "capacity" not in str(e) or time.monotonic() > deadline:
                    raise
                op = {"done": False}
            if op.get("done") or time.monotonic() > deadline:
                return op
            attempt += 1
            await asyncio.sleep(min(2 ** attempt, 10))


def choose_spec(specs: list[dict], prefer: str = "") -> dict:
    gpus = [s["key"] for s in specs if s.get("eligible") and s.get("key", {}).get("variant") == "VARIANT_GPU"]
    if not gpus:
        raise ColabError("No Colab GPU runtime is available to this account right now.",
                         "Check your Colab plan and compute units at https://colab.research.google.com/signup, then Reconnect.")
    order = ([prefer] if prefer else []) + list(GPU_ORDER)
    gpus.sort(key=lambda k: (order.index(k["accelerator"]) if k["accelerator"] in order else 99, k.get("shape") != "SHAPE_STANDARD"))
    return gpus[0]


# -- Jupyter kernel over the runtime proxy ----------------------------------------------------------------------------

class KernelGone(ColabError):
    """The runtime is alive but the app's kernel (or its Jupyter session) no longer exists."""


class Kernel:
    def __init__(self, session: "ColabSession", kernel_id: str, url: str = "") -> None:
        self.session, self.id, self.url = session, kernel_id, url
        self.ws = None
        self.lock = asyncio.Lock()
        self.client_session = uuid.uuid4().hex

    async def _socket(self):
        import websockets
        if self.ws is not None and self.ws.state.name == "OPEN" and time.time() < self.session.token_expires - 120:
            return self.ws
        await self.close()  # reopen with a refreshed proxy token before the old one expires
        for attempt in (1, 2):
            url, token = await self.session.connection()
            if urlsplit(url).hostname not in GUARD.runtime_hosts:
                raise ColabError("refusing a websocket to an unexpected host")
            ws_url = re.sub(r"^http", "ws", url.rstrip("/")) + f"/api/kernels/{self.id}/channels?session_id={self.client_session}"
            try:
                self.ws = await websockets.connect(ws_url, additional_headers={PROXY_HEADER: token}, max_size=2**24,
                                                   open_timeout=30, ping_interval=20)
                return self.ws
            except websockets.exceptions.InvalidStatus as e:
                status = getattr(getattr(e, "response", None), "status_code", 0)
                if status in (401, 403, 404) and attempt == 1:
                    self.session.token_expires = 0  # an expired proxy token can also answer 404: refresh once
                    continue
                if status == 404:
                    raise KernelGone("The app's Colab kernel no longer exists.", "Reconnect") from e
                raise ColabError(f"The Colab runtime refused the connection (HTTP {status}).", "Reconnect") from e
            except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as e:
                raise ColabError(f"Couldn't open the Colab kernel connection ({type(e).__name__}).", "Retry") from e

    async def _state(self) -> str:
        """busy / idle / starting, or raises KernelGone: asked over REST when the websocket has been quiet."""
        try:
            info = await self.session._jupyter("GET", f"/api/kernels/{self.id}")
        except ColabError as e:
            if e.lost:
                raise KernelGone("The app's Colab kernel no longer exists.", "Reconnect") from e
            raise
        return str(info.get("execution_state", ""))

    async def execute(self, code: str, on_record=None, timeout: float = 600) -> list[dict]:
        """Runs code in the kernel; returns RECORD_MARK records (each also passed to on_record as it arrives).
        A quiet socket is not a failure: every minute of silence the kernel is asked over REST whether it's still
        busy, and only the caller's real deadline ends the wait. An exception from on_record (for example the
        person's reply-token limit) propagates unchanged, and the kernel is interrupted so the GPU stops working."""
        import websockets
        async with self.lock:
            ws = await self._socket()
            msg_id = uuid.uuid4().hex
            await ws.send(json.dumps({
                "header": {"msg_id": msg_id, "username": "shared-canvas", "session": self.client_session,
                           "msg_type": "execute_request", "version": "5.3", "date": ""},
                "parent_header": {}, "metadata": {}, "channel": "shell", "buffers": [],
                "content": {"code": code, "silent": False, "store_history": False, "user_expressions": {},
                            "allow_stdin": False, "stop_on_error": True}}))
            records, pending, error, finished = [], "", None, False
            deadline = time.monotonic() + timeout
            try:
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise ColabError("The Colab runtime took too long to answer.", "Retry")
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=min(left, 60))
                    except asyncio.TimeoutError:
                        if await self._state() == "idle":
                            raise ColabError("The connection to Colab dropped mid-reply.", "Retry")
                        continue  # still busy (a long load, training or prompt): keep waiting
                    except websockets.exceptions.ConnectionClosed as e:
                        raise ColabError("The connection to Colab dropped mid-reply.", "Retry") from e
                    msg = json.loads(raw)
                    if (msg.get("parent_header") or {}).get("msg_id") != msg_id:
                        continue
                    kind = msg.get("msg_type") or msg.get("header", {}).get("msg_type")
                    content = msg.get("content", {})
                    if kind == "stream" and content.get("name") == "stdout":
                        pending += content.get("text", "")
                        *lines, pending = pending.split("\n")
                        for line in lines:
                            if line.startswith(RECORD_MARK):
                                rec = json.loads(line[len(RECORD_MARK):])
                                records.append(rec)
                                if on_record:
                                    await on_record(rec)
                    elif kind == "error":
                        error = f"{content.get('ename')}: {content.get('evalue')}"[:400]
                    elif kind == "status" and content.get("execution_state") == "idle":
                        finished = True
                        break
            finally:
                if not finished:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(self.interrupt(), 10)
            if error and not records:
                raise ColabError(f"The Colab kernel reported {error}", "Reconnect")
            return records

    async def interrupt(self) -> None:
        await self.session._jupyter("POST", f"/api/kernels/{self.id}/interrupt")

    async def close(self) -> None:
        if self.ws is not None:
            with contextlib.suppress(Exception):
                await self.ws.close()
        self.ws = None


def package_zip_b64() -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for py in sorted(SORREL_DIR.glob("*.py")):
            z.write(py, f"sorrel/{py.name}")
    return base64.b64encode(buf.getvalue()).decode()


BOOTSTRAP = """
if globals().get('_SORREL_PKG') != '{digest}':
    import base64 as _b, io as _io, sys as _s, zipfile as _z, os as _o
    _o.makedirs('/content/sorrel_pkg', exist_ok=True)
    _z.ZipFile(_io.BytesIO(_b.b64decode('{pkg}'))).extractall('/content/sorrel_pkg')
    if '/content/sorrel_pkg' not in _s.path: _s.path.insert(0, '/content/sorrel_pkg')
    for _m in [m for m in _s.modules if m == 'sorrel' or m.startswith('sorrel.')]: del _s.modules[_m]
    from sorrel.hub import configure_vm_cache as _cvc; _cvc()
    from sorrel.serve import sorrel_call
    _SORREL_PKG = '{digest}'
"""


def bootstrap_code() -> str:
    pkg = package_zip_b64()
    return BOOTSTRAP.format(pkg=pkg, digest=hashlib.sha256(pkg.encode()).hexdigest()[:16])


def call_code(payload: dict) -> str:
    """The ONLY code shape sent for requests: a fixed call whose argument is base64 (no quote can break out)."""
    return f"sorrel_call('{base64.b64encode(json.dumps(payload).encode()).decode()}')"


# -- releases (lightweight IDs only) ----------------------------------------------------------------------------------

class Releases:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = json.loads(path.read_text("utf-8")) if path.exists() else {"releases": [], "active": None, "history": []}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), "utf-8")
        tmp.replace(self.path)

    KINDS = {"scratch", "adapter", "rsi-child", "hf"}

    def add(self, entry: dict) -> dict:
        """A Sorrel release (repo + variant folder + commit) or, with kind "hf", any Hugging Face model (repo + commit)."""
        repo, rev, variant = str(entry.get("repo", "")), str(entry.get("revision", "")), str(entry.get("variant", "") or "")
        kind = str(entry.get("kind") or "scratch")
        if kind not in self.KINDS:
            raise ColabError(f"Unknown release kind {kind!r}.")
        bad_variant = (not re.fullmatch(r"[\w.-]+(?:/[\w.-]+){0,3}", variant) or ".." in variant) if kind != "hf" else bool(variant)
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not FULL_SHA.fullmatch(rev) or bad_variant:
            raise ColabError("A release needs repo (user/name), a full 40-character revision and (for Sorrel releases) a variant.")
        rid = f"{variant}@{rev}" if kind != "hf" else f"{repo}@{rev}"
        vision = bool(entry.get("vision"))
        item = {"id": rid, "repo": repo, "revision": rev, "variant": variant,
                "label": str(entry.get("label") or variant or repo)[:80], "kind": kind,
                "abilities": [str(a)[:80] for a in entry.get("abilities", [])][:12],
                "capabilities": entry.get("capabilities") or {"text": "untested", "tools": "untested", "vision": "untested" if vision else "no"},
                "scores": entry.get("scores") or {}, "parent": entry.get("parent"), "added": time.time(),
                **{k: entry[k] for k in ("params", "pipeline_tag", "license", "gated", "trust_remote_code", "vision") if k in entry}}
        self.data["releases"] = [r for r in self.data["releases"] if r["id"] != rid] + [item]
        if not self.data["active"]:
            self.use(rid)
        self._save()
        return item

    def get(self, rid: str) -> dict:
        for r in self.data["releases"]:
            if r["id"] == rid:
                return r
        raise ColabError(f"Unknown release {rid}")

    def use(self, rid: str) -> dict:
        r = self.get(rid)
        if self.data["active"] and self.data["active"] != rid:
            self.data["history"].append(self.data["active"])
        self.data["active"] = rid
        self._save()
        return r

    def rollback(self) -> dict:
        while self.data["history"]:
            prev = self.data["history"].pop()
            if any(r["id"] == prev for r in self.data["releases"]):
                self.data["active"] = prev
                self._save()
                return self.get(prev)
        raise ColabError("There is no earlier release to roll back to.")

    def remove(self, rid: str) -> dict:
        """Forgets a release or model here (nothing is deleted on the Hub). The active one can't be removed."""
        item = self.get(rid)
        if self.data["active"] == rid:
            raise ColabError("That's the active model. Use another one first, then remove this.")
        self.data["releases"] = [r for r in self.data["releases"] if r["id"] != rid]
        self.data["history"] = [h for h in self.data["history"] if h != rid]
        self._save()
        return item

    def mark(self, rid: str, capability: str, result: str) -> None:
        with contextlib.suppress(ColabError):
            self.get(rid).setdefault("capabilities", {})[capability] = result
            self._save()

    def compare(self, a: str, b: str) -> dict:
        ra, rb = self.get(a), self.get(b)
        keys = sorted(set(ra["scores"]) | set(rb["scores"]))
        return {"a": ra, "b": rb, "rows": [{"metric": k, "a": ra["scores"].get(k), "b": rb["scores"].get(k)} for k in keys]}

    @property
    def active(self) -> dict | None:
        rid = self.data["active"]
        return next((r for r in self.data["releases"] if r["id"] == rid), None)


# -- the session ------------------------------------------------------------------------------------------------------

class ColabSession:
    def __init__(self, root: Path | None = None) -> None:
        root = root or localai.data_root()
        self.root = root
        self._weights: tuple[float, dict] | None = None
        self.creds = Credentials(root / "colab.dpapi", root / "gmail.dpapi")
        self.releases = Releases(root / "colab" / "releases.json")
        self.api = RuntimeAPI(self.creds)
        self.state = "connect" if self.creds.load().get("refresh") else "signed_out"
        self.detail = ""
        self.recover = ""
        self.runtime: dict | None = None
        self.token_expires = 0.0
        self.kernel: Kernel | None = None
        self.rsi_kernel: Kernel | None = None
        self.loaded: dict | None = None
        self.gpu: dict = {}
        self.prefer_gpu = ""
        self.lock = asyncio.Lock()
        self.events: list[dict] = []
        self.listeners: list = []
        self.latency: list[dict] = []
        self.rsi: dict = {"running": False, "log": [], "result": None}
        self.token_refreshes = 0
        self.on_models_changed = None  # async callable: makes the open app's model list refresh

    # status ---------------------------------------------------------------------------------------------------------
    def current_state(self) -> str:
        """'signed_out' turns into 'connect' as soon as a Google sign-in is saved (and back after signing out)."""
        signed_in = bool(self.creds.load().get("refresh"))
        if self.state == "signed_out" and signed_in:
            self.state = "connect"
        elif self.state == "connect" and not signed_in:
            self.state = "signed_out"
        return self.state

    def desktop_weights(self) -> dict:
        """Measured, not assumed: weight-type files in this app's Colab folder and in this laptop's Hugging Face cache
        for each release's repo. The Sorrel path never writes any, so this stays 0."""
        if self._weights and time.monotonic() - self._weights[0] < 10:
            return self._weights[1]
        try:
            from huggingface_hub import constants
            hub = Path(constants.HF_HUB_CACHE)
        except Exception:
            hub = Path.home() / ".cache" / "huggingface" / "hub"
        roots = {self.root / "colab"} | {hub / ("models--" + r["repo"].replace("/", "--")) for r in self.releases.data["releases"]}
        found = [p for root in roots if root.exists() for p in root.rglob("*") if p.is_file() and p.suffix.lower() in WEIGHT_EXT]
        result = {"weight_bytes": sum(p.stat().st_size for p in found), "weight_files": [str(p) for p in found][:20],
                  "checked": sorted(str(r) for r in roots), "blocked_requests": len(GUARD.blocked)}
        self._weights = (time.monotonic(), result)
        return result

    def describe(self) -> dict:
        self.current_state()
        label = {"signed_out": "Connect", "connect": "Connect", "connecting": "Connecting", "loading": "Loading model",
                 "ready": "Ready", "session_ended": "Session ended", "error": "Reconnect"}[self.state]
        return {"state": self.state, "label": label, "detail": self.detail, "recover": self.recover,
                "runtime": (self.runtime or {}).get("name"), "gpu": self.gpu, "loaded": self.loaded,
                "active": self.releases.active, "releases": self.releases.data["releases"],
                "history": self.releases.data["history"], "credentials": self.creds.status(),
                "latency": self.latency[-6:], "token_refreshes": self.token_refreshes,
                "rsi": {k: v for k, v in self.rsi.items() if k != "task"},
                "experiment": self._experiment(),
                "desktop": self.desktop_weights()}

    async def _set(self, state: str, detail: str = "", recover: str = "") -> None:
        changed = state != self.state
        self.state, self.detail, self.recover = state, detail, recover
        self.events.append({"t": time.time(), "state": state, "detail": detail})
        self.events = self.events[-50:]
        for fn in list(self.listeners):
            with contextlib.suppress(Exception):
                await fn(self.describe())
        if changed and state in ("ready", "session_ended", "error"):
            await self._models_changed()  # the picker shows which release is loaded and whether Colab is reachable

    # runtime proxy --------------------------------------------------------------------------------------------------
    async def connection(self) -> tuple[str, str]:
        """URL + proxy token, refreshed via runtimes.get before it expires (a token refresh, not a reconnect)."""
        if not self.runtime:
            raise ColabError("No Colab runtime is connected.", "Connect", lost=True)
        if time.time() > self.token_expires - 120:
            self.runtime = await self.api.get(self.runtime["name"])
            self._take(self.runtime)
            self.token_refreshes += 1
        info = self.runtime["connectionInfo"]
        return info["url"], info["token"]

    def _take(self, runtime: dict) -> None:
        info = runtime.get("connectionInfo") or {}
        if not info.get("url") or not info.get("token"):
            raise ColabError("Colab returned a runtime without connection details.", "Reconnect")
        GUARD.runtime_hosts.add(urlsplit(info["url"]).hostname)
        try:
            self.token_expires = parse_rfc3339(info["expireTime"])
        except (KeyError, ValueError):
            self.token_expires = time.time() + 600  # unknown expiry: re-check through runtimes.get in a few minutes

    async def _jupyter(self, method: str, path: str, **kw) -> dict:
        async def send() -> httpx.Response:
            url, token = await self.connection()
            try:
                async with _client(60) as http:
                    return await http.request(method, url.rstrip("/") + path, headers={PROXY_HEADER: token}, **kw)
            except httpx.HTTPError as e:
                raise ColabError(f"Couldn't reach the Colab runtime ({type(e).__name__}).", "Retry") from e

        r = await send()
        if r.status_code in (401, 403, 404) and not path.startswith("/api/sessions"):
            self.token_expires = 0  # an expired proxy token can answer 401/403 (or 404): refresh it once
            r = await send()
        if r.status_code in (404, 502, 503) and path.startswith("/api/kernels"):
            raise ColabError("The app's Colab kernel is gone.", "Reconnect", lost=True)
        if not r.is_success:
            raise ColabError(f"The Colab runtime answered HTTP {r.status_code}.", "Reconnect")
        return r.json() if r.content else {}

    async def runtime_alive(self) -> bool:
        if not self.runtime:
            return False
        try:
            self.runtime = await self.api.get(self.runtime["name"])
            self._take(self.runtime)
            return True
        except ColabError as e:
            if e.lost:
                return False
            raise

    # connect / load -------------------------------------------------------------------------------------------------
    def _load_payload(self, rel: dict) -> dict:
        payload = {"op": "load", "id": f"load-{uuid.uuid4().hex[:8]}", "repo": rel["repo"], "revision": rel["revision"],
                   "variant": rel.get("variant", ""), "hf_read_token": self.creds.hf("read")}
        if rel.get("kind") == "hf":
            payload.update(kind="hf", params=rel.get("params"), pipeline_tag=rel.get("pipeline_tag"),
                           trust_remote_code=bool(rel.get("trust_remote_code")))
        return payload

    async def connect(self, release_id: str | None = None) -> dict:
        async with self.lock:
            rel = self.releases.get(release_id) if release_id else self.releases.active
            if not rel:
                raise ColabError("Add a Sorrel release or a Hugging Face model first.", "Colab panel → Releases, or /colab model <name>")
            if not self.creds.load().get("refresh"):
                raise ColabError("Sign in to Google for Colab first.", SIGN_IN_STEP)
            if release_id:
                self.releases.use(release_id)
            try:
                await self._set("connecting", "Asking Colab for a GPU runtime")
                await self.creds.access_token()
                existing = next((r for r in await self.api.list() if r.get("name", "").endswith("/" + RUNTIME_ID)), None)
                created = False
                if existing:
                    self.runtime = await self.api.get(existing["name"])
                else:
                    spec = choose_spec(await self.api.specs(), self.prefer_gpu)
                    await self._set("connecting", f"Starting a {spec['accelerator']} runtime")
                    self.runtime = await self.api.create(spec)
                    created = True
                    if "connectionInfo" not in self.runtime:
                        self.runtime = await self.api.get(self.runtime.get("name") or f"runtimes/{RUNTIME_ID}")
                self._take(self.runtime)
                url = self.runtime["connectionInfo"]["url"]
                if created or (self.kernel and self.kernel.url != url):
                    await self._drop()  # kernels belong to the runtime they were opened on
                self.gpu = {"accelerator": (self.runtime.get("runtimeSpec") or {}).get("accelerator")}
                found = await self._owned_kernel("sharedcanvas-chat.ipynb")  # looked up every time: cheap, never stale
                if not self.kernel or self.kernel.id != found.id:
                    if self.kernel:
                        await self.kernel.close()
                    self.kernel = found
                await self.kernel.execute(bootstrap_code(), timeout=300)
                await self._set("loading", f"Loading {rel['label']} on the Colab GPU")
                out = await self.kernel.execute(call_code(self._load_payload(rel)), timeout=3600)
                result = next((r for r in reversed(out) if r.get("type") in ("loaded", "error")), None) \
                    or {"type": "error", "error": "no answer from the runtime"}
                if result.get("type") != "loaded":
                    raise ColabError(result.get("error", "the model did not load"), result.get("recover", "Reconnect"))
                self.loaded = {"release_id": result["release_id"], "revision": result["revision"], "seconds": result.get("seconds"),
                               "precision": result.get("precision"), "quantization": result.get("quantization"),
                               "context": result.get("context"), "kind": rel.get("kind", "scratch"),
                               "vision": bool(result.get("vision")), "parameters": result.get("parameters")}
                self.gpu = {"name": result.get("gpu"), "vram_total_gb": result.get("vram_total_gb"),
                            "vram_free_gb": result.get("vram_free_gb"), "accelerator": self.gpu.get("accelerator")}
                await self._set("ready", f"{rel['label']} on {result.get('gpu')}" + (f" ({result['quantization']})" if result.get("quantization") not in (None, "none", "16bit") else ""))
                return self.describe()
            except KernelGone as e:
                await self._drop()
                await self._set("error", str(e), e.recover)
                raise
            except ColabError as e:
                if e.lost:
                    await self._drop()
                await self._set("session_ended" if e.lost else "error", str(e), e.recover)
                raise
            except Exception as e:
                await self._drop()
                await self._set("error", f"{type(e).__name__}: {e}"[:300], "Reconnect")
                raise ColabError(str(e) or type(e).__name__, "Reconnect") from e

    async def _owned_kernel(self, path: str) -> Kernel:
        """The app's own kernel, found again by its Jupyter session path so a restart reuses it (one loaded model)."""
        url = (self.runtime or {}).get("connectionInfo", {}).get("url", "")
        for s in await self._jupyter("GET", "/api/sessions") or []:
            if s.get("path") == path and (s.get("kernel") or {}).get("id"):
                return Kernel(self, s["kernel"]["id"], url)
        made = await self._jupyter("POST", "/api/sessions", json={"path": path, "name": path, "type": "notebook",
                                                                  "kernel": {"name": "python3"}})
        return Kernel(self, made["kernel"]["id"], url)

    async def _drop(self) -> None:
        for k in (self.kernel, self.rsi_kernel):
            if k:
                await k.close()
        self.kernel = self.rsi_kernel = None
        self.loaded = None

    async def stop_runtime(self) -> dict:
        """Ends the app-owned GPU runtime (stops compute use). Chats and settings are untouched. It only says the runtime
        stopped once Google confirmed it; otherwise the runtime is kept so Stop can be tried again."""
        name = (self.runtime or {}).get("name") or f"runtimes/{RUNTIME_ID}"
        try:
            await self.api.delete(name)
        except ColabError as e:
            await self._set("error", f"Colab didn't confirm that the GPU runtime stopped: {e}", e.recover or "Try Stop GPU runtime again")
            raise
        await self._drop()
        self.runtime = None
        if self.rsi.get("running") or self._experiment().get("status") == "running":
            self._save_experiment(status="interrupted", stop_reason="the GPU runtime was stopped")
        await self._set("session_ended", "You stopped the Colab GPU runtime.", "Reconnect")
        return self.describe()

    # chat -----------------------------------------------------------------------------------------------------------
    async def chat(self, request: dict, on_delta=None) -> dict:
        """One reply from the loaded model. Exceptions raised by on_delta (such as the person's reply-token limit)
        propagate unchanged. A failure is only called "the runtime ended" when Google says the runtime is gone."""
        if self.state != "ready" or not self.kernel or not self.loaded:
            raise ColabError("The Colab session isn't ready.", "Reconnect", lost=self.state == "session_ended")
        request = {**request, "op": "chat", "revision": self.loaded["revision"]}
        started = time.time()

        async def record(rec: dict) -> None:
            if rec.get("type") == "delta" and on_delta:
                await on_delta(rec.get("text", ""))

        try:
            out = await self.kernel.execute(call_code(request), record, timeout=900)
        except KernelGone as e:
            await self._drop()
            await self._set("error", "The app's Colab kernel was closed (for example from Colab's Manage sessions).", "Reconnect")
            raise ColabError("The app's Colab kernel was closed.", "Reconnect") from e
        except ColabError as e:
            try:
                alive = await self.runtime_alive()
            except ColabError as check:
                raise check from e  # e.g. the Google sign-in expired: say that, and keep the loaded session
            if alive:
                raise
            await self._drop()
            await self._set("session_ended", "The Colab runtime ended. Your message is kept; Reconnect to retry it.", "Reconnect")
            raise ColabError("The Colab runtime ended.", "Reconnect", lost=True) from e
        result = next((r for r in reversed(out) if r.get("type") in ("done", "error")), None)
        if not result:
            raise ColabError("Colab returned no reply.", "Retry")
        if result["type"] == "error":
            if result.get("recover") == "reload":
                self.loaded = None
                await self._set("error", result["error"], "Reconnect")
            raise ColabError(result["error"], result.get("recover", "Retry"))
        self.latency.append({"seconds": round(time.time() - started, 3), "colab_seconds": result.get("timing", {}).get("seconds"),
                             "first_token": result.get("timing", {}).get("first_token_seconds"), "gpu": result.get("gpu"),
                             "release_id": result.get("release_id"), "duplicate": bool(result.get("duplicate"))})
        self.latency = self.latency[-50:]
        return result

    async def selftest(self) -> dict:
        """A real reply, a real tool request and (for vision models) a real picture on the loaded model.
        Capabilities turn on in the picker only when they pass."""
        if self.state != "ready" or not self.loaded:
            raise ColabError("Connect first.", "Connect")
        from .gateway.openai_compat import calls_from_text, split_think_tags
        rid, hf = self.loaded["release_id"], self.loaded.get("kind") in ("hf", "adapter")
        r1 = await self.chat({"id": f"selftest-{uuid.uuid4().hex[:8]}", "messages": [{"role": "user", "content": "hi"}]})
        ask = {"id": f"selftest-{uuid.uuid4().hex[:8]}", "messages": [{"role": "user", "content": "please start my stopwatch"}]}
        if hf:
            ask["tools"] = [{"type": "function", "function": {"name": "start_stopwatch", "description": "Start the in-app stopwatch.",
                                                              "parameters": {"type": "object", "properties": {}}}}]
        r2 = await self.chat(ask)
        if hf:
            visible, _ = split_think_tags(r2.get("content") or "")
            tools_ok = bool(calls_from_text(visible, {"start_stopwatch"}))
        else:
            tools_ok = any(c.get("name") == "start_stopwatch" for c in r2.get("tool_calls") or [])
        out = {"text": "passed" if split_think_tags(r1.get("content") or "")[0].strip() else "failed",
               "tools": "passed" if tools_ok else "failed",
               "replies": {"text": r1.get("content"), "tools": r2.get("tool_calls") or r2.get("content")}}
        if self.loaded.get("vision"):
            r3 = await self.chat({"id": f"selftest-{uuid.uuid4().hex[:8]}", "messages": [{"role": "user", "content": [
                {"type": "text", "text": "What single color fills this picture? Answer with one word."},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _solid_png((220, 20, 20))}}]}]})
            out["vision"] = "passed" if "red" in (r3.get("content") or "").lower() else "failed"
            out["replies"]["vision"] = r3.get("content")
        for cap in ("text", "tools", "vision"):
            if cap in out:
                self.releases.mark(rid, cap, out[cap])
        await self._models_changed()
        return out

    # any Hugging Face model -------------------------------------------------------------------------------------------
    async def add_hf_model(self, repo: str, trust_remote_code: bool = False) -> dict:
        """Registers any Hugging Face chat or vision model by repo id, pinned to its current commit. Only its metadata is
        read here; Colab downloads the weights into its own VM when the model is chosen."""
        repo = repo.strip().strip("/")
        if repo.startswith("https://huggingface.co/"):
            repo = "/".join(repo.removeprefix("https://huggingface.co/").split("/")[:2])
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ColabError("That doesn't look like a Hugging Face model name (owner/name).")
        info = await hf_model_info(repo, self.creds.load().get("hf_read"))
        sha, tag = info.get("sha"), info.get("pipeline_tag")
        if not FULL_SHA.fullmatch(sha or ""):
            raise ColabError(f"Hugging Face didn't return a commit for {repo}.")
        files = [s.get("rfilename", "") for s in info.get("siblings") or []]
        if files and not any(f.endswith((".safetensors", ".bin")) for f in files):
            raise ColabError(f"{repo} only has {'GGUF' if any(f.endswith('.gguf') for f in files) else 'non-transformers'} files.",
                             "Download GGUF models to this laptop from Models, or add the original (non-GGUF) model here")
        if tag not in CHAT_KINDS:
            raise ColabError(f"{repo} is a {tag or 'unlabelled'} model; the Colab chat runs text and vision chat models.",
                             "Pick a model tagged text-generation or image-text-to-text")
        params = (info.get("safetensors") or {}).get("total")
        license_ = (info.get("cardData") or {}).get("license")
        item = self.releases.add({"repo": repo, "revision": sha, "variant": "", "kind": "hf", "label": f"{repo} (Colab GPU)",
                                  "params": params, "pipeline_tag": tag, "license": license_, "gated": bool(info.get("gated")),
                                  "trust_remote_code": bool(trust_remote_code), "vision": tag == "image-text-to-text",
                                  "abilities": [tag or "text-generation"] + ([f"{params / 1e9:.1f}B parameters"] if params else [])})
        await self._models_changed()
        return item

    async def _models_changed(self) -> None:
        if self.on_models_changed:
            with contextlib.suppress(Exception):
                await self.on_models_changed()

    # improvement experiment -----------------------------------------------------------------------------------------
    def _experiment(self) -> dict:
        path = self.root / "colab" / "experiment.json"
        try:
            return json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_experiment(self, **fields) -> None:
        path = self.root / "colab" / "experiment.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({**self._experiment(), **fields, "updated": time.time()}, indent=1), "utf-8")
        tmp.replace(path)

    async def run_experiment(self, max_rounds: int = 2, gpu_minutes: float = 20, experiment: str = "", resume: bool = False) -> dict:
        if self.rsi.get("running"):
            raise ColabError("An improvement experiment is already running.")
        last = self._experiment()
        if resume:
            if not last.get("experiment") or last.get("status") == "finished":
                raise ColabError("There is no unfinished experiment to resume.")
            experiment = last["experiment"]
            rel = next((r for r in self.releases.data["releases"] if r["id"] == last.get("parent_release")), None) or self.releases.active
        else:
            rel = self.releases.active
        if not rel or self.state != "ready":
            raise ColabError("Connect to Colab with a release first; the experiment uses the same runtime.", "Connect")
        if rel.get("kind") not in ("scratch", "rsi-child"):
            raise ColabError("Improvement experiments run on Sorrel Tiny (from scratch) releases or their RSI children.",
                             "Use this release on a Sorrel release first")
        write = self.creds.hf("write")
        experiment = experiment or f"stopwatch-{time.strftime('%Y%m%d-%H%M%S')}"
        state = {"running": True, "experiment": experiment, "log": [], "result": None, "started": time.time(),
                 "parent_release": rel["id"]}
        self.rsi = state  # claimed before any await, so a double click can't start two experiments
        self._save_experiment(experiment=experiment, parent_release=rel["id"], status="running", started=time.time(),
                              max_rounds=max_rounds, gpu_minutes=gpu_minutes)
        try:
            found = await self._owned_kernel("sharedcanvas-rsi.ipynb")
            if not self.rsi_kernel or self.rsi_kernel.id != found.id:
                self.rsi_kernel = found
            await self.rsi_kernel.execute(bootstrap_code(), timeout=300)
        except Exception:
            state["running"] = False
            self._save_experiment(status="interrupted", stop_reason="the experiment kernel could not start")
            raise

        def register(child: dict, scores: dict) -> None:
            variant = child.get("variant") or f"experiments/{child.get('experiment', experiment)}/round-{child['round']}"
            rid = f"{variant}@{child['revision']}"
            if not FULL_SHA.fullmatch(str(child.get("revision", ""))) or any(r["id"] == rid for r in self.releases.data["releases"]):
                return
            self.releases.add({"repo": rel["repo"], "revision": child["revision"], "variant": variant, "kind": "rsi-child",
                               "label": f"Sorrel · {child.get('experiment', experiment)} round {child['round']}",
                               "scores": {k: v for k, v in scores.items() if v is not None}, "parent": rel["id"],
                               "abilities": rel.get("abilities", [])})

        async def progress(rec: dict) -> None:
            if rec.get("type") == "rsi_round" and rec.get("decision") == "accept" and rec.get("child"):
                register(rec["child"], {"stopwatch_success": rec.get("candidate_success"), "unintended_start_rate": rec.get("unintended")})
                await self._models_changed()
            if rec.get("stage") == "heartbeat" or rec.get("type") == "heartbeat":
                state["alive"] = time.time()
                return
            state["log"].append(rec)
            state["log"] = state["log"][-200:]
            for fn in list(self.listeners):
                with contextlib.suppress(Exception):
                    await fn(self.describe())

        async def work() -> None:
            try:
                out = await self.rsi_kernel.execute(call_code({
                    "op": "rsi", "sub": "run", "id": experiment, "experiment": experiment, "repo": rel["repo"],
                    "revision": rel["revision"], "variant": rel["variant"], "max_rounds": max_rounds,
                    "gpu_minutes": gpu_minutes, "hf_read_token": self.creds.hf("read"), "hf_write_token": write}),
                    progress, timeout=gpu_minutes * 60 + 1800)
                result = next((r for r in reversed(out) if r.get("type") in ("rsi_done", "error")), None) or {"type": "error", "error": "no result"}
                state["result"] = result
                for row in result.get("summary") or []:
                    if row.get("child"):
                        register({"revision": row["child"], "experiment": experiment, "round": row["round"]},
                                 {"stopwatch_success": row.get("candidate_success"), "unintended_start_rate": row.get("unintended")})
                self._save_experiment(status="finished" if result.get("type") == "rsi_done" else "interrupted",
                                      result_status=result.get("status"), stop_reason=result.get("stop_reason") or result.get("error"))
            except Exception as e:
                state["result"] = {"type": "error", "error": (str(e) or type(e).__name__)[:300]}
                self._save_experiment(status="interrupted", stop_reason=state["result"]["error"])
            finally:
                state["running"] = False
                await progress({"type": "rsi_finished"})
                await self._models_changed()

        state["task"] = asyncio.create_task(work())
        return self.describe()

    async def stop_experiment(self) -> dict:
        if not self.kernel:
            raise ColabError("Not connected.", "Connect")
        exp = self.rsi.get("experiment") or self._experiment().get("experiment", "")
        await self.kernel.execute(call_code({"op": "rsi", "sub": "stop", "id": "stop", "experiment": exp}), timeout=120)
        if not self.rsi.get("running"):
            self._save_experiment(status="interrupted", stop_reason="stopped on your command")
        return self.describe()


CHAT_KINDS = {"text-generation", "image-text-to-text", "text2text-generation", "conversational", "any-to-any", None}


async def hf_model_info(repo: str, token: str | None = None) -> dict:
    """Public model metadata from Hugging Face (no files). The request guard allows exactly this path."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with _client(20) as http:
            r = await http.get(f"https://huggingface.co/api/models/{repo}", headers=headers)
    except httpx.HTTPError as e:
        raise ColabError(f"Couldn't reach Hugging Face ({type(e).__name__}).", "Check the internet connection, then retry") from e
    if r.status_code in (401, 404):
        raise ColabError(f"Hugging Face has no model called {repo} (or it's private to another account).")
    if not r.is_success:
        raise ColabError(f"Hugging Face answered {r.status_code} for {repo}.", "Try again in a moment")
    return r.json()


def _solid_png(rgb: tuple[int, int, int], size: int = 64) -> str:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (size, size), rgb).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


SESSION: ColabSession | None = None


def session() -> ColabSession:
    global SESSION
    if SESSION is None:
        SESSION = ColabSession()
    return SESSION
