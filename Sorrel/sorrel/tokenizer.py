"""Byte-level BPE tokenizer trained on the training split, plus Sorrel's chat template.

Uses Hugging Face `tokenizers` (preinstalled on Colab) for speed; the vocabulary is learned only from text passed to
`train_tokenizer`, which the notebooks call with the training split alone.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

SPECIALS = ["<|pad|>", "<|bos|>", "<|eos|>", "<|system|>", "<|user|>", "<|assistant|>",
            "<|tool_call|>", "<|tool_result|>", "<|end|>"]
ROLE_TOKEN = {"system": "<|system|>", "user": "<|user|>", "assistant": "<|assistant|>", "tool": "<|tool_result|>"}

CHAT_TEMPLATE = {
    "format": "sorrel-chat-v1",
    "turn": "{role_token}{content}<|end|>",
    "roles": ROLE_TOKEN,
    "tool_call": "<|assistant|><|tool_call|>{json}<|end|>",
    "generation_prompt": "<|assistant|>",
    "begin": "<|bos|>",
    "stop": ["<|end|>", "<|eos|>"],
}


def content_text(content) -> str:
    """A message's content as plain text: None -> '', a list of OpenAI-style parts -> their text parts joined with
    newlines (images and other parts are skipped), a dict (e.g. a tool result object) -> its JSON."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict) and isinstance(p.get("text"), str):
                parts.append(p["text"])
        return "\n".join(parts)
    if isinstance(content, dict):
        return json.dumps(content, sort_keys=True)
    return str(content)


def normalize_tool_call(call) -> dict | None:
    """{'name': str, 'arguments': dict} from Sorrel's own form or OpenAI's
    {'type': 'function', 'function': {'name': ..., 'arguments': '<JSON string>'}}. None when the call still has no
    name or its arguments are not a JSON object."""
    if not isinstance(call, dict):
        return None
    fn = call["function"] if isinstance(call.get("function"), dict) else call
    name = fn.get("name")
    args = fn.get("arguments")
    if args is None or (isinstance(args, str) and not args.strip()):
        args = {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return None
    if not isinstance(name, str) or not name.strip() or not isinstance(args, dict):
        return None
    return {"name": name.strip(), "arguments": args}


def train_tokenizer(texts: Iterable[str], vocab_size: int, out_path: str | Path | None = None):
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers

    tok = Tokenizer(models.BPE(unk_token=None, byte_fallback=False))
    tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tok.decoder = decoders.ByteLevel()
    trainer = trainers.BpeTrainer(vocab_size=vocab_size, special_tokens=SPECIALS, min_frequency=2,
                                  initial_alphabet=pre_tokenizers.ByteLevel.alphabet(), show_progress=False)
    tok.train_from_iterator(texts, trainer=trainer)
    if out_path:
        tok.save(str(out_path))
    return SorrelTokenizer(tok)


class SorrelTokenizer:
    def __init__(self, tok) -> None:
        self.tok = tok
        # Text never becomes a control token: '<|end|>' or '<|assistant|>' typed by a user (or returned by a tool) is
        # encoded as ordinary characters. Control tokens enter a sequence only by id, through sp(). (The flag is not
        # stored in tokenizer.json, so it is set here on every load.)
        self.tok.encode_special_tokens = True
        self.special = {s: tok.token_to_id(s) for s in SPECIALS}
        missing = [s for s, i in self.special.items() if i is None]
        if missing:
            raise ValueError(f"tokenizer is missing special tokens: {missing}")

    @classmethod
    def load(cls, path: str | Path) -> "SorrelTokenizer":
        from tokenizers import Tokenizer
        return cls(Tokenizer.from_file(str(path)))

    def save(self, path: str | Path) -> None:
        self.tok.save(str(path))

    @property
    def vocab_size(self) -> int:
        return self.tok.get_vocab_size()

    def encode(self, text: str) -> list[int]:
        return self.tok.encode(text, add_special_tokens=False).ids

    def decode(self, ids: list[int]) -> str:
        return self.tok.decode([i for i in ids if i not in self.special.values()], skip_special_tokens=False)

    def sp(self, name: str) -> int:
        return self.special[name]

    @property
    def stop_ids(self) -> list[int]:
        return [self.special["<|end|>"], self.special["<|eos|>"]]

    def encode_chat(self, messages: list[dict], add_generation_prompt: bool = False) -> tuple[list[int], list[int]]:
        """Returns (ids, loss_mask). Only assistant turns (and their closing <|end|>) are trained on.

        Accepts Sorrel's message form and OpenAI's: tool calls may be {'type': 'function', 'function': {...}} with
        JSON-string arguments, and content may be None or a list of parts (see content_text). A tool call without a
        name is dropped; an assistant turn whose calls are all unusable is encoded as its text instead."""
        ids, mask = [self.sp("<|bos|>")], [0]

        def add(tokens: list[int], learn: bool) -> None:
            ids.extend(tokens)
            mask.extend([1 if learn else 0] * len(tokens))

        for m in messages:
            role = m["role"]
            if role == "assistant" and m.get("tool_calls"):
                calls = [c for c in (normalize_tool_call(c) for c in m["tool_calls"]) if c]
                for call in calls:
                    add([self.sp("<|assistant|>")], False)
                    body = json.dumps({"name": call["name"], "arguments": call["arguments"]}, sort_keys=True)
                    add([self.sp("<|tool_call|>")] + self.encode(body) + [self.sp("<|end|>")], True)
                if calls:
                    continue
            token = ROLE_TOKEN.get(role)
            if token is None:
                raise ValueError(f"unknown role {role!r}")
            learn = role == "assistant"
            add([self.sp(token)], False)
            add(self.encode(content_text(m.get("content"))) + [self.sp("<|end|>")], learn)
        if add_generation_prompt:
            add([self.sp("<|assistant|>")], False)
        return ids, mask

    def parse_reply(self, ids: list[int]) -> dict:
        """A generated assistant turn: either text or one tool call."""
        if ids and ids[0] == self.sp("<|tool_call|>"):
            raw = self.decode(ids[1:]).strip()
            try:
                call = json.loads(raw)
                if isinstance(call, dict) and isinstance(call.get("name"), str):
                    return {"content": "", "tool_calls": [{"name": call["name"], "arguments": call.get("arguments") or {}}]}
            except json.JSONDecodeError:
                pass
            return {"content": raw, "tool_calls": [], "malformed_tool_call": True}
        return {"content": self.decode(ids).strip(), "tool_calls": []}
