"""Desktop Gmail credentials and mailbox reads. Mail content is fetched on demand."""
from __future__ import annotations

import asyncio
import base64
import ctypes
from ctypes import wintypes
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import secrets
import sys
import time
from urllib.parse import parse_qs, quote, urlencode, urlsplit
import webbrowser

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import signin

READONLY = "https://www.googleapis.com/auth/gmail.readonly"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
PER_ACCOUNT = 10
MAIL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
EMAIL = re.compile(r"[^@\s]{1,128}@[^@\s]{1,128}")
PROJECT_ID = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
TESTER_HELP = "If Google says this app is in Testing, add the account under Google Auth Platform → Audience → Test users, then connect again."
MAIL_REQUEST = re.compile(
    r"^(?:(?:hey|hi|hello)[, ]+|(?:can|could|would|will) you |please )*"
    r"(?:find|search|look up|look (?:at|through)|show|check|list|read|scan|review)(?: me)? "
    r"(?:(?:my|the|a|an|for|all|latest|recent) )*(?P<flags>(?:(?:important|unread) )*)"
    r"(?:gmail(?: messages?)?|e-?mails?|inbox|mailbox)\b(?P<query>.*)$", re.I,
)


class GmailError(Exception):
    pass


class _CallbackHandler(BaseHTTPRequestHandler):
    def setup(self) -> None:
        self.request.settimeout(2)
        super().setup()

    def log_message(self, *_args) -> None:
        pass  # The URL carries an authorization code.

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
            message = b"Return to Shared Canvas to see whether your Gmail account connected."
        else:
            message = b"This Google sign-in did not match the current Shared Canvas request."
        self.send_response(200 if valid else 400)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(message)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(message)


class _Callback(HTTPServer):
    timeout = 0.5

    def __init__(self, state: str) -> None:
        super().__init__(("127.0.0.1", 0), _CallbackHandler)
        self.state = state
        self.code: str | None = None
        self.denied = ""
        self.cancelled = False

    def wait(self) -> str | None:
        deadline = time.monotonic() + 180
        with self:
            while self.code is None and not self.cancelled and time.monotonic() < deadline:
                self.handle_request()
        return self.code


