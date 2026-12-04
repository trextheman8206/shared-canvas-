"""Models running on another computer, through the helper program there. To the agent this is just another
OpenAI-style server; the control server in between checks who's allowed to use which device."""
from __future__ import annotations

import os

import httpx

from .base import request_actor
from .openai_compat import OpenAICompatProvider


def _base() -> str:
    return os.environ.get("CW_CONTROL_URL", f"http://127.0.0.1:{os.environ.get('CONTROL_PORT', '8765')}").rstrip("/")


def _headers(actor: str | None) -> dict:
    return {"X-Internal-Token": os.environ.get("CW_INTERNAL_TOKEN", ""), "X-Actor": actor or "host"}


async def list_devices(actor: str | None) -> list[dict]:
    if not os.environ.get("CW_INTERNAL_TOKEN"):
        return []
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            r = await client.get(f"{_base()}/internal/devices", headers=_headers(actor))
        return r.json().get("devices", []) if r.status_code == 200 else []
    except (httpx.HTTPError, ValueError):
        return []


async def new_code() -> dict:
    async with httpx.AsyncClient(timeout=3) as client:
        r = await client.post(f"{_base()}/internal/devices/code", headers=_headers(None))
    r.raise_for_status()
    return r.json()


async def device_act(device_id: str, actor: str | None, action: dict) -> dict:
    async with httpx.AsyncClient(timeout=130) as client:
        r = await client.post(f"{_base()}/internal/devices/{device_id}/act", headers=_headers(actor), json=action)
    if r.status_code != 200:
        return {"ok": False, "error": r.json().get("detail", f"HTTP {r.status_code}")}
    return r.json()


class DeviceProvider(OpenAICompatProvider):
    """self.model is 'deviceid::model'."""

    def available(self) -> tuple[bool, str]:
        return (True, "") if os.environ.get("CW_INTERNAL_TOKEN") else (False, "devices aren't set up")

    def _headers(self) -> dict:
        return {"Content-Type": "application/json", **_headers(request_actor.get())}

    async def chat_completion(self, messages, tools=None, on_progress=None):
        device_id = self.model.partition("::")[0]
        self.base_url = f"{_base()}/internal/devices/{device_id}/v1"
        return await super().chat_completion(messages, tools, on_progress)
