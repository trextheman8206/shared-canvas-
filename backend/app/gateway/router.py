"""Unified model gateway. Two modes:

- profile: task-based routing across local and cloud providers, with graceful fallback down a
  per-profile chain when a provider is unavailable, times out, or returns malformed tool calls;
- pinned model: the human picked one specific model, which is used for every call (no silent
  fallback — if it fails, they should know).
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import json
import re
import time
from pathlib import Path
from typing import Awaitable, Callable

from .anthropic import AnthropicProvider
from .cli import CliProvider
from .colab import ColabProvider
from .device import DeviceProvider
from .local import LocalProvider
from .base import BaseModelProvider, Completion, ProviderError, ReplyLimitReached, model_override, reply_stream, request_actor
from .mock import MockProvider
from .openai_compat import OpenAICompatProvider

ADAPTERS: dict[str, type[BaseModelProvider]] = {
    "openai_compat": OpenAICompatProvider,
    "local": LocalProvider,
    "device": DeviceProvider,
    "anthropic": AnthropicProvider,
    "cli": CliProvider,
    "colab": ColabProvider,
    "mock": MockProvider,
}

HEAVY_HINTS = re.compile(
    r"\b(plan|analy[sz]e|reorgani[sz]e|prioriti[sz]e|break (?:it )?down|generate|write|draft|summari[sz]e|"
    r"explain|why|strategy|refactor|design|brainstorm|compare|estimate|suggest)\b", re.I)

EventFn = Callable[[str, str], Awaitable[None]]
SIMPLE_CANVAS_EDIT = re.compile(r"^(?:please\s+)?(?:add|move)\s+.{1,180}\s+(?:to|into)\s+(?:to[ -]?do|doing|in progress|done)[.!?]*$", re.I)
# Each person's turn can ask for its own thinking level; turns run side by side, so this can't be shared.
thinking_for_turn: contextvars.ContextVar[str | None] = contextvars.ContextVar("thinking_for_turn", default=None)
planned_thinking: contextvars.ContextVar[bool] = contextvars.ContextVar("planned_thinking", default=False)
plain_chat_only: contextvars.ContextVar[bool] = contextvars.ContextVar("plain_chat_only", default=False)
PLAIN_CHAT_ADAPTERS = (OpenAICompatProvider, LocalProvider, AnthropicProvider, MockProvider)


class ModelGateway:
    def __init__(self, config_path: Path) -> None:
        cfg = json.loads(config_path.read_text("utf-8"))
        self.providers: dict[str, BaseModelProvider] = {
            name: ADAPTERS[p["type"]](name, p) for name, p in cfg["providers"].items()
        }
        self.profiles: dict[str, dict] = cfg["profiles"]
        self.selection: dict = {"kind": "profile", "profile": cfg.get("active_profile", next(iter(self.profiles)))}
        self.thinking_mode = "medium"
        # Circuit breaker: a provider that just failed is skipped for a while instead of being
        # retried (and waited on) at every step of every turn.
        self.cooldown_seconds = float(cfg.get("cooldown_seconds", 60))
        self._cooling: dict[str, float] = {}

    @property
    def active_profile(self) -> str:
        return self.selection.get("profile", "pinned")

    def classify(self, text: str) -> str:
        """Cheap heuristic router: short, imperative edits are 'light'; reasoning-heavy asks are 'heavy'."""
        if SIMPLE_CANVAS_EDIT.fullmatch(text.strip()) and not re.search(r"\b(?:and then|then|afterwards)\b", text, re.I):
            return "light"
        if len(text) > 240 or HEAVY_HINTS.search(text) or text.lower().count(" and then ") >= 1:
            return "heavy"
        return "light"

    # -- selection -----------------------------------------------------------------------------
    def select_profile(self, name: str) -> None:
        if name not in self.profiles:
            raise KeyError(name)
        self.selection = {"kind": "profile", "profile": name}
        self._cooling.clear()  # switching is an explicit "try again"

    def clear_cooldowns(self) -> None:
        self._cooling.clear()

    def select_model(self, provider: str, model: str, vision: bool | None, status: str = "ready",
                     tools: bool | None = None) -> None:
        if provider not in self.providers:
            raise KeyError(provider)
        self.selection = {"kind": "model", "provider": provider, "model": model,
                          "vision": vision, "tools": tools, "status": status, "detail": ""}

    def set_selection_status(self, provider: str, model: str, status: str, detail: str = "") -> None:
        s = self.selection
        if s.get("provider") == provider and s.get("model") == model:  # ignore stale loads
            s["status"], s["detail"] = status, detail

    def one_at_a_time(self) -> bool:
        """True when the model that would answer next is local, so requests have to take turns."""
        if self.selection["kind"] == "model":
            return self.providers[self.selection["provider"]].kind == "local"
        for name in self.profiles[self.active_profile]["heavy"]:
            provider = self.providers.get(name)
            if provider and provider.available()[0] and self._cooling.get(name, 0) <= time.monotonic():
                return provider.kind == "local"
        return False

    def _pinned(self) -> BaseModelProvider:
        s = self.selection
        p = copy.copy(self.providers[s["provider"]])
        p.model = s["model"]
        if s.get("vision") is not None:
            p.vision = bool(s["vision"])
        if s.get("tools") is not None:
            p.native_tools = bool(s["tools"])
        return p

    # -- completion ----------------------------------------------------------------------------
    async def complete(self, tier: str, messages: list[dict], tools: list[dict], on_event: EventFn) -> Completion:
        override = model_override.get()
        restricted = plain_chat_only.get()
        if restricted:
            tools = []
            if override and type(self.providers.get(override[0])) not in PLAIN_CHAT_ADAPTERS:
                raise ProviderError("Chat Only cannot use this AI sign-in or device. Ask the host for a plain chat model.")
        if override and override[0] not in self.providers:
            override = None  # e.g. an AI account that has since been removed
        if override and isinstance(self.providers.get(override[0]), CliProvider) and not self.providers[override[0]].allowed_for(request_actor.get(), override[1]):
            override = None  # the host's own AI subscription answers the host, and users only as far as the host allows
        if override:  # someone chose to run their own chats on their own device
            provider = copy.copy(self.providers[override[0]])
            provider.model = override[1]
            return await self._run_chain([(override[0], provider)], "your device", messages, tools, on_event, cooldown=False)
        pinned = self.providers.get(self.selection.get("provider", "")) if self.selection["kind"] == "model" else None
        if restricted and self.selection["kind"] == "model" and type(pinned) not in PLAIN_CHAT_ADAPTERS:
            raise ProviderError("Chat Only cannot use the selected AI sign-in or device. Ask the host for a plain chat model.")
        if isinstance(pinned, CliProvider) and not pinned.for_actor(request_actor.get()):
            pass  # the host's own AI subscription answers only the host; everyone else gets the usual profile
        elif self.selection["kind"] == "model":
            if self.selection.get("status") == "loading":
                raise ProviderError(f"{self.selection['model']} is still loading — try again in a moment")
            return await self._run_chain([(self.selection["provider"], self._pinned())], "pinned",
                                         messages, tools, on_event, cooldown=False)
        profile = self.profiles.get(self.active_profile) or next(iter(self.profiles.values()))
        chain = [(n, self.providers[n]) for n in profile[tier] if n in self.providers]
        if restricted:
            # Profiles can silently fall through to paid APIs. Chat Only uses cloud only if explicitly selected.
            chain = [(n, provider) for n, provider in chain if type(provider) in (LocalProvider, MockProvider)]
            if not chain:
                raise ProviderError("Chat Only needs a local model in this profile or a plain chat model selected by the host.")
        return await self._run_chain(chain, tier, messages, tools, on_event, cooldown=True)

    async def _run_chain(self, chain, label, messages, tools, on_event, cooldown: bool) -> Completion:
        tool_names = {t["name"] for t in tools}
        errors: list[str] = []
        for name, provider in chain:
            ok, why = provider.available()
            if ok and cooldown and (left := self._cooling.get(name, 0) - time.monotonic()) > 0:
                ok, why = False, f"cooling down {left:.0f}s after a failure"
            if not ok:
                errors.append(f"{name}: {why}")
                await on_event("route", f"skip {name} ({why})")
                continue
            await on_event("route", f"{label} → {name} · {provider.model or provider.kind}")
            provider = copy.copy(provider)  # calls run side by side; each keeps its own thinking level
            provider.thinking_mode = thinking_for_turn.get() or self.thinking_mode
            provider.planned_thinking = planned_thinking.get()
            started = time.monotonic()
            if stream := reply_stream.get():
                await stream.reset()

            async def progress(text: str, chars: int, _p=provider) -> None:
                tail = " ".join(text.split())[-110:]
                await on_event("thinking", f"{_p.model}: {chars} chars in {time.monotonic() - started:.0f}s … {tail}")

            try:
                result = await asyncio.wait_for(provider.chat_completion(messages, tools, on_progress=progress),
                                                timeout=provider.max_time)
                unknown = [c.name for c in result.tool_calls if c.name not in tool_names]
                if unknown:
                    raise ProviderError(f"called unknown tool(s): {', '.join(unknown)}")
                self._cooling.pop(name, None)
                if provider.__dict__.get("timings"):
                    t = provider.timings
                    drafted = t.get("draft_n") or 0
                    guess = f", mini AI guessed right {100 * (t.get('draft_n_accepted') or 0) // drafted}%" if drafted else ""
                    await on_event("model", f"{t.get('predicted_per_second', 0):.0f} tokens a second{guess}"
                                            f", read {t.get('prompt_n', 0)} new tokens")
                return result
            except ReplyLimitReached:
                raise  # not the provider's fault: no fallback, no cooldown
            except asyncio.TimeoutError:
                errors.append(f"{name}: still not finished after {provider.max_time:.0f}s")
                await on_event("fallback", f"{name} still not finished after {provider.max_time:.0f}s")
            except Exception as e:  # network errors, bad JSON, HTTP 4xx/5xx — all trigger fallback
                problem = str(e).strip() or f"the model connection was interrupted ({type(e).__name__})"
                errors.append(f"{name}: {problem}")
                await on_event("fallback", f"{name} failed ({problem[:160]})")
            if cooldown and provider.kind != "mock":
                self._cooling[name] = time.monotonic() + self.cooldown_seconds
        raise ProviderError("; ".join(errors) or "no provider configured")

    def describe(self) -> dict:
        availability = {name: provider.available() for name, provider in self.providers.items()}
        return {
            "selection": self.selection,
            "active_profile": self.active_profile,
            "profiles": {k: v for k, v in self.profiles.items()},
            "providers": {
                n: {"kind": p.kind, "model": p.model, "available": availability[n][0], "reason": availability[n][1]}
                for n, p in self.providers.items()
            },
        }
