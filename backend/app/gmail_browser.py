"""A paired Gmail browser panel can search or prepare a review, using the desktop's connector."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import secrets
import time
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import signin
from .gmail import Gmail, GmailError, _laptop, _protect, assistant_search, requested_search, save_protected
from .gmail_review import GmailReview, MailAsk, MailTurn, requests_gmail_change
from .profiles import Profiles, addressed_agent

MAIL_ACTION = re.compile(
    r"^(?:(?:hey|hi|hello)[, ]+|(?:can|could|would|will) you |please )*"
    r"(?P<action>reply|respond|draft|send|delete|trash|move this to trash)\b", re.I,
)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class BrowserLink:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.pending = None
        self.digest = None

    def paired(self) -> bool:
        if self.digest is None:
            try:
                self.digest = json.loads(_protect(self.path.read_bytes(), encrypt=False))["digest"]
            except FileNotFoundError:
                self.digest = ""
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise GmailError("Could not open the browser link. Unpair and connect it again.") from error
        return bool(self.digest)

    def code(self, session_valid) -> str:
        code = secrets.token_hex(8).upper()
        self.pending = (_hash(code), time.monotonic() + 300, session_valid)
        return code

    def pair(self, code: str) -> str:
        code = code.strip().upper()
        if (not self.pending or time.monotonic() >= self.pending[1] or not self.pending[2]()
                or not secrets.compare_digest(self.pending[0], _hash(code))):
            raise GmailError("Use a current pairing code from Shared Canvas.")
        token = secrets.token_urlsafe(32)
        digest = _hash(token)
        save_protected(self.path, {"digest": digest})
        self.pending = None
        self.digest = digest
        return token

    def valid(self, token: str) -> bool:
        return len(token) == 43 and self.paired() and secrets.compare_digest(self.digest, _hash(token))

    def unpair(self) -> None:
        save_protected(self.path, {"digest": ""})
        self.pending = None
        self.digest = ""


class PairCode(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class SetupAction(BaseModel):
    action: Literal["code", "unpair"]


class BrowserQuestion(BaseModel):
    text: str = Field(default="", max_length=2000)
    account: str = Field(default="", max_length=260)
    message: str = Field(default="", max_length=128)
    agent: str = Field(default="mail", max_length=80)
    intent: Literal["ask", "reply", "trash"] = "ask"
    history: list[MailTurn] = Field(default_factory=list, max_length=6)


def build_browser_router(link: BrowserLink, gmail: Gmail, review: GmailReview, profiles: Profiles, folder: Path) -> APIRouter:
    router = APIRouter(prefix="/api/gmail")

    def json_response(data):
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    def public_state():
        return {"paired": link.paired(), "folder": str(folder)}

    def extension_request(request: Request) -> None:
        if not signin.gmail_browser_request(request.scope, dict(request.scope["headers"])):
            raise HTTPException(403, "Open the Shared Canvas panel from Gmail.")

    @router.get("/browser-setup", dependencies=[Depends(_laptop)])
    async def setup_status():
        try:
            return json_response(public_state())
        except GmailError as error:
            raise HTTPException(400, str(error)) from error

    @router.post("/browser-setup", dependencies=[Depends(_laptop)])
    async def setup(body: SetupAction, request: Request):
        cookie = request.cookies.get(signin.COOKIE, "")
        try:
            if body.action == "unpair":
                link.unpair()
                return json_response(public_state())
            code = link.code(lambda: not signin.REQUIRED or signin.sessions.valid(cookie))
            return json_response({**public_state(), "code": code})
        except GmailError as error:
            raise HTTPException(400, str(error)) from error

    @router.post("/browser/pair", dependencies=[Depends(extension_request)])
    async def pair(body: PairCode):
        try:
            return json_response({"token": link.pair(body.code)})
        except GmailError as error:
            raise HTTPException(403, str(error)) from error

    @router.post("/browser/chat", dependencies=[Depends(extension_request)])
    async def chat(body: BrowserQuestion, request: Request):
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        try:
            if not link.valid(token):
                raise HTTPException(401, "Pair this browser panel from Shared Canvas.")
            named, text = addressed_agent(body.text, profiles.agents)
            profile = named or profiles.get(body.agent) or profiles.get("mail")
            identity = {"id": profile["id"], "name": profile["name"]}
            # The email is selected by the person. Proposals cannot choose recipients or messages.
            intent = body.intent
            if intent == "ask" and (action := MAIL_ACTION.match(text)):
                intent = "trash" if action["action"].lower().startswith(("delete", "trash", "move")) else "reply"
            lookup = requested_search(text)
            if body.message and (intent != "ask" or lookup is None):
                result = await review.discuss(MailAsk(account=body.account, message=body.message,
                    question=text, history=body.history, agent=identity["id"], intent=intent), lambda: link.valid(token))
                return json_response({**result, "agent": identity})
            if intent != "ask" or requests_gmail_change(text):
                return json_response({"answer": "Search and select the exact email first, then ask me to draft a reply or move it to Trash.",
                                      "agent": identity})
            query, important = lookup or assistant_search(text)
            result = await gmail.search(query or ("" if important else "in:inbox"), body.account, important)
            if not link.valid(token):
                raise HTTPException(401, "Pair this browser panel from Shared Canvas.")
            return json_response({"mail": result, "agent": identity})
        except GmailError as error:
            raise HTTPException(400, str(error)) from error
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "Gmail could not complete the request.") from None

    return router