def _protect(data: bytes, *, encrypt: bool) -> bytes:
    if sys.platform != "win32":
        raise GmailError("Gmail credentials need the Windows desktop app.")

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    local_free = ctypes.WinDLL("kernel32").LocalFree
    local_free.argtypes, local_free.restype = [ctypes.c_void_p], ctypes.c_void_p
    operation = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    operation.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(data)
    original = Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    result = Blob()
    if not operation(ctypes.byref(original), None, None, None, None, 1, ctypes.byref(result)):
        raise GmailError("Windows could not unlock the Gmail credentials for this user.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        local_free(result.data)


def save_protected(path: Path, data: dict) -> None:
    encrypted = _protect(json.dumps(data, ensure_ascii=False).encode("utf-8"), encrypt=True)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(encrypted)
        temporary.replace(path)
    except OSError as error:
        raise GmailError("Shared Canvas could not save your Gmail data.") from error


class Gmail:
    def __init__(self, path: Path, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.path, self.transport = path, transport
        self._data: dict | None = None
        self._access: dict[str, tuple[str, float]] = {}
        self._searches = asyncio.Lock()
        self._connection: asyncio.Task | None = None
        self._callback: _Callback | None = None
        self.problem = ""

    def _load(self) -> dict:
        if self._data is None:
            try:
                self._data = json.loads(_protect(self.path.read_bytes(), encrypt=False))
            except FileNotFoundError:
                self._data = {"client": None, "accounts": {}}
            except (OSError, ValueError) as error:
                raise GmailError("Shared Canvas could not read the Gmail credential store.") from error
        return self._data

    def _save(self, data: dict) -> None:
        save_protected(self.path, data)
        self._data = data

    def status(self) -> dict:
        data = self._load()
        project = data.get("project")
        audience = "https://console.cloud.google.com/auth/audience"
        if isinstance(project, str) and PROJECT_ID.fullmatch(project):
            audience += "?" + urlencode({"project": project})
        return {"configured": bool(data["client"]), "accounts": sorted(data["accounts"]),
                "review_accounts": sorted(k for k, entry in data["accounts"].items() if self._scope(entry) == MODIFY),
                "audience_url": audience,
                "phone_reviews": bool(data.get("phone_reviews")),
                "connecting": bool(self._connection and not self._connection.done()), "problem": self.problem}

    def configure(self, raw: bytes) -> dict:
        try:
            desktop = json.loads(raw)["installed"]
            identity, secret = desktop["client_id"], desktop["client_secret"]
            if not re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", identity) or len(identity) > 200:
                raise ValueError
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,512}", secret):
                raise ValueError
        except (ValueError, KeyError, TypeError) as error:
            raise GmailError("Choose a Google OAuth client JSON created for a Desktop app.") from error
        data = self._load()
        client = {"client_id": identity, "client_secret": secret}
        if self.status()["connecting"]:
            raise GmailError("Wait for the current Google sign-in to finish.")
        if data["accounts"] and data["client"] != client:
            raise GmailError("Disconnect the saved accounts before changing the OAuth client.")
        project = desktop.get("project_id")
        project = project if isinstance(project, str) and PROJECT_ID.fullmatch(project) else None
        self._save({**data, "client": client, "project": project})
        self.problem = ""
        return self.status()

    def disconnect(self, account: str) -> dict:
        data = self._load()
        self._save({**data, "accounts": {k: v for k, v in data["accounts"].items() if k != account}})
        self._access.pop(account, None)
        return self.status()

    def set_phone_reviews(self, enabled: bool) -> dict:
        self._save({**self._load(), "phone_reviews": enabled})
        return self.status()

    def begin(self, session_valid, upgrade: str = "") -> str:
        status = self.status()
        if not status["configured"]:
            raise GmailError("Add the Google Desktop OAuth client JSON first.")
        if status["connecting"]:
            raise GmailError("Google sign-in is already open.")
        if upgrade and upgrade not in status["accounts"]:
            raise GmailError("Connect this account before enabling reviewed Gmail actions.")
        scope = MODIFY if upgrade else READONLY
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        try:
            callback = _Callback(state)
        except OSError as error:
            raise GmailError("Could not start the local Google sign-in listener.") from error
        self._callback = callback
        redirect = f"http://127.0.0.1:{callback.server_port}/"
        self.problem = ""
        self._connection = asyncio.create_task(self._finish_connection(callback, redirect, verifier, session_valid, scope, upgrade))
        return AUTH_URL + "?" + urlencode({
            "client_id": self._load()["client"]["client_id"], "redirect_uri": redirect,
            "response_type": "code", "scope": scope, "access_type": "offline",
            "prompt": "consent select_account", "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            **({"login_hint": upgrade} if upgrade else {}),
        })

    async def _finish_connection(self, callback: _Callback, redirect: str, verifier: str, session_valid, scope: str, upgrade: str) -> None:
        try:
            code = await asyncio.to_thread(callback.wait)
            if callback.cancelled:
                return
            if code is None:
                raise GmailError("Google sign-in expired. " + TESTER_HELP)
            if not code:
                raise GmailError("Google denied the connection. " + TESTER_HELP if callback.denied == "access_denied"
                                 else "Google sign-in was cancelled or could not be completed.")
            if not session_valid():
                raise GmailError("Sign in to Shared Canvas again, then reconnect Gmail.")
            async with self._http() as http:
                token = await self._token(http, scope, grant_type="authorization_code", code=code,
                                          redirect_uri=redirect, code_verifier=verifier)
                profile = await self._get(http, token["access_token"], "/profile")
            account = profile.get("emailAddress", "").casefold()
            prior = self._load()["accounts"].get(account)
            if upgrade and upgrade != account:
                raise GmailError("Google signed in to a different account. Retry with the account you selected in Shared Canvas.")
            refresh = token.get("refresh_token") or (self._refresh(prior) if self._scope(prior) == scope else "")
            if not EMAIL.fullmatch(account) or not isinstance(refresh, str) or not refresh:
                raise GmailError("Google did not provide offline access for this Gmail account.")
            if callback.cancelled:
                return
            if not session_valid():
                raise GmailError("Sign in to Shared Canvas again, then reconnect Gmail.")
            if upgrade and upgrade not in self._load()["accounts"]:
                raise GmailError("This Gmail account was disconnected during sign-in.")
            self._remember_account(account, refresh, scope, secrets.token_hex(16))
            self._cache_token(account, token)
        except GmailError as error:
            self.problem = str(error)
        except (httpx.HTTPError, OSError, ValueError, TypeError, AttributeError):
            self.problem = "Could not complete Google sign-in. Try again in a moment."
        finally:
            self._callback = None

    def cancel_pending(self) -> None:
        if self._callback:
            self._callback.cancelled = True

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=12, trust_env=False, transport=self.transport)

    async def _token(self, http: httpx.AsyncClient, scope: str = READONLY, **grant) -> dict:
        response = await http.post(TOKEN_URL, data={**self._load()["client"], **grant})
        if not response.is_success:
            if grant.get("grant_type") == "refresh_token" and response.status_code in (400, 401):
                raise GmailError("This account's Gmail access needs renewal. Reconnect the account in Shared Canvas.")
            raise GmailError("Google declined the connection. Check the OAuth client or reconnect the account.")
        token = response.json()
        if not isinstance(token, dict) or not isinstance(token.get("access_token"), str) or not token["access_token"]:
            raise GmailError("Google did not provide an access token.")
        if (grant.get("grant_type") == "authorization_code" or "scope" in token) and set(str(token.get("scope", "")).split()) != {scope}:
            raise GmailError("Google did not grant the Gmail permissions requested by Shared Canvas.")
        return token

    @staticmethod
    def _scope(entry) -> str:
        return entry.get("scope", READONLY) if isinstance(entry, dict) else READONLY

    @staticmethod
    def _refresh(entry) -> str:
        return entry.get("refresh", "") if isinstance(entry, dict) else entry or ""

    def credential(self, account: str, *, review: bool = False):
        entry = self._load()["accounts"].get(account)
        if not entry:
            raise GmailError("This Gmail account is no longer connected.")
        if review and (self._scope(entry) != MODIFY or not entry.get("connection")):
            raise GmailError("Enable reviewed replies and Trash for this Gmail account in Settings.")
        return entry

    def _remember_account(self, account: str, refresh: str, scope: str = READONLY, connection: str = "") -> None:
        data = self._load()
        entry = {"refresh": refresh, "scope": scope, "connection": connection} if connection else refresh
        self._save({**data, "accounts": {**data["accounts"], account: entry}})

    def _cache_token(self, account: str, token: dict) -> str:
        access = token["access_token"]
        seconds = str(token.get("expires_in", 3600))
        lifetime = min(86400, int(seconds)) if seconds.isascii() and seconds.isdigit() and len(seconds) <= 6 else 0
        self._access[account] = (access, time.monotonic() + max(0, lifetime - 60))
        return access

    async def _access_for(self, http: httpx.AsyncClient, account: str, entry) -> str:
        if self._load()["accounts"].get(account) != entry:
            raise GmailError("This Gmail connection changed. Open it again.")
        current = self._access.get(account)
        if current and time.monotonic() < current[1]:
            return current[0]
        token = await self._token(http, self._scope(entry), grant_type="refresh_token", refresh_token=self._refresh(entry))
        if self._load()["accounts"].get(account) != entry:
            raise GmailError("This Gmail connection changed. Open it again.")
        if isinstance(token.get("refresh_token"), str) and token["refresh_token"]:
            self._remember_account(account, token["refresh_token"], self._scope(entry),
                                   entry.get("connection", "") if isinstance(entry, dict) else "")
        return self._cache_token(account, token)

    @staticmethod
    async def _get(http: httpx.AsyncClient, access: str, route: str, params=None) -> dict:
        response = await http.get(GMAIL + route, params=params, headers={"Authorization": f"Bearer {access}"})
        if response.status_code in (401, 403):
            raise GmailError("Google denied Gmail access. Check the Gmail API and reconnect this account.")
        if not response.is_success:
            raise GmailError("Gmail could not complete this search. Try again in a moment.")
        data = response.json()
        if not isinstance(data, dict):
            raise GmailError("Gmail returned an unexpected response.")
        return data

    async def _search_account(self, http: httpx.AsyncClient, account: str, refresh: str, query: str, important: bool) -> dict:
        access = await self._access_for(http, account, refresh)
        params = {"maxResults": PER_ACCOUNT, "q": query}
        if important:
            params["labelIds"] = "IMPORTANT"
        if "in:anywhere" in query.lower().split():
            params["includeSpamTrash"] = "true"
        page = await self._get(http, access, "/messages", params)

        async def detail(message_id: str):
            raw = await self._get(http, access, "/messages/" + message_id, [
                ("format", "metadata"), ("metadataHeaders", "Subject"), ("metadataHeaders", "From"),
                ("fields", "id,threadId,internalDate,labelIds,snippet,payload(headers)"),
            ])
            return _result(account, raw)

        ids = [m["id"] for m in (page.get("messages") or [])[:PER_ACCOUNT]
               if isinstance(m, dict) and MAIL_ID.fullmatch(str(m.get("id", "")))]
        rows = await asyncio.gather(*(detail(message_id) for message_id in ids))
        if self._access.get(account, (None,))[0] != access:
            raise GmailError("This account changed during the search.")
        return {"rows": rows, "more": bool(page.get("nextPageToken"))}

    async def search(self, query: str, account: str = "", important: bool = False) -> dict:
        async with self._searches:
            saved = self._load()["accounts"]
            if not saved:
                raise GmailError("Connect Gmail in Shared Canvas Settings first.")
            if account and account not in saved:
                raise GmailError("This Gmail account is no longer connected.")
            query = query.strip()[:500]
            async with self._http() as http:
                async def find(address: str) -> dict:
                    try:
                        return await self._search_account(http, address, saved[address], query, important)
                    except (httpx.HTTPError, ValueError):
                        return {"error": {"account": address, "message": "Gmail is temporarily unavailable."}}
                    except GmailError as error:
                        return {"error": {"account": address, "message": str(error)}}

                pages = await asyncio.gather(*(find(address) for address in ([account] if account else saved)))
            results = [row for page in pages for row in page.get("rows", [])]
            return {"results": sorted(results, key=lambda row: -row["date"]),
                    "errors": [page["error"] for page in pages if "error" in page],
                    "more": any(page.get("more") for page in pages)}


