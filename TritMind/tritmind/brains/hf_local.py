"""``HuggingFaceBrain`` - an open model running on your own GPU (TritMind's default brain on Colab).

The default model is ``Qwen/Qwen3.5-9B`` loaded in 4-bit, which fits a free Colab T4
(16 GB). It looks at images, calls tools natively and can think before it answers::

    from tritmind.brains.hf_local import HuggingFaceBrain
    brain = HuggingFaceBrain("Qwen/Qwen3.5-4B")      # downloads + loads the model (a few minutes)
    print(brain.complete("Say hi in five words."))

Heavy packages (torch, transformers, Pillow) are imported only when a model is
loaded, so ``import tritmind`` stays instant. Everything between "a list of
``Message`` objects" and "token ids" is done by small pure functions that are
unit-tested without a model:

* ``to_hf_messages``  - ``Message`` objects -> chat-template messages (+ the PIL images, in order)
* ``trim_messages`` / ``shrink_longest`` - make an over-long conversation fit the context window
* ``clean_decoded``   - cut generated text at the end-of-turn token and drop chat-control tokens
* ``StreamSplitter``  - split streamed text into thinking / answer pieces, hiding tool-call markup
* ``simple_prompt``   - a plain-text prompt for base models that have no chat template
"""
from __future__ import annotations

import contextlib
import dataclasses
import gc
import queue
import re
import sys
import threading
import time
from typing import Any, Callable, Iterable

from ..log import LogFn, ensure_log
from ..textutil import strip_thinking, truncate
from .base import Brain, BrainError, BrainReply, Message, ToolSpec
from .toolparse import parse_tool_calls, render_tool_call, render_tool_result, render_tools_prompt

DEFAULT_MODEL = "Qwen/Qwen3.5-9B"

# Tokens that end an assistant turn in popular chat formats (ChatML/Qwen, Llama 3, Gemma, Phi).
END_OF_TURN_TOKENS = ("<|im_end|>", "<|endoftext|>", "<|eot_id|>", "<|eom_id|>", "<end_of_turn>", "<|end|>")
# Markup the stream splitter understands (thinking blocks and tool calls).
_STREAM_TAGS = ("<think>", "</think>", "<thinking>", "</thinking>", "<tool_call>", "</tool_call>")
_PIP_HINT = "pip install -U torch transformers accelerate pillow"


# =========================================================================== pure helpers
def _keep_token(token: str) -> bool:
    """Special tokens that carry meaning for us (thinking / tool markup) are never stripped."""
    low = token.lower()
    return "think" in low or "tool" in low


def special_tokens_to_strip(tokenizer: Any) -> list[str]:
    """Chat-control tokens of ``tokenizer`` that should never reach the user.

    That is ``tokenizer.all_special_tokens`` plus every *added* token flagged as
    special (e.g. ``<|im_start|>``, which Qwen does not list in ``all_special_tokens``),
    minus anything containing "think" or "tool". Longest first, so replacing is safe.
    """
    tokens: set[str] = set()
    try:
        tokens.update(str(t) for t in (getattr(tokenizer, "all_special_tokens", None) or []))
    except Exception:  # pragma: no cover - exotic tokenizers
        pass
    decoder = getattr(tokenizer, "added_tokens_decoder", None) or {}
    try:
        for added in decoder.values():
            if getattr(added, "special", False):
                tokens.add(str(getattr(added, "content", added)))
    except Exception:  # pragma: no cover
        pass
    return sorted((t for t in tokens if t and not _keep_token(t)), key=len, reverse=True)


def clean_decoded(text: str, special_tokens: Iterable[str] = (), stop_markers: Iterable[str] | None = None) -> str:
    """Tidy raw generated text (decoded with ``skip_special_tokens=False``).

    1. cut at the first end-of-turn marker (default ``<|im_end|>`` / ``<|endoftext|>``) -
       anything after it is the model hallucinating the next turn;
    2. remove the remaining chat-control ``special_tokens`` (``<think>``/``<tool_call>``
       style tokens are always kept: the thinking and tool-call parsers need them).
    """
    if not text:
        return ""
    markers = END_OF_TURN_TOKENS[:2] if stop_markers is None else tuple(stop_markers)
    cut = len(text)
    for marker in markers:
        if marker:
            pos = text.find(marker)
            if pos != -1:
                cut = min(cut, pos)
    text = text[:cut]
    for token in sorted({t for t in special_tokens if t and not _keep_token(t)}, key=len, reverse=True):
        text = text.replace(token, "")
    return text.strip()


def _call_parts(call: Any) -> tuple[str, dict, str]:
    """(name, arguments, id) of a ToolCall or a plain dict."""
    if isinstance(call, dict):
        fn = call.get("function") if isinstance(call.get("function"), dict) else call
        args = fn.get("arguments") or {}
        return str(fn.get("name") or ""), dict(args) if isinstance(args, dict) else {"input": args}, str(call.get("id") or "")
    args = getattr(call, "arguments", None) or {}
    return str(getattr(call, "name", "")), dict(args) if isinstance(args, dict) else {"input": args}, str(getattr(call, "id", ""))


def _is_tool_text(msg: dict) -> bool:
    content = msg.get("content")
    return isinstance(content, str) and content.lstrip().startswith("<tool_response>")


