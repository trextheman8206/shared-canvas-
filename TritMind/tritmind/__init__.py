"""TritMind - an AI built from scratch around a ternary (-1 / 0 / +1) heart.

    from tritmind import TritMind, Config
    ai = TritMind(Config())          # wakes up the AI (loads its brain)
    ai.chat("hi!")                   # talk (it can call tools and look at images)
    ai.code("write a function ...")  # plan -> code -> test -> debug -> learn from bugs
    ai.think("hard question", depth=3)
    ai.watch("https://youtube.com/watch?v=...")   # learn from a video
    ai.debate(code)                  # five AI critics argue about your code
    ai.feel()                        # its ternary emotions right now

Heavy parts are imported lazily, so ``import tritmind`` is instant and works even
before torch / transformers are installed.
"""
from __future__ import annotations

from importlib import import_module
from typing import Any

from .config import Config
from .trits import TritVector

__version__ = "1.0.0"

_LAZY = {
    "TritMind": "agent",
    "EmotionEngine": "emotions",
    "MemoryStore": "memory",
    "BugBrain": "learning",
    "Sandbox": "sandbox",
    "ToolRegistry": "tools",
    "DeepThinker": "thinking",
    "CodeCouncil": "council",
    "Coder": "coder",
    "VideoLearner": "video",
    "GutInstinct": "tritnet",
    "make_brain": "brains",
    "ScriptedBrain": "brains",
    "Message": "brains",
    "Log": "log",
}

__all__ = ["Config", "TritVector", "__version__", *_LAZY]


def __getattr__(name: str) -> Any:
    if name in _LAZY:
        module = import_module(f".{_LAZY[name]}", __name__)
        return getattr(module, name)
    raise AttributeError(f"module 'tritmind' has no attribute {name!r}")