def _result(account: str, raw: dict) -> dict:
    thread = str(raw.get("threadId", ""))
    if not MAIL_ID.fullmatch(thread):
        raise GmailError("Gmail returned a message without a valid thread link.")
    headers = {str(h.get("name", "")).lower(): str(h.get("value", "")) for h in raw.get("payload", {}).get("headers", [])}
    labels = raw.get("labelIds") or []
    return {"account": account, "id": str(raw.get("id", thread)), "subject": headers.get("subject", "")[:300] or "(No subject)",
            "sender": headers.get("from", "")[:250], "snippet": str(raw.get("snippet") or "")[:350],
            "date": int(raw.get("internalDate") or 0), "important": "IMPORTANT" in labels, "unread": "UNREAD" in labels,
            "url": f"https://mail.google.com/mail/u/{quote(account, safe='@')}/#all/{thread}"}


def requested_search(text: str) -> tuple[str, bool] | None:
    match = MAIL_REQUEST.fullmatch(" ".join(text.split()))
    if not match:
        return None
    tail = match["query"].strip().rstrip("?")
    tail = re.sub(r"(?:\s*[,!.]?\s*\b(?:real quick|right now|for me|please|quickly)\b[,.!? ]*)+$", "", tail, flags=re.I).strip(" ,.!?")
    query = re.sub(r"^(?:about|for|matching|with)\s+", "", tail, flags=re.I)
    if query.lower().startswith("from "):
        sender = query[5:].strip().replace('"', '')
        query = f'from:"{sender}"'
    flags = match["flags"].lower().split()
    if "unread" in flags:
        query = ("is:unread " + query).strip()
    return query, "important" in flags