def _prepend_text(msg: dict, text: str) -> dict:
    content = msg.get("content")
    if isinstance(content, list):
        parts = [dict(p) for p in content]
        for part in parts:
            if part.get("type") == "text":
                part["text"] = f"{text}\n\n{part.get('text', '')}"
                break
        else:
            parts.append({"type": "text", "text": text})
        return {**msg, "content": parts}
    return {**msg, "content": f"{text}\n\n{content or ''}".rstrip()}


def _merge_user(prev: dict, new: dict) -> None:
    """Fold ``new`` into the user message ``prev`` (some templates demand strict user/assistant alternation)."""
    a, b = prev.get("content"), new.get("content")
    if isinstance(a, str) and isinstance(b, str):
        prev["content"] = f"{a}\n\n{b}" if a else b
        return
    to_list = lambda c: [dict(p) for p in c] if isinstance(c, list) else ([{"type": "text", "text": c}] if c else [])  # noqa: E731
    prev["content"] = to_list(a) + to_list(b)


def to_hf_messages(
    messages: list[Message],
    *,
    native_tools: bool = True,
    tools_prompt: str = "",
    merge_system: bool = False,
    load_image: Callable[[Any], Any] | None = None,
) -> tuple[list[dict], list]:
    """Convert TritMind ``Message`` objects into Hugging Face chat-template messages.

    Returns ``(hf_messages, images)``. Rules (they match the Qwen3.5 template):

    * all system messages (plus ``tools_prompt`` for the text tool protocol) become ONE
      system message at the start - or, with ``merge_system=True`` (templates without a
      system role), are prepended to the first user turn;
    * a user message with images becomes ``[{"type": "image"}, ..., {"type": "text", ...}]``
      (the template only emits placeholders; the PIL images are returned separately, in
      order). Without ``load_image`` (no vision) images are replaced by a short note;
    * ``native_tools=True``: assistant ``tool_calls`` become
      ``[{"type": "function", "function": {"name": ..., "arguments": <dict>}}]`` and tool
      results ``{"role": "tool", "content": ...}``. ``native_tools=False``: calls are written
      into the assistant text with ``render_tool_call`` and results become user turns built
      with ``render_tool_result`` (consecutive results share one turn);
    * reasoning (``Message.thinking``) is never replayed to local models;
    * a conversation without any real user turn gets a short placeholder one (templates
      such as Qwen3.5 refuse to render without a user query).
    """
    system_parts = [str(m.content).strip() for m in messages if m.role == "system" and str(m.content or "").strip()]
    if tools_prompt:
        system_parts.append(tools_prompt.strip())
    system_text = "\n\n".join(system_parts)
    out: list[dict] = []
    images: list = []
    for m in messages:
        role = m.role
        if role == "system":
            continue
        if role == "user":
            text = str(m.content or "")
            parts: list[dict] = []
            notes: list[str] = []
            if m.images:
                if load_image is None:
                    notes.append(f"({len(m.images)} image(s) attached, but this model can't see images.)")
                else:
                    for src in m.images:
                        try:
                            img = load_image(src)
                        except Exception as exc:  # a bad path / URL must not break the conversation
                            notes.append(f"(An attached image could not be loaded: {type(exc).__name__}: {exc})")
                            continue
                        images.append(img)
                        parts.append({"type": "image"})
            if notes:
                text = (text + "\n\n" if text else "") + "\n".join(notes)
            msg: dict = {"role": "user", "content": parts + [{"type": "text", "text": text}] if parts else text}
            if out and out[-1]["role"] == "user":
                _merge_user(out[-1], msg)
            else:
                out.append(msg)
        elif role == "assistant":
            text = str(m.content or "")
            if m.tool_calls and native_tools:
                calls = []
                for call in m.tool_calls:
                    name, args, cid = _call_parts(call)
                    entry: dict = {"type": "function", "function": {"name": name, "arguments": args}}
                    if cid:
                        entry["id"] = cid
                    calls.append(entry)
                out.append({"role": "assistant", "content": text, "tool_calls": calls})
            elif m.tool_calls:
                rendered = "\n".join(render_tool_call(c) for c in m.tool_calls)
                out.append({"role": "assistant", "content": f"{text.rstrip()}\n\n{rendered}" if text.strip() else rendered})
            else:
                out.append({"role": "assistant", "content": text})
        elif role == "tool":
            content = str(m.content or "")
            if native_tools:
                msg = {"role": "tool", "content": content}
                if m.name:
                    msg["name"] = m.name
                if m.tool_call_id:
                    msg["tool_call_id"] = m.tool_call_id
                out.append(msg)
            else:
                block = render_tool_result(content, m.name)
                if out and out[-1]["role"] == "user" and _is_tool_text(out[-1]):
                    out[-1]["content"] += "\n" + block
                elif out and out[-1]["role"] == "user":
                    _merge_user(out[-1], {"role": "user", "content": block})
                else:
                    out.append({"role": "user", "content": block})
    if not any(msg["role"] == "user" and not _is_tool_text(msg) for msg in out):
        out.insert(0, {"role": "user", "content": "(Please continue.)"})
    if system_text:
        if merge_system:
            idx = next((i for i, msg in enumerate(out) if msg["role"] == "user"), 0)
            out[idx] = _prepend_text(out[idx], system_text)
        else:
            out.insert(0, {"role": "system", "content": system_text})
    return out, images


