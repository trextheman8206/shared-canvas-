"""The built-in model: llama.cpp started by this app, so LM Studio and Ollama aren't needed."""
from __future__ import annotations

import asyncio

from ..localai import sampling_for
from .base import Completion, ProviderError
from .openai_compat import OpenAICompatProvider


class LocalProvider(OpenAICompatProvider):
    runner = None  # localai.Runner, set when the app starts
    can_stop_thinking = True

    def available(self) -> tuple[bool, str]:
        if not self.runner:
            return False, "not set up"
        if self.model or self.runner.model or self.runner.default_model():
            return True, ""
        return False, "no model downloaded yet"

    async def chat_completion(self, messages, tools=None, on_progress=None) -> Completion:
        async with self.runner.inference():
            try:
                model = await self.runner.ensure(self.model or None, any(m.get("images") for m in messages))
            except RuntimeError as e:
                raise ProviderError(str(e)) from e
            self.base_url, self.vision = self.runner.base_url, bool(model.get("vision_file"))
            self.context_model = model["name"]
            self.sampling = await asyncio.to_thread(sampling_for, model["path"]) if model.get("path") else {}
            self.context_limit = self.runner.context_limit
            result = await super().chat_completion(messages, tools, on_progress)
            if self.timings:
                self.runner.note_timings(self.timings)
            return result
