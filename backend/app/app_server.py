"""Lets someone else's app use this computer as its server: the AI models, and a small place to keep data.

It speaks the same language as OpenAI's API, so most apps and libraries work by changing only the address and the key.
It's off until the host turns it on, and each app gets its own key, with its own daily limit. A key only ever reaches a
model answering text and that key's own saved data: never the agent, computer control, files, tools or anyone's chats,
and never a paid cloud model.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

MODEL_NAME = "shared-canvas"
MAX_REPLY_TOKENS = 4096
DEFAULT_REPLY_TOKENS = 1024
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_AT_ONCE = 2
MAX_PER_MINUTE = 60
DEFAULT_DAILY_TOKENS = 100_000
MAX_KEYS = 20
STORE_VALUE_BYTES = 1024 * 1024
STORE_TOTAL_BYTES = 100 * 1024 * 1024
STORE_NAME = re.compile(r"[\w.\-]{1,120}")
PASSED_ON = ("messages", "temperature", "top_p", "stop", "seed", "presence_penalty", "frequency_penalty", "response_format", "tools", "tool_choice", "stream")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def error(status: int, message: str, kind: str = "invalid_request_error") -> JSONResponse:
    """In the shape OpenAI's libraries expect, so his app sees a proper message."""
    return JSONResponse({"error": {"message": message, "type": kind}}, status_code=status)


def has_pictures(messages: Any) -> bool:
    return any(isinstance(m, dict) and isinstance(m.get("content"), list) and any(isinstance(p, dict) and p.get("type") != "text" for p in m["content"]) for m in messages)


def thinking_controls(body: Any) -> dict:
    """The two reasoning switches the built-in runner understands, checked strictly: an app can ask a thinking model to
    answer directly (chat_template_kwargs.enable_thinking) or keep its reasoning short (reasoning_budget_tokens), as
    Shared Canvas's own chats do. Nothing else reaches the chat template."""
    out: dict = {}
    if not isinstance(body, dict):
        return out
    kwargs = body.get("chat_template_kwargs")
    if isinstance(kwargs, dict) and isinstance(kwargs.get("enable_thinking"), bool):
        out["chat_template_kwargs"] = {"enable_thinking": kwargs["enable_thinking"]}
    budget = body.get("reasoning_budget_tokens")
    if isinstance(budget, int) and not isinstance(budget, bool) and 0 <= budget <= MAX_REPLY_TOKENS:
        out["reasoning_budget_tokens"] = budget
    return out


