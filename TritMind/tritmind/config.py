"""Every setting TritMind has, in one dataclass.

The Colab notebook shows these as a form. Change them before waking the AI up::

    from tritmind import Config, TritMind
    ai = TritMind(Config(model="Qwen/Qwen3.5-4B", thinking_depth=2))
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields
from typing import Any


def in_colab() -> bool:
    try:
        import google.colab  # noqa: F401

        return True
    except Exception:
        return False


def default_data_dir() -> str:
    """Where memories live. Google Drive (if mounted) so they survive Colab restarts."""
    env = os.environ.get("TRITMIND_DATA")
    if env:
        return env
    drive = "/content/drive/MyDrive"
    if os.path.isdir(drive):
        return os.path.join(drive, "TritMind")
    if in_colab():
        return "/content/tritmind_data"
    return os.path.join(os.getcwd(), "tritmind_data")


# Models that fit Colab's free T4 GPU (16 GB). The first one is the default.
RECOMMENDED_MODELS = {
    "Qwen/Qwen3.5-9B": "best quality that fits a free T4 (use 4-bit); vision + tools + thinking",
    "Qwen/Qwen3.5-4B": "faster, still sees images and calls tools",
    "Qwen/Qwen3.5-2B": "small and quick",
    "Qwen/Qwen3.5-0.8B": "tiny - for testing on a CPU",
    "google/gemma-4-E4B-it": "alternative family from Google (vision)",
}


@dataclass
class Config:
    # ---- identity
    name: str = "Trit"

    # ---- brain (the language model that does the talking)
    brain: str = "hf"  # "hf" (local, free) | "openai" (Ollama / LM Studio / vLLM / any OpenAI-style server) | "claude" | "mock"
    model: str = "Qwen/Qwen3.5-9B"  # Hugging Face id (brain="hf") or server model name (brain="openai")
    quantize: str = "4bit"  # "none" | "8bit" | "4bit"  (brain="hf" only)
    dtype: str = "auto"  # brain="hf": "auto" (bf16 if the GPU has it, else fp16) | "float16" | "bfloat16" | "float32"
    max_new_tokens: int = 4096
    temperature: float = 0.6
    top_p: float = 0.95
    top_k: int = 20
    stream: bool = True  # print tokens live while the model writes
    base_url: str = "http://localhost:11434/v1"  # brain="openai" (Ollama default)
    api_key: str | None = None  # brain="openai"/"claude"; otherwise read from the environment
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "high"  # low | medium | high | xhigh | max

    # ---- memory
    data_dir: str = field(default_factory=default_data_dir)

    # ---- safety
    allow_shell: bool = True
    confirm_dangerous: bool = True  # ask before running risky commands / tools
    sandbox_timeout: int = 60  # seconds per program run

    # ---- behaviour
    max_tool_steps: int = 10  # tool calls per chat turn
    max_fix_attempts: int = 4  # debug loop length when coding
    thinking_depth: int = 1  # 0 quick, 1 normal, 2 deep, 3 deepest
    use_council: bool = True  # let the five critics review code
    council_rounds: int = 2  # how many rounds the critics argue
    emotion_decay: float = 0.85  # how fast feelings fade back to baseline (per step)
    personality: dict = field(default_factory=lambda: {"curiosity": 1, "patience": 1, "empathy": 1})
    verbose: bool = True

    # ---- learning from videos
    whisper_model: str = "openai/whisper-small"  # speech-to-text when a video has no captions
    youtube_cookies: str | None = None  # path to a cookies.txt if YouTube blocks the server
    max_video_frames: int = 8

    # ------------------------------------------------------------------ helpers
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Config":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def replace(self, **changes: Any) -> "Config":
        data = self.to_dict()
        data.update(changes)
        return Config.from_dict(data)

    def path(self, *parts: str) -> str:
        """Absolute path inside ``data_dir`` (the directory is created on demand)."""
        os.makedirs(self.data_dir, exist_ok=True)
        return os.path.join(self.data_dir, *parts)
