"""Language-model backends ("brains") and a factory that builds one from a Config.

Heavy backends are imported lazily, so ``import tritmind`` works without torch,
transformers or the anthropic SDK installed.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from .base import Brain, BrainError, BrainReply, Message, ToolCall, ToolSpec
from .mock import ScriptedBrain
from .toolparse import parse_tool_calls, render_tool_call, render_tool_result, render_tools_prompt

if TYPE_CHECKING:  # pragma: no cover
    from ..config import Config

__all__ = [
    "Brain",
    "BrainError",
    "BrainReply",
    "Message",
    "ToolCall",
    "ToolSpec",
    "ScriptedBrain",
    "make_brain",
    "parse_tool_calls",
    "render_tool_call",
    "render_tool_result",
    "render_tools_prompt",
]


def make_brain(config: "Config", log=None) -> Brain:
    """Build the brain named by ``config.brain``: "hf", "openai", "claude" or "mock"."""
    kind = (config.brain or "hf").lower()
    if kind in ("hf", "huggingface", "local", "transformers"):
        from .hf_local import HuggingFaceBrain

        return HuggingFaceBrain(
            config.model,
            quantize=config.quantize,
            max_new_tokens=config.max_new_tokens,
            temperature=config.temperature,
            top_p=config.top_p,
            top_k=config.top_k,
            stream=config.stream,
            dtype=getattr(config, "dtype", "auto"),
            log=log,
        )
    if kind in ("openai", "ollama", "lmstudio", "vllm", "server"):
        from .openai_compat import OpenAICompatBrain

        return OpenAICompatBrain(
            base_url=config.base_url,
            model=config.model,
            api_key=config.api_key,
            max_tokens=config.max_new_tokens,
            temperature=config.temperature,
            log=log,
        )
    if kind in ("claude", "anthropic"):
        from .anthropic_api import ClaudeBrain

        return ClaudeBrain(model=config.claude_model, api_key=config.api_key, effort=config.claude_effort, log=log)
    if kind in ("mock", "scripted", "fake"):
        return ScriptedBrain(default="(mock brain) I am running without a real language model.")
    raise BrainError(f"unknown brain {config.brain!r}; use 'hf', 'openai', 'claude' or 'mock'")