def assistant_search(text: str) -> tuple[str, bool]:
    """A query from the Gmail workspace or its dedicated agent."""
    if match := requested_search(text):
        return match
    words = " ".join(text.split()).strip(" .!?")
    words = re.sub(r"^(?:(?:hey|hi|hello)[, ]+|(?:can|could|would) you |please )*", "", words, flags=re.I)
    words = re.sub(r"^(?:find|search(?: for)?|look up|show(?: me)?|check|list)\s+", "", words, flags=re.I)
    words = re.sub(r"^(?:my |the )+", "", words, flags=re.I)
    if re.fullmatch(r"(?:what(?:'s| is) (?:new|in my (?:inbox|gmail))|inbox|gmail|mailbox|check)?", words, re.I):
        return "", False
    if re.fullmatch(r"(?:any )?important(?: mail| messages| emails)?", words, re.I):
        return "", True
    if re.fullmatch(r"(?:any )?unread(?: mail| messages| emails)?", words, re.I):
        return "is:unread", False
    return words[:500], False


def _laptop(request: Request) -> None:
    if (request.client is None or request.client.host not in {"127.0.0.1", "::1"}
            or signin.REQUIRED and not signin.sessions.valid(request.cookies.get(signin.COOKIE, ""))):
        raise HTTPException(403, "Open Gmail from the signed-in Shared Canvas desktop app.")
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Open the Gmail controls directly in Shared Canvas.")