class AppServer:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "server.json"
        self.data: dict = {"on": False, "keys": {}}
        try:
            self.data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            pass
        self.running: dict[str, int] = {}
        self.recent: dict[str, list[float]] = {}

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, indent=1), "utf-8")
        temporary.replace(self.path)

    # -- the host ------------------------------------------------------------------------------
    @property
    def on(self) -> bool:
        return bool(self.data.get("on"))

    def set_on(self, on: bool) -> None:
        self.data["on"] = bool(on)
        self._save()

    @staticmethod
    def _today() -> str:
        return time.strftime("%Y-%m-%d")

    def describe(self) -> list[dict]:
        return [{"id": k["id"], "name": k["name"], "starts": k["starts"], "daily_tokens": k["daily_tokens"], "last_used": k.get("last_used", 0), "requests": k.get("requests", 0),
                 "used_today": k.get("used", 0) if k.get("day") == self._today() else 0, "stored_mb": round(self._store_size(k["id"]) / 1e6, 2)} for k in self.data["keys"].values()]

    def add_key(self, name: str, daily_tokens: int = DEFAULT_DAILY_TOKENS) -> dict:
        """The key is only ever shown this once. Only a fingerprint of it is kept."""
        name = re.sub(r"[^\w .'\-]+", "", str(name)).strip()[:40] or "An app"
        if len(self.data["keys"]) >= MAX_KEYS:
            raise ValueError(f"You can have up to {MAX_KEYS} keys.")
        key = f"sc-{secrets.token_urlsafe(32)}"
        found = {"id": secrets.token_hex(6), "name": name, "hash": _hash(key), "starts": key[:7], "daily_tokens": max(0, min(100_000_000, int(daily_tokens))), "created": time.time()}
        self.data["keys"][found["id"]] = found
        self._save()
        return {"id": found["id"], "name": name, "key": key}

    def remove_key(self, key_id: str) -> None:
        if not re.fullmatch(r"[a-f0-9]{12}", key_id) or key_id not in self.data["keys"]:
            raise KeyError(key_id)
        del self.data["keys"][key_id]
        self._save()
        shutil.rmtree(self._store(key_id), ignore_errors=True)

    # -- a request ------------------------------------------------------------------------------
    def who(self, authorization: str) -> dict | None:
        scheme, _, key = str(authorization).partition(" ")
        if scheme.lower() != "bearer" or not key:
            return None
        wanted = _hash(key.strip())
        return next((k for k in self.data["keys"].values() if hmac.compare_digest(k["hash"], wanted)), None)

    def left_today(self, key: dict) -> int:
        return max(0, key["daily_tokens"] - (key.get("used", 0) if key.get("day") == self._today() else 0))

    def too_fast(self, key: dict) -> bool:
        now = time.monotonic()
        recent = [t for t in self.recent.get(key["id"], []) if now - t < 60]
        self.recent[key["id"]] = recent
        if len(recent) >= MAX_PER_MINUTE or self.running.get(key["id"], 0) >= MAX_AT_ONCE:
            return True
        recent.append(now)
        return False

    def charge(self, key: dict, tokens: int) -> None:
        if key.get("day") != self._today():
            key.update(day=self._today(), used=0)
        key["used"] = key.get("used", 0) + max(0, int(tokens))
        key["requests"] = key.get("requests", 0) + 1
        key["last_used"] = time.time()
        self._save()

    # -- its saved data -------------------------------------------------------------------------
    def _store(self, key_id: str) -> Path:
        return self.root / "store" / key_id

    def _store_size(self, key_id: str) -> int:
        folder = self._store(key_id)
        return sum(p.stat().st_size for p in folder.iterdir()) if folder.exists() else 0

    def _item(self, key_id: str, name: str) -> Path:
        if not STORE_NAME.fullmatch(name) or name in (".", "..") or name.startswith("."):
            raise ValueError("Names can be up to 120 letters, numbers, dots, dashes and underscores.")
        return self._store(key_id) / f"{name}.json"

    def store_list(self, key_id: str) -> list[str]:
        folder = self._store(key_id)
        return sorted(p.stem for p in folder.glob("*.json")) if folder.exists() else []

    def store_get(self, key_id: str, name: str) -> bytes | None:
        path = self._item(key_id, name)
        return path.read_bytes() if path.exists() else None

    def store_put(self, key_id: str, name: str, body: bytes) -> None:
        path = self._item(key_id, name)
        if len(body) > STORE_VALUE_BYTES:
            raise ValueError("That's too big: 1 MB at most for each item.")
        json.loads(body or b"null")
        old = path.stat().st_size if path.exists() else 0
        if self._store_size(key_id) - old + len(body) > STORE_TOTAL_BYTES:
            raise OverflowError("This key's storage is full: 100 MB at most.")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(body)
        temporary.replace(path)

    def store_delete(self, key_id: str, name: str) -> None:
        self._item(key_id, name).unlink(missing_ok=True)