def simple_prompt(hf_messages: list[dict]) -> str:
    """A plain prompt for base models that ship without a chat template."""
    lines = []
    for msg in hf_messages:
        content = msg.get("content")
        if isinstance(content, list):
            content = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text")
        role = {"tool": "Tool result"}.get(msg.get("role", ""), str(msg.get("role", "")).capitalize())
        lines.append(f"### {role}:\n{content or ''}".rstrip())
    lines.append("### Assistant:\n")
    return "\n\n".join(lines)


def trim_messages(messages: list[Message]) -> list[Message] | None:
    """Drop the oldest conversation round; keep every system message and the latest user turn.

    A round runs from one user message up to (not including) the next one, so tool calls
    and their results are always dropped together. Returns ``None`` when only one round is
    left (nothing more can be dropped).
    """
    system = [m for m in messages if m.role == "system"]
    rest = [m for m in messages if m.role != "system"]
    user_positions = [i for i, m in enumerate(rest) if m.role == "user"]
    if len(user_positions) < 2:
        return None
    return system + rest[user_positions[1]:]


def shrink_longest(messages: list[Message], min_chars: int = 600) -> list[Message] | None:
    """Last resort when one round is still too long: halve the longest message text.

    Keeps the start and the end of that text (``textutil.truncate``). ``None`` when every
    message is already short.
    """
    if not messages:
        return None
    idx = max(range(len(messages)), key=lambda i: len(str(messages[i].content or "")))
    text = str(messages[idx].content or "")
    if len(text) < min_chars:
        return None
    limit = len(text) // 2
    shorter = truncate(text, limit=limit, keep_tail=min(limit // 3, 2000))
    out = list(messages)
    out[idx] = dataclasses.replace(messages[idx], content=shorter)
    return out


class StreamSplitter:
    """Turn raw streamed model text into ``("think", text)`` / ``("text", text)`` pieces.

    * ``<think>...</think>`` content is reported as "think" (``assume_open=True`` when the
      chat template already opened the block in the prompt);
    * ``<tool_call>...</tool_call>`` blocks are hidden (the parser reads them later);
    * chat-control tokens such as ``<|im_end|>`` are dropped;
    * tags split across chunks are handled by holding back a short tail;
    * leading whitespace of each new section is removed.
    """

    def __init__(self, special_tokens: Iterable[str] = (), assume_open: bool = False):
        self.mode = "think" if assume_open else "text"
        self._resume = "text"
        drop = {t for t in special_tokens if t and not _keep_token(t)}
        self._markers = sorted(set(_STREAM_TAGS) | drop, key=len, reverse=True)
        self._buf = ""
        self._fresh = True

    def _find(self, text: str) -> tuple[int, str | None]:
        best_pos, best = -1, None
        for marker in self._markers:  # longest first, so ties go to the longer marker
            pos = text.find(marker)
            if pos != -1 and (best_pos == -1 or pos < best_pos):
                best_pos, best = pos, marker
        return best_pos, best

    def _held_tail(self, text: str) -> int:
        hold = 0
        for marker in self._markers:
            for k in range(min(len(marker) - 1, len(text)), hold, -1):
                if text.endswith(marker[:k]):
                    hold = k
                    break
        return hold

    def _emit(self, out: list[tuple[str, str]], text: str) -> None:
        if not text or self.mode == "tool":
            return
        if self._fresh:
            text = text.lstrip()
            if not text:
                return
            self._fresh = False
        kind = "think" if self.mode == "think" else "text"
        if out and out[-1][0] == kind:
            out[-1] = (kind, out[-1][1] + text)
        else:
            out.append((kind, text))

    def _switch(self, marker: str) -> None:
        if marker in ("<think>", "<thinking>"):
            if self.mode != "tool":
                self.mode, self._fresh = "think", True
        elif marker in ("</think>", "</thinking>"):
            if self.mode == "think":
                self.mode, self._fresh = "text", True
        elif marker == "<tool_call>":
            if self.mode != "tool":
                self._resume, self.mode = self.mode, "tool"
        elif marker == "</tool_call>":
            if self.mode == "tool":
                self.mode, self._fresh = self._resume, True
        # any other marker is a chat-control token: simply dropped

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        """Add a chunk; return the pieces that are safe to show now."""
        if not chunk:
            return []
        self._buf += chunk
        out: list[tuple[str, str]] = []
        while self._buf:
            pos, marker = self._find(self._buf)
            if marker is None:
                hold = self._held_tail(self._buf)
                ready, self._buf = (self._buf[: len(self._buf) - hold], self._buf[len(self._buf) - hold :]) if hold else (self._buf, "")
                self._emit(out, ready)
                break
            self._emit(out, self._buf[:pos])
            self._buf = self._buf[pos + len(marker) :]
            self._switch(marker)
        return out

    def flush(self) -> list[tuple[str, str]]:
        """Emit whatever is still held back (call once at the end of the stream)."""
        out: list[tuple[str, str]] = []
        rest, self._buf = self._buf, ""
        self._emit(out, rest)
        return out


class _ConsolePrinter:
    """Prints streamed pieces to stdout: the thinking after a 💭, then the answer. Never raises."""

    def __init__(self, stream: Any = None):
        self.stream = stream
        self.last: str | None = None

    def __call__(self, kind: str, text: str) -> None:
        prefix = ""
        if kind != self.last:
            head = "💭 " if kind == "think" else ""
            prefix = head if self.last is None else "\n\n" + head
            self.last = kind
        self._write(prefix + text)

    def finish(self) -> None:
        if self.last is not None:
            self._write("\n")

    def _write(self, text: str) -> None:
        stream = self.stream or sys.stdout
        try:
            stream.write(text)
            stream.flush()
        except UnicodeEncodeError:  # e.g. a Windows console without UTF-8
            enc = getattr(stream, "encoding", None) or "ascii"
            try:
                stream.write(text.encode(enc, "replace").decode(enc, "replace"))
                stream.flush()
            except Exception:
                pass
        except Exception:  # printing progress must never break generation
            pass


class _Emitter:
    """Routes stream pieces to ``on_token`` (answer text only) or to the console."""

    def __init__(self, on_token: Callable[[str], None] | None, printer: _ConsolePrinter | None, splitter: StreamSplitter, log: LogFn, who: str):
        self.on_token = on_token
        self.printer = printer
        self.splitter = splitter
        self.log = log
        self.who = who

    def _send(self, pieces: list[tuple[str, str]]) -> None:
        for kind, text in pieces:
            if self.printer is not None:
                self.printer(kind, text)
            if self.on_token is not None and kind == "text":
                try:
                    self.on_token(text)
                except Exception as exc:  # a broken UI callback must never break the AI
                    self.log(self.who, f"on_token callback failed ({type(exc).__name__}: {exc}); streaming to it stopped", "warn")
                    self.on_token = None

    def feed(self, chunk: str) -> None:
        self._send(self.splitter.feed(chunk))

    def finish(self) -> None:
        self._send(self.splitter.flush())
        if self.printer is not None:
            self.printer.finish()


def _normalize_quantize(value: Any) -> str:
    text = str(value or "none").strip().lower().replace("-", "").replace("_", "")
    if text in ("4bit", "4", "int4", "nf4", "fp4", "bnb4", "4b"):
        return "4bit"
    if text in ("8bit", "8", "int8", "bnb8", "8b"):
        return "8bit"
    return "none"


def _seq_len(inputs: Any) -> int:
    ids = inputs["input_ids"]
    shape = getattr(ids, "shape", None)
    if shape is not None:
        return int(shape[-1])
    return len(ids[0])


def _new_token_ids(output: Any, prompt_len: int) -> list[int]:
    seq = getattr(output, "sequences", output)
    row = seq[0][prompt_len:]
    values = row.tolist() if hasattr(row, "tolist") else list(row)
    return [int(v) for v in values]


def _inference_mode() -> Any:
    try:
        import torch

        return torch.inference_mode()
    except Exception:  # torch missing (tests with fakes)
        return contextlib.nullcontext()


def _is_oom(exc: BaseException) -> bool:
    name = type(exc).__name__
    return name in ("OutOfMemoryError", "OutOfMemoryException") or "out of memory" in str(exc).lower()


def friendly_load_error(exc: BaseException, model_id: str, transformers_version: str = "") -> BrainError:
    """Explain a model-loading failure in plain words, with the fix to try."""
    text = str(exc)
    low = text.lower()
    if isinstance(exc, ImportError):
        if "bitsandbytes" in low:
            return BrainError(
                "4-bit / 8-bit loading needs the bitsandbytes package: pip install -U bitsandbytes "
                f"(or use quantize='none' with a smaller model). Details: {text}"
            )
        if "accelerate" in low:
            return BrainError(f"Loading {model_id} on a GPU needs accelerate: pip install -U accelerate. Details: {text}")
        return BrainError(f"A package needed for the local brain is missing ({text}). Try: {_PIP_HINT}")
    if _is_oom(exc):
        return BrainError(
            f"Out of GPU memory while loading {model_id}. Try quantize='4bit' or a smaller model such as "
            "Qwen/Qwen3.5-4B or Qwen/Qwen3.5-2B (in Colab: Runtime > Restart session frees the memory)."
        )
    if ("does not recognize this architecture" in low or "unrecognized configuration class" in low
            or ("model type" in low and "recogni" in low) or (isinstance(exc, KeyError) and "qwen" in low)):
        version = f" ({transformers_version})" if transformers_version else ""
        return BrainError(
            f"This version of transformers{version} doesn't know {model_id}'s architecture. "
            f"Upgrade it: pip install -U transformers (then restart the runtime). Details: {text}"
        )
    if isinstance(exc, OSError):
        return BrainError(
            f"Couldn't download or open {model_id}: {text}. Check the model id and your internet connection; "
            "gated models need a Hugging Face token (HF_TOKEN)."
        )
    if isinstance(exc, BrainError):
        return exc
    return BrainError(f"Couldn't load {model_id}: {type(exc).__name__}: {text}")


def _template_text(obj: Any) -> str:
    template = getattr(obj, "chat_template", None)
    if isinstance(template, dict):
        return str(template.get("default") or "\n".join(str(v) for v in template.values()))
    return str(template or "")


# =========================================================================== the brain
class HuggingFaceBrain(Brain):
    """An open model from the Hugging Face Hub running locally (GPU strongly recommended).

    Args:
        model_id: Hub id or local folder, e.g. ``"Qwen/Qwen3.5-9B"``.
        quantize: ``"4bit"`` (default, needs bitsandbytes + a CUDA GPU), ``"8bit"`` or ``"none"``.
        max_new_tokens: default answer length limit (thinking counts too).
        temperature, top_p, top_k: sampling settings (temperature 0 = greedy).
        stream: print the answer live to stdout when no ``on_token`` callback is given.
        device_map: passed to ``from_pretrained`` on a GPU (``"auto"``).
        trust_remote_code: allow model repos that ship their own Python code.
        max_image_side: images are shrunk so their longest side is at most this many pixels.
        context_tokens: the context window to stay inside (old turns are trimmed beyond it).
        log: TritMind log function.
        load: load the model right away (``False`` lets you call ``load()`` later).
    """

    supports_native_tools = True
    supports_parallel = False  # one GPU, one generation at a time

    def __init__(
        self,
        model_id: str = DEFAULT_MODEL,
        quantize: str = "4bit",
        max_new_tokens: int = 4096,
        temperature: float = 0.6,
        top_p: float = 0.95,
        top_k: int = 20,
        stream: bool = True,
        device_map: str | None = "auto",
        trust_remote_code: bool = False,
        max_image_side: int = 1024,
        context_tokens: int = 32768,
        log: LogFn | None = None,
        load: bool = True,
        dtype: str = "auto",
    ):
        self.model_id = model_id or DEFAULT_MODEL
        self.dtype_choice = str(dtype or "auto").lower()
        self.quantize = quantize
        self.max_new_tokens = int(max_new_tokens)
        self.temperature = float(temperature)
        self.top_p = float(top_p)
        self.top_k = int(top_k)
        self.stream = bool(stream)
        self.device_map = device_map
        self.trust_remote_code = bool(trust_remote_code)
        self.max_image_side = int(max_image_side)
        self.context_tokens = int(context_tokens)
        self.log = ensure_log(log)
        self.name = f"hf:{self.model_id}"
        self.context_chars = max(8_000, (self.context_tokens - self.max_new_tokens) * 3)
        self.stream_timeout = 600.0  # seconds to wait for the next streamed token
        self.who = "brain"
        # filled by load()
        self.model: Any = None
        self.processor: Any = None
        self.tokenizer: Any = None
        self.device: Any = "cpu"
        self.dtype: Any = None
        self.model_kind = ""
        self.supports_vision = False
        self.supports_thinking = False
        self._template = ""
        self._thinking_flag = False
        self._native_template_tools = True
        self._merge_system = False
        self._strip_tokens: list[str] = []
        self._stop_markers: list[str] = list(END_OF_TURN_TOKENS[:2])
        self._eos_ids: list[int] = []
        self._pad_id: int | None = None
        self._lock = threading.Lock()
        if load:
            self.load()

    # ------------------------------------------------------------------ loading
    def load(self) -> "HuggingFaceBrain":
        """Download (first time) and load the model + processor. Safe to call twice."""
        if self.model is not None:
            return self
        try:
            import torch
            import transformers
        except ImportError as exc:
            raise BrainError(f"The local brain needs PyTorch and transformers ({exc}). Install them: {_PIP_HINT}") from exc
        version = getattr(transformers, "__version__", "")
        t0 = time.time()
        cuda = bool(torch.cuda.is_available())
        where = "CPU"
        if cuda:
            try:
                where = f"GPU {torch.cuda.get_device_name(0)}"
            except Exception:
                where = "GPU"
        quant = _normalize_quantize(self.quantize)
        if quant != "none" and not cuda:
            self.log(self.who, f"{quant} quantization needs an NVIDIA GPU - loading full precision on the CPU instead (slow).", "warn")
            quant = "none"
        if cuda:
            try:
                dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
            except Exception:
                dtype = torch.float16
        else:
            dtype = torch.float32
        forced = {"float16": torch.float16, "fp16": torch.float16, "half": torch.float16, "bfloat16": torch.bfloat16,
                  "bf16": torch.bfloat16, "float32": torch.float32, "fp32": torch.float32}.get(self.dtype_choice)
        if forced is not None:
            dtype = forced  # e.g. Config(dtype="float32") if a model misbehaves in float16 on a T4
        self.log(self.who, f"Waking up {self.model_id} on the {where} ({quant if quant != 'none' else str(dtype).replace('torch.', '')}) ...", "brain")
        try:
            processor, tokenizer = self._load_processor(transformers)
            kwargs: dict = {"trust_remote_code": self.trust_remote_code}
            if quant != "none":
                kwargs["quantization_config"] = self._quant_config(transformers, quant, dtype)
            if cuda and (self.device_map or quant != "none"):
                kwargs["device_map"] = self.device_map or "auto"
            model, kind = self._load_model(transformers, dtype, kwargs)
            if cuda and quant == "none" and "device_map" not in kwargs:
                model = model.to("cuda")
            model.eval()
        except BrainError:
            raise
        except Exception as exc:
            if cuda and _is_oom(exc):
                with contextlib.suppress(Exception):
                    torch.cuda.empty_cache()
            raise friendly_load_error(exc, self.model_id, version) from exc
        self.model, self.processor, self.tokenizer, self.dtype, self.model_kind = model, processor, tokenizer, dtype, kind
        self.device = self._model_device(model)
        self._configure_from_tokenizer(model)
        self.log(
            self.who,
            f"{self.model_id} is ready after {time.time() - t0:.1f}s on {self.device} "
            f"(vision {'on' if self.supports_vision else 'off'}, thinking {'on' if self.supports_thinking else 'off'}).",
            "success",
        )
        return self

    def _load_processor(self, transformers: Any) -> tuple[Any, Any]:
        """AutoProcessor (vision) with a fallback to AutoTokenizer (text only)."""
        processor = None
        try:
            loaded = transformers.AutoProcessor.from_pretrained(self.model_id, trust_remote_code=self.trust_remote_code)
            if getattr(loaded, "tokenizer", None) is not None:
                processor = loaded
            elif hasattr(loaded, "apply_chat_template") and hasattr(loaded, "decode"):
                return None, loaded  # AutoProcessor handed back a plain tokenizer (text-only model)
        except Exception as exc:
            hint = " Install torchvision (pip install torchvision) to let the model see images." if "torchvision" in str(exc).lower() else ""
            self.log(self.who, f"No multimodal processor for {self.model_id} ({type(exc).__name__}: {truncate(str(exc), 200)}); using text only.{hint}", "warn")
        if processor is not None:
            return processor, processor.tokenizer
        tokenizer = transformers.AutoTokenizer.from_pretrained(self.model_id, trust_remote_code=self.trust_remote_code)
        return None, tokenizer

    @staticmethod
    def _quant_config(transformers: Any, quant: str, compute_dtype: Any) -> Any:
        config_cls = getattr(transformers, "BitsAndBytesConfig")
        if quant == "8bit":
            return config_cls(load_in_8bit=True)
        return config_cls(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=compute_dtype,
            bnb_4bit_use_double_quant=True,
        )

    def _load_model(self, transformers: Any, dtype: Any, kwargs: dict) -> tuple[Any, str]:
        """Try the multimodal auto class first, then the plain causal-LM one."""
        errors: list[BaseException] = []
        for kind, cls_name in (("image-text-to-text", "AutoModelForImageTextToText"), ("causal-lm", "AutoModelForCausalLM")):
            cls = getattr(transformers, cls_name, None)
            if cls is None:
                continue
            try:
                return self._from_pretrained(cls, dtype, dict(kwargs)), kind
            except (ValueError, KeyError) as exc:
                if "unrecognized configuration class" in str(exc).lower():
                    errors.append(exc)  # this auto class doesn't cover the model - try the next one
                    continue
                raise
        if errors:
            raise errors[-1]
        raise BrainError("transformers has neither AutoModelForImageTextToText nor AutoModelForCausalLM - please upgrade it.")

    def _from_pretrained(self, cls: Any, dtype: Any, kwargs: dict) -> Any:
        """``cls.from_pretrained`` with ``dtype=`` (transformers 5) -> ``torch_dtype=`` (4.x) and accelerate fallbacks."""
        try:
            try:
                return cls.from_pretrained(self.model_id, dtype=dtype, **kwargs)
            except TypeError as exc:
                if "dtype" not in str(exc):
                    raise
                return cls.from_pretrained(self.model_id, torch_dtype=dtype, **kwargs)
        except (ValueError, ImportError) as exc:
            if "device_map" in kwargs and "accelerate" in str(exc).lower() and "quantization_config" not in kwargs:
                self.log(self.who, "accelerate is not installed - loading without device_map (pip install accelerate is recommended).", "warn")
                kwargs.pop("device_map")
                return self._from_pretrained(cls, dtype, kwargs)
            raise

    @staticmethod
    def _model_device(model: Any) -> Any:
        device = getattr(model, "device", None)
        if device is not None:
            return device
        try:
            return next(model.parameters()).device
        except Exception:
            return "cpu"

    def _configure_from_tokenizer(self, model: Any) -> None:
        """Work out template features, special tokens and stop ids once after loading."""
        tok = self.tokenizer
        template = _template_text(self.processor) if self.processor is not None else ""
        self._template = template or _template_text(tok)
        self._thinking_flag = "enable_thinking" in self._template
        self.supports_thinking = self._thinking_flag or "<think>" in self._template
        self._native_template_tools = bool(self._template)
        self.supports_vision = bool(
            self.processor is not None and getattr(self.processor, "image_processor", None) is not None and self.model_kind == "image-text-to-text"
        )
        self._strip_tokens = special_tokens_to_strip(tok)
        strip = set(self._strip_tokens)
        eos_token = getattr(tok, "eos_token", None)
        markers = [t for t in END_OF_TURN_TOKENS if t in strip]
        if eos_token and eos_token in strip and eos_token not in markers:
            markers.append(str(eos_token))
        self._stop_markers = markers or list(END_OF_TURN_TOKENS[:2])
        ids: set[int] = set()
        gen_cfg = getattr(model, "generation_config", None)
        gen_eos = getattr(gen_cfg, "eos_token_id", None)
        for value in gen_eos if isinstance(gen_eos, (list, tuple)) else [gen_eos]:
            if isinstance(value, int):
                ids.add(value)
        if isinstance(getattr(tok, "eos_token_id", None), int):
            ids.add(tok.eos_token_id)
        unk = getattr(tok, "unk_token_id", None)
        for marker in self._stop_markers:
            with contextlib.suppress(Exception):
                tid = tok.convert_tokens_to_ids(marker)
                if isinstance(tid, int) and tid >= 0 and tid != unk:
                    ids.add(tid)
        self._eos_ids = sorted(ids)
        pad = getattr(tok, "pad_token_id", None)
        self._pad_id = pad if isinstance(pad, int) else (self._eos_ids[0] if self._eos_ids else None)

    # ------------------------------------------------------------------ chat
    def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        thinking: bool = False,
        effort: str | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> BrainReply:
        """Generate the next assistant turn (``effort`` is ignored by local models)."""
        if self.model is None or self.tokenizer is None:
            raise BrainError(f"The local model {self.model_id} is not loaded - call .load() first.")
        if not messages:
            raise BrainError("chat() needs at least one message.")
        with self._lock:
            return self._chat_locked(list(messages), list(tools or []), temperature, max_tokens, bool(thinking), on_token)

    def _image_loader(self) -> Callable[[Any], Any] | None:
        if not self.supports_vision:
            return None
        from ..vision import load_image

        side = self.max_image_side
        return lambda src: load_image(src, max_side=side)

    def _apply_template(self, hf_messages: list[dict], tool_dicts: list[dict] | None, thinking: bool) -> str:
        if not self._template:
            return simple_prompt(hf_messages)
        target = self.processor if self.processor is not None else self.tokenizer
        kwargs: dict = {"add_generation_prompt": True, "tokenize": False}
        if tool_dicts:
            kwargs["tools"] = tool_dicts
        if self._thinking_flag:
            kwargs["enable_thinking"] = bool(thinking)
        out = target.apply_chat_template(hf_messages, **kwargs)
        if isinstance(out, (list, tuple)):
            out = out[0] if out else ""
        if not isinstance(out, str):
            raise TypeError(f"the chat template returned {type(out).__name__}, not text")
        return out

    def _render(self, messages: list[Message], tools: list[ToolSpec], thinking: bool) -> tuple[str, list]:
        """Render with the chat template, falling back to text tools / a merged system prompt."""
        native = self._native_template_tools
        loader = self._image_loader()
        has_tool_history = any(m.role == "tool" or m.tool_calls for m in messages)
        last: BaseException | None = None
        for _ in range(4):
            hf_messages, images = to_hf_messages(
                messages,
                native_tools=native,
                tools_prompt="" if (native or not tools) else render_tools_prompt(tools),
                merge_system=self._merge_system,
                load_image=loader,
            )
            try:
                prompt = self._apply_template(hf_messages, [t.to_openai() for t in tools] if (tools and native) else None, thinking)
                return prompt, images
            except Exception as exc:  # jinja TemplateError, TypeError, ...
                last = exc
                low = str(exc).lower()
                if not self._merge_system and "system" in low:
                    self._merge_system = True
                    self.log(self.who, "This chat template has no system role - my instructions go into the first user message.", "warn")
                    continue
                if native and (tools or has_tool_history):
                    native = False
                    self._native_template_tools = False
                    self.log(self.who, f"The chat template couldn't render tools ({truncate(str(exc), 160)}); using the text tool protocol.", "warn")
                    continue
                break
        raise BrainError(f"Couldn't format the conversation with {self.model_id}'s chat template: {type(last).__name__}: {last}")

    def _encode(self, prompt: str, images: list) -> Any:
        if self.processor is not None and (images or self.supports_vision):
            kwargs: dict = {"text": [prompt], "return_tensors": "pt"}
            if images:
                kwargs["images"] = images
            bos = getattr(self.tokenizer, "bos_token", None)
            if bos and prompt.startswith(str(bos)):
                kwargs["add_special_tokens"] = False  # the template already wrote BOS
            return self.processor(**kwargs)
        return self.tokenizer([prompt], return_tensors="pt", add_special_tokens=False)

    def _prepare(self, messages: list[Message], tools: list[ToolSpec], thinking: bool, budget: int) -> tuple[str, Any, int]:
        """Render + tokenise, trimming old turns until the prompt fits ``budget`` tokens."""
        prompt, images = self._render(messages, tools, thinking)
        inputs = self._encode(prompt, images)
        n_prompt = _seq_len(inputs)
        steps = 0
        while n_prompt > budget and steps < 60:
            smaller = trim_messages(messages) or shrink_longest(messages)
            if smaller is None:
                self.log(self.who, f"The prompt has {n_prompt} tokens - more than my {budget}-token budget - and can't be shortened further.", "warn")
                break
            messages, steps = smaller, steps + 1
            prompt, images = self._render(messages, tools, thinking)
            inputs = self._encode(prompt, images)
            n_prompt = _seq_len(inputs)
        if steps:
            self.log(self.who, f"Trimmed the conversation ({steps} step(s)) to fit the {self.context_tokens}-token context.", "warn")
        return prompt, inputs, n_prompt

    def _generation_kwargs(self, max_new: int, temperature: float) -> dict:
        sample = temperature > 0
        kwargs: dict = {"max_new_tokens": max_new, "do_sample": sample}
        if sample:
            kwargs.update(temperature=temperature, top_p=self.top_p, top_k=self.top_k)
        else:
            kwargs.update(temperature=None, top_p=None, top_k=None)
        if self._eos_ids:
            kwargs["eos_token_id"] = list(self._eos_ids)
        if self._pad_id is not None:
            kwargs["pad_token_id"] = self._pad_id
        return kwargs

    def _to_device(self, inputs: Any) -> dict:
        moved = {}
        items = inputs.items() if hasattr(inputs, "items") else dict(inputs).items()
        for key, value in items:
            if hasattr(value, "to"):
                try:
                    if self.dtype is not None and getattr(value, "is_floating_point", lambda: False)():
                        value = value.to(device=self.device, dtype=self.dtype)
                    else:
                        value = value.to(self.device)
                except Exception:
                    pass
            moved[key] = value
        return moved

    def _make_streamer(self) -> Any:
        from transformers import TextIteratorStreamer

        return TextIteratorStreamer(self.tokenizer, skip_prompt=True, skip_special_tokens=False, timeout=self.stream_timeout)

    def _run_generate(self, inputs: dict, gen_kwargs: dict, emitter: _Emitter | None) -> Any:
        if emitter is None:
            with _inference_mode():
                return self.model.generate(**inputs, **gen_kwargs)
        streamer = self._make_streamer()
        result: dict = {}

        def work() -> None:
            try:
                with _inference_mode():  # inference mode is per thread
                    result["out"] = self.model.generate(**inputs, **gen_kwargs, streamer=streamer)
            except BaseException as exc:  # handed to the main thread below
                result["error"] = exc
                with contextlib.suppress(Exception):
                    streamer.end()  # unblock the consumer loop

        worker = threading.Thread(target=work, name="tritmind-generate", daemon=True)
        worker.start()
        try:
            for chunk in streamer:
                emitter.feed(chunk)
        except queue.Empty:
            result.setdefault("error", BrainError(f"The model produced no token for {self.stream_timeout:.0f}s while streaming."))
        worker.join()
        emitter.finish()
        if "error" in result:
            raise result["error"]
        return result["out"]

    def _generate(self, inputs: dict, gen_kwargs: dict, emitter: _Emitter | None) -> Any:
        """Generate; if the model rejects an extra processor output (e.g. ``mm_token_type_ids``), drop it once."""
        try:
            return self._run_generate(inputs, gen_kwargs, emitter)
        except (TypeError, ValueError) as exc:
            extra = [k for k in inputs if k not in ("input_ids", "attention_mask") and k in str(exc)]
            if not extra:
                raise
            self.log(self.who, f"The model doesn't take {extra}; generating without it.", "warn")
            return self._run_generate({k: v for k, v in inputs.items() if k not in extra}, gen_kwargs, emitter)

    def _chat_locked(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        temperature: float | None,
        max_tokens: int | None,
        thinking: bool,
        on_token: Callable[[str], None] | None,
    ) -> BrainReply:
        t0 = time.time()
        temp = self.temperature if temperature is None else float(temperature)
        max_new = max(1, int(max_tokens or self.max_new_tokens))
        budget = max(256, self.context_tokens - max_new)
        prompt, inputs, n_prompt = self._prepare(messages, tools, thinking, budget)
        assume_open = prompt.rstrip().endswith("<think>")
        emitter = None
        if on_token is not None or self.stream:
            printer = _ConsolePrinter() if on_token is None else None
            emitter = _Emitter(on_token, printer, StreamSplitter(self._strip_tokens, assume_open=assume_open), self.log, self.who)
        try:
            output = self._generate(self._to_device(inputs), self._generation_kwargs(max_new, temp), emitter)
        except BrainError:
            raise
        except Exception as exc:
            if _is_oom(exc):
                with contextlib.suppress(Exception):
                    import torch

                    torch.cuda.empty_cache()
                raise BrainError(
                    "Out of GPU memory while generating. Start a fresh chat (shorter history), lower max_new_tokens, "
                    "or use a smaller model / quantize='4bit'."
                ) from exc
            raise BrainError(f"Generation with {self.model_id} failed: {type(exc).__name__}: {exc}") from exc
        new_ids = _new_token_ids(output, n_prompt)
        raw = self.tokenizer.decode(new_ids, skip_special_tokens=False)
        hit_limit = len(new_ids) >= max_new and not (new_ids and new_ids[-1] in self._eos_ids)
        text = clean_decoded(raw, self._strip_tokens, self._stop_markers)
        visible, thought = strip_thinking(text, assume_open=assume_open)
        calls: list = []
        if tools:
            visible, calls = parse_tool_calls(visible, tools)
            if not calls and not visible and not hit_limit and "<tool_call>" in thought:
                # small models sometimes call a tool without closing </think> first
                thought, calls = parse_tool_calls(thought, tools)
        stop = "tool_use" if calls else ("max_tokens" if hit_limit else "end")
        usage = {"prompt_tokens": n_prompt, "completion_tokens": len(new_ids), "seconds": round(time.time() - t0, 2)}
        return BrainReply(text=visible, thinking=thought, tool_calls=calls, stop_reason=stop, usage=usage, raw=raw)

    # ------------------------------------------------------------------ cleanup
    def close(self) -> None:
        """Free the model and (on a GPU) its memory. Safe to call twice."""
        had_model = self.model is not None
        self.model = None
        self.processor = None
        self.tokenizer = None
        gc.collect()
        if had_model:
            with contextlib.suppress(Exception):
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            self.log(self.who, f"{self.model_id} unloaded.", "brain")


__all__ = [
    "DEFAULT_MODEL",
    "END_OF_TURN_TOKENS",
    "HuggingFaceBrain",
    "StreamSplitter",
    "clean_decoded",
    "friendly_load_error",
    "shrink_longest",
    "simple_prompt",
    "special_tokens_to_strip",
    "to_hf_messages",
    "trim_messages",
]
