"""Native APIs: REST and GraphQL endpoints people register so the AI can call them as tools.

Keys and header values are only ever used to make the request. They are never sent back to any
screen, never given to the model, and are scrubbed from responses. APIs a user adds may only reach
public internet addresses, so nobody can point one at this laptop or the home network.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

MAX_RESPONSE_CHARS = 8000
MAX_PER_USER = 20
TIMEOUT = 30
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
MASK = "••••••"
BLOCKED_HEADERS = {"host", "content-length", "transfer-encoding", "connection"}


class APIError(Exception):
    pass


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:30] or "api"


def _clean_headers(value) -> dict[str, str]:
    if not value:
        return {}
    if not isinstance(value, dict):
        raise ValueError("headers must be name/value pairs")
    headers = {}
    for key, val in value.items():
        key, val = str(key).strip(), str(val).strip()
        if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", key) or "\n" in val or "\r" in val:
            raise ValueError(f"bad header {key!r}")
        if key.lower() in BLOCKED_HEADERS:
            raise ValueError(f"the {key} header can't be set")
        headers[key] = val[:4096]
    return headers


async def _assert_public(url: str) -> None:
    host = urlsplit(url).hostname or ""
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except OSError as e:
        raise APIError(f"can't find {host}: {e}") from e
    for info in infos:
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise APIError("this API points at a private address (this computer or its network), "
                           "which only the host's own APIs may reach")


class APIRegistry:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.team_shared = None  # (actor) -> ids of teammates' APIs shared with them (people.People.shared_with)
        self.apis: list[dict] = []
        if path.exists():
            try:
                self.apis = json.loads(path.read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.apis, indent=2), "utf-8")

    @staticmethod
    def public(api: dict) -> dict:
        """What a screen may see: everything except secrets."""
        return {**{k: v for k, v in api.items() if k != "headers"},
                "headers": {k: MASK for k in api.get("headers", {})}}

    def visible_to(self, actor: str | None) -> list[dict]:
        if actor is None:
            return list(self.apis)  # the host oversees every API on this server
        team = self.team_shared(actor) if self.team_shared else set()  # a teammate's API, shared with the team on purpose
        return [a for a in self.apis if a.get("owner") == actor or (a.get("owner") is None and a.get("shared"))
                or (a.get("owner") and a["id"] in team)]

    def usable_by(self, actor: str | None) -> list[dict]:
        """Whose APIs the AI gets in this person's turn. A user's API never runs in the host's turn."""
        if actor is None:
            return [a for a in self.apis if a.get("owner") is None]
        return self.visible_to(actor)

    def get(self, api_id: str) -> dict | None:
        return next((a for a in self.apis if a["id"] == api_id), None)

    def add(self, data: dict, actor: str | None) -> dict:
        name = str(data.get("name", "")).strip()[:50]
        url = str(data.get("base_url", "")).strip().rstrip("/")
        kind = str(data.get("kind", "rest")).lower()
        parts = urlsplit(url)
        if not name:
            raise ValueError("an API needs a name")
        if kind not in ("rest", "graphql"):
            raise ValueError("kind must be rest or graphql")
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ValueError("the address must look like https://api.example.com")
        api = {"id": uuid.uuid4().hex[:12], "name": name, "kind": kind, "base_url": url,
               "description": str(data.get("description", "")).strip()[:600],
               "schema": str(data.get("schema", "")).strip()[:6000],
               "headers": _clean_headers(data.get("headers")),
               "owner": actor, "shared": actor is None}  # the host can turn sharing off
        with self._lock:
            if actor is not None and sum(a.get("owner") == actor for a in self.apis) >= MAX_PER_USER:
                raise ValueError(f"you can add up to {MAX_PER_USER} APIs")
            self.apis.append(api)
            self._save()
        return api

    def remove(self, api_id: str, actor: str | None) -> None:
        api = self.get(api_id)
        if not api:
            raise KeyError(api_id)
        if actor is not None and api.get("owner") != actor:
            raise PermissionError("that isn't your API")
        with self._lock:
            self.apis = [a for a in self.apis if a["id"] != api_id]
            self._save()

    def set_shared(self, api_id: str, shared: bool) -> None:
        api = self.get(api_id)
        if not api or api.get("owner") is not None:
            raise KeyError(api_id)
        with self._lock:
            api["shared"] = bool(shared)
            self._save()

    # -- as agent tools ------------------------------------------------------------------------
    @staticmethod
    def tool_name(api: dict) -> str:
        return f"api__{_slug(api['name'])}_{api['id'][:6]}"

    def tool_specs(self, actor: str | None) -> list[dict]:
        specs = []
        for api in self.usable_by(actor):
            about = f"[{'GraphQL' if api['kind'] == 'graphql' else 'REST'} API {api['name']}] {api['description']}"
            if api.get("schema"):
                about += f"\nSchema/notes:\n{api['schema']}"
            if api["kind"] == "graphql":
                params = {"query": {"type": "string", "description": "The GraphQL query or mutation"},
                          "variables": {"type": "object", "description": "GraphQL variables"}}
                required = ["query"]
            else:
                params = {"method": {"type": "string", "enum": sorted(METHODS)},
                          "path": {"type": "string", "description": "Path after the base address, e.g. /v1/items"},
                          "query": {"type": "object", "description": "URL query parameters"},
                          "body": {"description": "JSON request body"}}
                required = ["method", "path"]
            specs.append({"name": self.tool_name(api), "description": about[:7000],
                          "parameters": {"type": "object", "properties": params, "required": required}})
        return specs

    def for_tool(self, tool_name: str, actor: str | None) -> dict | None:
        return next((a for a in self.usable_by(actor) if self.tool_name(a) == tool_name), None)

    async def call(self, api: dict, args: dict) -> dict:
        if api["kind"] == "graphql":
            method, url, query = "POST", api["base_url"], None
            body = {"query": str(args.get("query", "")), "variables": args.get("variables") or {}}
        else:
            method = str(args.get("method", "GET")).upper()
            path = str(args.get("path", ""))
            if method not in METHODS:
                raise APIError(f"unsupported method {method}")
            if "://" in path or "\\" in path or ".." in path or path.startswith("@"):
                raise APIError("path must be relative to the API's address")
            url = api["base_url"] + "/" + path.lstrip("/") if path.strip("/") else api["base_url"]
            query, body = args.get("query") or None, args.get("body")
        if api.get("owner") is not None:
            await _assert_public(url)
        headers = dict(api.get("headers") or {})
        try:
            # Redirects are refused: one could lead away to a private address or carry the key elsewhere.
            async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
                r = await client.request(method, url, params=query, headers=headers,
                                         **({} if body is None else {"json": body}))
        except httpx.HTTPError as e:
            raise APIError(f"{type(e).__name__}: {e}") from e
        text = r.text[:MAX_RESPONSE_CHARS]
        for secret in headers.values():
            if len(secret) >= 4:
                text = text.replace(secret, MASK)
        return {"status": r.status_code, "body": text, "truncated": len(r.text) > MAX_RESPONSE_CHARS}
