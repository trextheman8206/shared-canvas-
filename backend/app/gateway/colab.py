"""Model adapter for your Google Colab GPU (see app/colab.py for the connection). Two kinds of model run there:

- Sorrel releases: a tiny from-scratch model with two tools of its own (start_stopwatch, add_checklist), mapped here onto
  Shared Canvas's built-in actions;
- any Hugging Face chat or vision model: it gets the whole conversation, pictures and Shared Canvas's real tools through
  its own chat template, and its tool calls are read back out of its text the same way as for local models.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid

from .base import BaseModelProvider, Completion, ProviderError, ToolCall, stream_text, turn_identity

TIMERS = "Timers"
CHECKLIST = "Checklist"
TEXT_KEY_TTL = 600  # seconds a text-only turn key stays in the ledger (no chat identity available)


def _tool_names(tools: list[dict] | None) -> dict[str, dict]:
    return {t["name"]: t for t in tools or []}


def _actions(tools: dict[str, dict]) -> set[str]:
    try:
        return set(tools["invoke_action"]["parameters"]["properties"]["name"]["enum"])
    except (KeyError, TypeError):
        return set()


def call_parts(call) -> tuple[str, str, dict]:
    """(id, name, arguments) of a tool call kept in the transcript: Shared Canvas stores ToolCall objects; other
    paths may hand over OpenAI-style dicts."""
    if isinstance(call, ToolCall):
        return call.id, call.name, dict(call.arguments or {})
    if isinstance(call, dict):
        fn = call.get("function") if isinstance(call.get("function"), dict) else call
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        return str(call.get("id", "")), str(fn.get("name", "")), args if isinstance(args, dict) else {}
    return str(getattr(call, "id", "")), str(getattr(call, "name", "")), dict(getattr(call, "arguments", None) or {})


def _text(content) -> str:
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return str(content or "")


def turn_key(messages: list[dict]) -> str:
    """Identifies one user turn. Normally the agent's turn identity (person + chat + when the message was first sent),
    which a re-send after a failed turn keeps. Without it: the newest user message and the last worded reply before it,
    so neither the chat history window nor an unrelated chat with the same opening changes or reuses the key."""
    identity = turn_identity.get()
    if identity:
        return hashlib.sha256(identity.encode()).hexdigest()
    last = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    newest = _text(messages[last].get("content")) if last >= 0 else ""
    before = next((_text(m.get("content")) for m in reversed(messages[:max(last, 0)])
                   if m.get("role") == "assistant" and _text(m.get("content"))), "")
    return "text:" + hashlib.sha256(json.dumps([before[-2000:], newest[:2000]]).encode()).hexdigest()


class ToolLedger:
    """At-most-once record of the tool actions this provider handed to the app, per user turn, plus the action still
    owed after a canvas tool had to be opened first, and how Sorrel's own calls were translated (to replay them)."""

    def __init__(self, limit: int = 500) -> None:
        self.done: dict[str, tuple[float, list[str]]] = {}
        self.pending: dict[str, dict | str] = {}
        self.mapped: dict[str, dict | None] = {}  # app tool-call id -> Sorrel's own call (None: a setup step to hide)
        self.limit = limit

    def _expired(self, key: str) -> bool:
        entry = self.done.get(key)
        return bool(entry and key.startswith("text:") and time.time() - entry[0] > TEXT_KEY_TTL)

    def seen(self, key: str, action: str) -> bool:
        if self._expired(key):
            self.done.pop(key, None)
        return action in self.done.get(key, (0.0, []))[1]

    def record(self, key: str, action: str) -> None:
        stamp, actions = self.done.get(key, (time.time(), []))
        self.done[key] = (stamp, actions + [action])
        for store in (self.done, self.pending, self.mapped):
            while len(store) > self.limit:
                store.pop(next(iter(store)))


LEDGER = ToolLedger()