class MailSearch(BaseModel):
    query: str = Field(default="", max_length=500)
    account: str = Field(default="", max_length=260)
    important: bool = False


class DisconnectAccount(BaseModel):
    account: str = Field(max_length=260)


class ConnectAccount(BaseModel):
    upgrade: str = Field(default="", max_length=260)


class PhoneReviewAlerts(BaseModel):
    enabled: bool


def build_router(service: Gmail) -> APIRouter:
    router = APIRouter(prefix="/api/gmail", dependencies=[Depends(_laptop)], on_shutdown=[service.cancel_pending])

    def public(action, *args):
        try:
            return JSONResponse(action(*args), headers={"Cache-Control": "no-store"})
        except GmailError as error:
            raise HTTPException(400, str(error), headers={"Cache-Control": "no-store"}) from error

    @router.get("")
    async def status():
        return public(service.status)

    @router.post("/client")
    async def configure(request: Request):
        raw = bytearray()
        async for piece in request.stream():
            if len(raw) + len(piece) > 16_384:
                raise HTTPException(413, "Choose a Google OAuth client JSON under 16 KB.")
            raw.extend(piece)
        return public(service.configure, bytes(raw))

    @router.post("/connect")
    async def connect(request: Request, body: ConnectAccount | None = None):
        session = request.cookies.get(signin.COOKIE, "")
        try:
            url = service.begin(lambda: not signin.REQUIRED or signin.sessions.valid(session), body.upgrade if body else "")
        except GmailError as error:
            raise HTTPException(400, str(error)) from error
        try:
            await asyncio.to_thread(webbrowser.open, url)
        except (OSError, webbrowser.Error):
            pass  # The caller can open the same sign-in link.
        return JSONResponse({"authorize_url": url}, headers={"Cache-Control": "no-store"})

    @router.post("/cancel")
    async def cancel():
        service.cancel_pending()
        return public(service.status)

    @router.post("/disconnect")
    async def disconnect(body: DisconnectAccount):
        return public(service.disconnect, body.account)

    @router.post("/phone-reviews")
    async def phone_reviews(body: PhoneReviewAlerts):
        return public(service.set_phone_reviews, body.enabled)

    @router.post("/search")
    async def search(body: MailSearch):
        try:
            result = await service.search(body.query, body.account, body.important)
        except GmailError as error:
            raise HTTPException(400, str(error)) from error
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return router