def build_router(server: AppServer, runner, list_addresses, this_computer_only) -> APIRouter:
    router = APIRouter()

    def from_control(request: Request) -> None:
        expected = os.environ.get("CW_INTERNAL_TOKEN", "")
        if not expected or not hmac.compare_digest(request.headers.get("x-internal-token", ""), expected):
            raise HTTPException(403, "Not allowed")

    # -- for the host, in Settings ---------------------------------------------------------------
    @router.get("/api/app_server")
    async def status():
        return {"on": server.on, "keys": server.describe(), "addresses": await list_addresses()}

    @router.post("/api/app_server")
    async def change(body: dict, request: Request):
        this_computer_only(request)
        server.set_on(bool(body.get("on")))
        return {"on": server.on}

    @router.post("/api/app_server/keys")
    async def new_key(body: dict, request: Request):
        this_computer_only(request)
        try:
            return server.add_key(str(body.get("name") or ""), int(body.get("daily_tokens") or DEFAULT_DAILY_TOKENS))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @router.delete("/api/app_server/keys/{key_id}")
    async def remove_key(key_id: str, request: Request):
        this_computer_only(request)
        try:
            server.remove_key(key_id)
        except KeyError:
            raise HTTPException(404, "No such key")
        return {"ok": True}

    # -- for the app, through the control server ---------------------------------------------------
    @router.api_route("/internal/app/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def app_request(path: str, request: Request):
        from_control(request)
        key = server.who(request.headers.get("x-app-authorization", ""))
        if not key:
            return error(401, "That key isn't right. Ask whoever runs this server for one.", "authentication_error")
        if not server.on:
            return error(503, "This server is switched off right now.", "server_error")
        if path == "models" and request.method == "GET":
            return {"object": "list", "data": [{"id": MODEL_NAME, "object": "model", "owned_by": "shared-canvas"}]}
        if path == "chat/completions" and request.method == "POST":
            return await chat(key, request)
        if path == "store" and request.method == "GET":
            return {"items": server.store_list(key["id"])}
        if path.startswith("store/"):
            return await store(key, path[6:], request)
        return error(404, "There's nothing at that address. This server has /v1/models, /v1/chat/completions and /v1/store.")

    async def store(key: dict, name: str, request: Request):
        try:
            if request.method == "GET":
                found = server.store_get(key["id"], name)
                return Response(found, media_type="application/json") if found is not None else error(404, "There's nothing saved under that name.")
            if request.method == "PUT":
                body = await request.body()
                server.store_put(key["id"], name, body)
                return {"ok": True}
            if request.method == "DELETE":
                server.store_delete(key["id"], name)
                return {"ok": True}
        except OverflowError as e:
            return error(413, str(e))
        except ValueError as e:
            return error(400, str(e) if str(e).startswith(("Names", "That's")) else "Send valid JSON.")
        return error(405, "Use GET, PUT or DELETE.")

    async def chat(key: dict, request: Request):
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            return error(413, "That request is too big: 2 MB at most.")
        try:
            body = json.loads(raw)
        except ValueError:
            return error(400, "Send valid JSON.")
        messages = body.get("messages") if isinstance(body, dict) else None
        if not isinstance(messages, list) or not messages:
            return error(400, "messages is required.")
        if has_pictures(messages):
            return error(400, "This server only takes text.")
        left = server.left_today(key)
        if left <= 0:
            return error(429, "This key has used its tokens for today. They come back tomorrow.", "rate_limit_exceeded")
        if server.too_fast(key):
            return error(429, f"Too many requests: {MAX_AT_ONCE} at a time and {MAX_PER_MINUTE} a minute for each key.", "rate_limit_exceeded")
        wanted = body.get("max_tokens") or body.get("max_completion_tokens") or DEFAULT_REPLY_TOKENS
        try:
            limit = max(1, min(int(wanted), MAX_REPLY_TOKENS, left))
        except (TypeError, ValueError):
            return error(400, "max_tokens has to be a number.")
        sent = {k: body[k] for k in PASSED_ON if k in body}
        sent.update(thinking_controls(body))
        sent.update(model=MODEL_NAME, max_tokens=limit)
        streaming = bool(body.get("stream"))
        if streaming:
            sent["stream_options"] = {"include_usage": True}
        server.running[key["id"]] = server.running.get(key["id"], 0) + 1
        release = True
        runner.someone_else()
        try:
            try:
                await runner.ensure(None)
            except Exception as e:
                return error(503, f"The AI isn't ready: {str(e)[:200]}", "server_error")
            client = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10))
            try:
                upstream = await client.send(client.build_request("POST", f"{runner.base_url}/chat/completions", json=sent), stream=True)
            except httpx.HTTPError:
                await client.aclose()
                return error(503, "The AI is busy with something else right now. Try again in a moment.", "server_error")
            if not streaming or upstream.status_code != 200:
                data = await upstream.aread()
                await upstream.aclose()
                await client.aclose()
                try:
                    server.charge(key, json.loads(data).get("usage", {}).get("completion_tokens", 0))
                except ValueError:
                    pass
                return Response(data, status_code=upstream.status_code, media_type="application/json")
            release = False

            async def lines():
                used = 0
                try:
                    async for line in upstream.aiter_lines():
                        if line.startswith("data:") and '"usage"' in line:
                            try:
                                used = (json.loads(line[5:]).get("usage") or {}).get("completion_tokens", used)
                            except ValueError:
                                pass
                        yield f"{line}\n"
                finally:
                    server.running[key["id"]] = max(0, server.running.get(key["id"], 1) - 1)
                    server.charge(key, used)
                    await upstream.aclose()
                    await client.aclose()
            return StreamingResponse(lines(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
        finally:
            if release:
                server.running[key["id"]] = max(0, server.running.get(key["id"], 1) - 1)

    return router