def sorrel_messages(messages: list[dict]) -> list[dict]:
    """The conversation in Sorrel's trained shape: user / assistant / tool turns, no system prompt. An assistant step
    that called the app's actions is replayed as the Sorrel call it came from, so after the result Sorrel sees
    [user, assistant <tool_call>, <tool_result>] exactly as in training; canvas-opening setup steps are hidden."""
    out: list[dict] = []
    hidden: set[str] = set()
    for m in messages:
        role = m.get("role")
        if role == "user":
            out.append({"role": "user", "content": _text(m.get("content"))})
        elif role == "assistant" and m.get("tool_calls"):
            calls = []
            for call in m["tool_calls"]:
                cid, name, args = call_parts(call)
                own = LEDGER.mapped.get(cid, "unknown")
                if own is None:
                    hidden.add(cid)
                elif own != "unknown":
                    calls.append(own)
                elif name == "invoke_action" and args.get("name") == "add_timer":
                    calls.append({"name": "start_stopwatch", "arguments": {}})
                elif name == "invoke_action" and args.get("name") == "add_items":
                    calls.append({"name": "add_checklist", "arguments": {"items": (args.get("args") or {}).get("items", [])}})
                else:
                    hidden.add(cid)  # an action Sorrel didn't ask for (another model's turn)
            if calls:
                out.append({"role": "assistant", "tool_calls": calls})
            elif m.get("content"):
                out.append({"role": "assistant", "content": _text(m["content"])})
        elif role == "assistant" and m.get("content"):
            out.append({"role": "assistant", "content": _text(m["content"])})
        elif role == "tool" and m.get("tool_call_id") not in hidden:
            out.append({"role": "tool", "content": str(m.get("content", ""))[:400]})
    return out[-12:]


