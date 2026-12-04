"""A brain that talks to any OpenAI-style chat server: Ollama, LM Studio, vLLM,
llama.cpp's server, or hosted OpenAI-compatible APIs.

    OpenAICompatBrain(base_url="http://localhost:11434/v1", model="qwen3.5:9b")   # Ollama
    OpenAICompatBrain(base_url="http://localhost:1234/v1",  model="qwen3.5-9b")   # LM Studio

Only the standard library is used (``urllib``). Native tool calling is tried first;
if the server or model doesn't support it, TritMind switches to its own text
protocol (tool instructions in the prompt, ``<tool_call>`` blocks in the reply).
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from ..log import LogFn, ensure_log
from ..textutil import strip_thinking, truncate
from ..vision import image_to_data_uri
from .base import Brain, BrainError, BrainReply, Message, ToolCall, ToolSpec
from .toolparse import parse_tool_calls, render_tool_call, render_tool_result, render_tools_prompt


def _loads_args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        if isinstance(value, str):
            value = json.loads(value)
        return value if isinstance(value, dict) else {"input": value}
    except (TypeError, ValueError):
        return {"input": raw}


class OpenAICompatBrain(Brain):
    supports_thinking = True
    supports_parallel = True
    context_chars = 60_000

    def __init__(
        self,
        base_url: str = "http://localhost:11434/v1",
        model: str = "qwen3.5:9b",
        api_key: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.6,
        timeout: float = 600,
        native_tools: bool = True,
        vision: bool = True,
        extra_body: dict | None = None,
        log: LogFn | None = None,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.model = model
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.timeout = timeout
        self.native_tools = native_tools
        self.supports_native_tools = native_tools
        self.supports_vision = vision
        self.extra_body = dict(extra_body or {})
        self.log = ensure_log(log)
        self.name = f"{model} @ {self.base_url}"
        # Real OpenAI rejects unknown fields; local servers accept chat_template_kwargs (used for Qwen's thinking switch).
        self._send_template_kwargs = "api.openai.com" not in self.base_url
        # Cap on reasoning tokens when thinking is on (llama.cpp's reasoning_budget_tokens); None = don't send it.
        self.reasoning_budget: int | None = None

    # ---------------------------------------------------------------- HTTP
    def _request(self, path: str, payload: dict | None = None, stream: bool = False):
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream" if stream else "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        try:
            return urllib.request.urlopen(req, timeout=self.timeout)  # noqa: S310 - user-configured server
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise BrainError(
                f"Can't reach the model server at {self.base_url} ({reason}). Is it running? "
                "Ollama: run `ollama serve` (and `ollama pull <model>`); LM Studio: start the local server (Developer tab)."
            ) from exc

    def list_models(self) -> list[str]:
        """Model names the server offers."""
        with self._request("/models") as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [m.get("id", "") for m in data.get("data", []) if isinstance(m, dict)]

    # ---------------------------------------------------------------- messages
    def _convert(self, messages: list[Message], tools: list[ToolSpec] | None, native: bool) -> list[dict]:
        out: list[dict] = []
        tool_prompt = render_tools_prompt(tools) if tools and not native else ""
        has_system = any(m.role == "system" for m in messages)
        if tool_prompt and not has_system:
            out.append({"role": "system", "content": tool_prompt})
        for m in messages:
            if m.role == "system":
                out.append({"role": "system", "content": (m.content + ("\n\n" + tool_prompt if tool_prompt else "")).strip()})
                tool_prompt = ""  # only once
            elif m.role == "user":
                if m.images and self.supports_vision:
                    parts: list[dict] = [{"type": "text", "text": m.content or ""}]
                    for img in m.images:
                        try:
                            parts.append({"type": "image_url", "image_url": {"url": image_to_data_uri(img)}})
                        except Exception as exc:
                            parts.append({"type": "text", "text": f"(an image could not be loaded: {exc})"})
                    out.append({"role": "user", "content": parts})
                else:
                    out.append({"role": "user", "content": m.content or ""})
            elif m.role == "assistant":
                if native:
                    msg: dict = {"role": "assistant", "content": m.content or ""}
                    if m.tool_calls:
                        msg["tool_calls"] = [
                            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                            for c in m.tool_calls
                        ]
                    out.append(msg)
                else:
                    text = m.content or ""
                    if m.tool_calls:
                        text = (text + "\n\n" + "\n".join(render_tool_call(c) for c in m.tool_calls)).strip()
                    out.append({"role": "assistant", "content": text})
            elif m.role == "tool":
                if native:
                    out.append({"role": "tool", "tool_call_id": m.tool_call_id or "", "content": m.content or ""})
                else:
                    out.append({"role": "user", "content": render_tool_result(m.content or "", m.name)})
        return out

    def _payload(self, messages: list[Message], tools: list[ToolSpec] | None, native: bool, temperature: float | None,
                 max_tokens: int | None, thinking: bool, stream: bool) -> dict:
        payload: dict = {
            "model": self.model,
            "messages": self._convert(messages, tools, native),
            "max_tokens": int(max_tokens or self.max_tokens),
            "temperature": float(self.temperature if temperature is None else temperature),
            "stream": stream,
        }
        if tools and native:
            payload["tools"] = [t.to_openai() for t in tools]
            payload["tool_choice"] = "auto"
        extra = json.loads(json.dumps(self.extra_body))
        if self._send_template_kwargs:
            kwargs = dict(extra.get("chat_template_kwargs") or {})
            kwargs.setdefault("enable_thinking", bool(thinking))
            extra["chat_template_kwargs"] = kwargs
            if thinking and self.reasoning_budget is not None:
                extra.setdefault("reasoning_budget_tokens", int(self.reasoning_budget))
        payload.update(extra)
        return payload

    # ---------------------------------------------------------------- chat
    def chat(self, messages, tools=None, *, temperature=None, max_tokens=None, thinking=False, effort=None, on_token=None) -> BrainReply:
        tools = list(tools or [])
        native = bool(tools) and self.native_tools
        started = time.time()
        busy_retries = 0
        while True:
            payload = self._payload(messages, tools, native, temperature, max_tokens, thinking, stream=on_token is not None)
            try:
                if on_token is not None:
                    try:
                        data = self._stream(payload, on_token)
                    except BrainError:
                        raise
                    except urllib.error.HTTPError:
                        raise
                    except Exception as exc:  # broken stream: fall back to a normal request
                        self.log(self.name, f"streaming failed ({exc}); retrying without streaming", "warn")
                        payload["stream"] = False
                        data = self._post_json(payload)
                else:
                    data = self._post_json(payload)
                break
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", "replace")
                except Exception:
                    pass
                low = body.lower()
                if native and exc.code in (400, 404, 422, 500, 501) and ("tool" in low or "function" in low):
                    self.log(self.name, "this server/model can't do native tool calls - switching to the text protocol", "warn")
                    self.native_tools = self.supports_native_tools = native = False
                    continue
                if self._send_template_kwargs and exc.code in (400, 422) and "chat_template_kwargs" in low:
                    self._send_template_kwargs = False
                    continue
                if self.reasoning_budget is not None and exc.code in (400, 422) and "reasoning_budget" in low:
                    self.reasoning_budget = None
                    continue
                permanent = any(w in low for w in ("tokens for today", "daily", "switched off", "quota"))
                if exc.code in (429, 502, 503) and not permanent and busy_retries < 4:
                    busy_retries += 1
                    try:
                        wait = float(exc.headers.get("Retry-After") or 0)
                    except (TypeError, ValueError):
                        wait = 0.0
                    wait = min(30.0, wait or 2.0 * busy_retries)
                    self.log(self.name, f"the model server is busy ({exc.code}) - trying again in {wait:.0f}s", "warn")
                    time.sleep(wait)
                    continue
                raise BrainError(f"Model server error {exc.code}: {truncate(body, 600, 100)}") from exc
        return self._parse(data, tools, native, started)

    def _post_json(self, payload: dict) -> dict:
        with self._request("/chat/completions", payload) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _stream(self, payload: dict, on_token: Callable[[str], None]) -> dict:
        """Read an SSE stream and rebuild a normal (non-streamed) response dict."""
        content, reasoning = [], []
        calls: dict[int, dict] = {}
        finish = None
        usage: dict = {}
        with self._request("/chat/completions", payload, stream=True) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                obj = json.loads(chunk)
                usage = obj.get("usage") or usage
                for choice in obj.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        content.append(piece)
                        on_token(piece)
                    rpiece = delta.get("reasoning_content") or delta.get("reasoning")
                    if rpiece:
                        reasoning.append(rpiece)
                    for tc in delta.get("tool_calls") or []:
                        slot = calls.setdefault(int(tc.get("index", len(calls))), {"id": "", "name": "", "arguments": ""})
                        slot["id"] = tc.get("id") or slot["id"]
                        fn = tc.get("function") or {}
                        slot["name"] += fn.get("name") or ""
                        slot["arguments"] += fn.get("arguments") or ""
                    finish = choice.get("finish_reason") or finish
        message: dict = {"content": "".join(content), "reasoning_content": "".join(reasoning)}
        if calls:
            message["tool_calls"] = [
                {"id": s["id"], "type": "function", "function": {"name": s["name"], "arguments": s["arguments"]}} for _, s in sorted(calls.items())
            ]
        return {"choices": [{"message": message, "finish_reason": finish}], "usage": usage}

    def _parse(self, data: dict, tools: list[ToolSpec], native: bool, started: float) -> BrainReply:
        choices = data.get("choices") or []
        if not choices:
            raise BrainError(f"The model server returned no choices: {truncate(json.dumps(data), 400, 0)}")
        choice = choices[0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):  # some servers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            if fn.get("name"):
                calls.append(ToolCall(name=fn["name"], arguments=_loads_args(fn.get("arguments")), id=tc.get("id") or ""))
        text = content
        if not calls and tools:
            text, calls = parse_tool_calls(content, tools)
        visible, thought = strip_thinking(text)
        thinking_text = "\n\n".join(t for t in (reasoning.strip(), thought) if t)
        finish = choice.get("finish_reason")
        stop = "tool_use" if calls else "max_tokens" if finish == "length" else "end"
        usage = dict(data.get("usage") or {})
        usage["seconds"] = round(time.time() - started, 2)
        return BrainReply(text=visible, thinking=thinking_text, tool_calls=calls, stop_reason=stop, usage=usage, raw=data)