def openai_messages(messages: list[dict], vision: bool) -> list[dict]:
    """The whole conversation for a Hugging Face model, OpenAI-style (system prompt, tool calls and results, pictures)."""
    out: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            calls = []
            for call in m["tool_calls"]:
                cid, name, args = call_parts(call)
                calls.append({"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}})
            out.append({"role": "assistant", "content": _text(m.get("content")) or None, "tool_calls": calls})
        elif role == "tool":
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id", ""), "name": m.get("name", ""),
                        "content": str(m.get("content", ""))[:20000]})
            if m.get("images") and vision:
                out.append({"role": "user", "content": [{"type": "text", "text": "Screenshot after that step:"}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{i['media_type']};base64,{i['data']}"}} for i in m["images"]]})
        elif role == "user" and m.get("images") and vision:
            out.append({"role": "user", "content": [{"type": "text", "text": _text(m.get("content"))}] + [
                {"type": "image_url", "image_url": {"url": f"data:{i['media_type']};base64,{i['data']}"}} for i in m["images"]]})
        elif role in ("system", "user", "assistant"):
            out.append({"role": role, "content": _text(m.get("content"))})
    return out


def _new_call(name: str, arguments: dict) -> ToolCall:
    return ToolCall(f"sorrel_{uuid.uuid4().hex[:10]}", name, arguments)


class ColabProvider(BaseModelProvider):
    kind = "cloud"

    def __init__(self, name: str, cfg: dict) -> None:
        super().__init__(name, cfg)
        self.timeout = float(cfg.get("timeout", 300))
        self.max_time = float(cfg.get("max_time", 900))
        self.native_tools = True

    def _session(self):
        from .. import colab
        return colab.session()

    def available(self) -> tuple[bool, str]:
        s = self._session()
        state = s.current_state()
        if state == "ready":
            return True, ""
        return False, {"signed_out": "Google Colab: sign in (type /colab signin)", "session_ended": "Colab session ended: type /colab reconnect",
                       "loading": "Colab: loading the model", "connecting": "Colab: connecting"}.get(state, s.detail or "Colab: not connected (type /colab)")

    # -- Sorrel's own tools -------------------------------------------------------------------------------------------
    def _owed_action(self, key: str, messages: list[dict], tools: dict) -> ToolCall | None:
        """After the app opened a canvas tool for Sorrel's request, perform the action it was opened for (once)."""
        if not messages or messages[-1].get("role") != "tool":
            return None
        prev = next((m for m in reversed(messages[:-1]) if m.get("role") == "assistant" and m.get("tool_calls")), None)
        if not prev or call_parts(prev["tool_calls"][-1])[1] != "open_canvas_tool":
            return None
        intent = LEDGER.pending.pop(key, None)
        actions = _actions(tools)
        if intent == "start_stopwatch" and "add_timer" in actions:
            call = _new_call("invoke_action", {"name": "add_timer", "args": {"kind": "stopwatch", "start": True}})
            LEDGER.mapped[call.id] = {"name": "start_stopwatch", "arguments": {}}
            return call
        if isinstance(intent, dict) and intent.get("items") and "add_items" in actions:
            call = _new_call("invoke_action", {"name": "add_items", "args": {"items": intent["items"]}})
            LEDGER.mapped[call.id] = {"name": "add_checklist", "arguments": {"items": intent["items"]}}
            return call
        return None

    def map_tool_call(self, key: str, call: dict, tools: dict) -> ToolCall | None:
        """Sorrel's own tools -> Shared Canvas's built-in actions (preferred over desktop control)."""
        name, args = call.get("name"), call.get("arguments") or {}
        actions = _actions(tools)
        mapped = None
        if name == "start_stopwatch":
            if "add_timer" in actions:
                mapped = _new_call("invoke_action", {"name": "add_timer", "args": {"kind": "stopwatch", "start": True}})
            elif "open_canvas_tool" in tools:
                LEDGER.pending[key] = "start_stopwatch"
                mapped = _new_call("open_canvas_tool", {"tool": TIMERS})
                LEDGER.mapped[mapped.id] = None
                return mapped
        if name == "add_checklist" and isinstance(args.get("items"), list):
            items = [str(i)[:200] for i in args["items"]][:30]
            if "add_items" in actions:
                mapped = _new_call("invoke_action", {"name": "add_items", "args": {"items": items}})
            elif "open_canvas_tool" in tools:
                LEDGER.pending[key] = {"items": items}
                mapped = _new_call("open_canvas_tool", {"tool": CHECKLIST})
                LEDGER.mapped[mapped.id] = None
                return mapped
        if mapped:
            LEDGER.mapped[mapped.id] = {"name": name, "arguments": args}
        return mapped

    # -- the call -----------------------------------------------------------------------------------------------------
    async def chat_completion(self, messages: list[dict], tools: list[dict] | None = None, on_progress=None) -> Completion:
        from ..colab import ColabError
        session = self._session()
        loaded = session.loaded or {}
        if self.model and loaded.get("release_id") and self.model != loaded["release_id"]:
            raise ProviderError(f"{self.model.split('@')[0]} isn't the model loaded on Colab (that's "
                                f"{loaded['release_id'].split('@')[0]}). Pick it in the model list to load it.")
        tools_by_name = _tool_names(tools)
        key = turn_key(messages)
        hf = loaded.get("kind") in ("hf", "adapter")
        if not hf:
            owed = self._owed_action(key, messages, tools_by_name)
            if owed:
                action = f"{owed.name}:{owed.arguments.get('name')}"
                if not LEDGER.seen(key, action):
                    LEDGER.record(key, action)
                    return Completion(tool_calls=[owed], provider=self.name, model=loaded.get("release_id") or self.model,
                                      finish_reason="tool_calls")
        request = {"id": f"{key[:20]}-{len(messages)}"}
        if hf:
            request["messages"] = openai_messages(messages, bool(loaded.get("vision")))
            if tools:
                request["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                                      "parameters": t.get("parameters") or {"type": "object", "properties": {}}}}
                                    for t in tools]
        else:
            request["messages"] = sorrel_messages(messages)
        text: list[str] = []

        async def delta(t: str) -> None:
            text.append(t)
            await stream_text(t)
            if on_progress:
                await on_progress("".join(text), len("".join(text)))

        try:
            result = await session.chat(request, delta)
        except ColabError as e:
            raise ProviderError(f"{e} — {e.recover}" if e.recover else str(e)) from e
        model_id = result.get("release_id") or self.model
        if hf:
            return self._hf_completion(key, result, tools_by_name, model_id)
        calls = []
        for call in result.get("tool_calls") or []:
            action = str(call.get("name"))
            if LEDGER.seen(key, action):
                # A retry of a turn whose action already went to the app: say so instead of acting twice.
                return Completion(content="That was already done for this message, so I didn't do it again.",
                                  provider=self.name, model=model_id, finish_reason="stop")
            mapped = self.map_tool_call(key, call, tools_by_name)
            if not mapped:
                continue
            LEDGER.record(key, action)
            calls.append(mapped)
        content = result.get("content", "")
        if calls:
            content = ""
        elif not content and result.get("tool_calls"):
            content = "I can't do that from here yet."
        return Completion(content=content, tool_calls=calls, provider=self.name, model=model_id,
                          finish_reason="tool_calls" if calls else "stop")

    def _hf_completion(self, key: str, result: dict, tools_by_name: dict, model_id: str) -> Completion:
        from .openai_compat import calls_from_text, split_think_tags
        visible, thinking = split_think_tags(result.get("content") or "")
        calls = calls_from_text(visible, set(tools_by_name)) if tools_by_name else []
        kept = []
        for call in calls:
            action = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, default=str)[:500]}"
            if LEDGER.seen(key, action):
                continue  # the same action was already handed over for this turn
            LEDGER.record(key, action)
            kept.append(call)
        if calls and not kept:
            return Completion(content="That was already done for this message, so I didn't do it again.",
                              provider=self.name, model=model_id, thinking=thinking, finish_reason="stop")
        return Completion(content="" if kept else visible.strip(), tool_calls=kept, provider=self.name, model=model_id,
                          thinking=thinking, finish_reason="tool_calls" if kept else "stop")

    async def stream_chat(self, messages: list[dict]):
        result = await self.chat_completion(messages, [])
        yield result.content
