"""Text helpers shared by every module: pulling code and JSON out of model output,
separating "thinking" from answers, and trimming long text sensibly.

Language models are messy. These functions are written to be forgiving:
``extract_json`` copes with code fences, trailing commas and Python literals;
``strip_thinking`` copes with a ``<think>`` block that the chat template opened
for the model (so the output only contains the closing tag).
"""
from __future__ import annotations

import ast
import json
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any

_FENCE = re.compile(r"```[ \t]*([A-Za-z0-9_+.#-]*)[^\n]*\n(.*?)(?:```|\Z)", re.S)
_PY_HINTS = re.compile(r"^\s*(def |class |import |from \w+ import|print\(|for |while |if __name__)", re.M)


# --------------------------------------------------------------------------- code
def extract_all_code(text: str, lang: str | None = None) -> list[tuple[str, str]]:
    """Every fenced code block as ``(language, code)``; filtered by ``lang`` if given.

    An unterminated final fence (the model ran out of tokens) still counts.
    """
    blocks = []
    for m in _FENCE.finditer(text or ""):
        block_lang = (m.group(1) or "").lower()
        code = m.group(2).rstrip()
        if lang is None or block_lang == lang.lower() or (lang.lower() == "python" and block_lang in ("py", "python3")):
            blocks.append((block_lang, code))
    return blocks


def extract_code(text: str, lang: str | None = "python") -> str:
    """The most likely code answer in ``text``.

    Order of preference: the largest fenced block in ``lang``; the largest fenced
    block with no language tag; the largest fenced block of any language; the
    raw text if it *looks* like Python code; otherwise ``""``.
    """
    text = text or ""
    for candidates in (
        extract_all_code(text, lang) if lang else [],
        [b for b in extract_all_code(text) if not b[0]],
        extract_all_code(text),
    ):
        if candidates:
            return max(candidates, key=lambda b: len(b[1]))[1].strip("\n")
    if lang in (None, "python") and _PY_HINTS.search(text):
        return text.strip("\n")
    return ""


# --------------------------------------------------------------------------- JSON
def _balanced_spans(text: str, opener: str, closer: str) -> list[str]:
    spans, depth, start, in_str, esc, quote = [], 0, -1, False, False, ""
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                in_str = False
            continue
        if ch in "\"'" and depth > 0:
            in_str, quote = True, ch
        elif ch == opener:
            if depth == 0:
                start = i
            depth += 1
        elif ch == closer and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                spans.append(text[start : i + 1])
    return spans


def _loads_forgiving(s: str) -> Any:
    s = s.strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    fixed = re.sub(r",\s*([}\]])", r"\1", s)  # trailing commas
    try:
        return json.loads(fixed)
    except Exception:
        pass
    try:  # Python literal style: single quotes, True/False/None
        return ast.literal_eval(fixed)
    except Exception:
        pass
    pyish = re.sub(r"\btrue\b", "True", re.sub(r"\bfalse\b", "False", re.sub(r"\bnull\b", "None", fixed)))
    return ast.literal_eval(pyish)


def extract_json(text: str, default: Any = None) -> Any:
    """Parse the JSON value in an LLM reply, or return ``default``.

    Tries, in order: the whole text; fenced ```json blocks; the largest balanced
    ``{...}`` object; the largest balanced ``[...]`` array.
    """
    if text is None:
        return default
    text, _ = strip_thinking(str(text))
    candidates = [text]
    candidates += [code for _, code in extract_all_code(text, "json")]
    candidates += [code for _, code in extract_all_code(text)]
    candidates += sorted(_balanced_spans(text, "{", "}"), key=len, reverse=True)
    candidates += sorted(_balanced_spans(text, "[", "]"), key=len, reverse=True)
    for cand in candidates:
        if not cand or not cand.strip():
            continue
        try:
            value = _loads_forgiving(cand)
        except Exception:
            continue
        if isinstance(value, (dict, list)):
            return value
    return default


# --------------------------------------------------------------------------- thinking
_THINK_BLOCK = re.compile(r"<think(?:ing)?>(.*?)</think(?:ing)?>", re.S | re.I)


def strip_thinking(text: str, assume_open: bool = False) -> tuple[str, str]:
    """Split model output into ``(visible_answer, thinking)``.

    Handles ``<think>...</think>`` blocks anywhere, a lone ``</think>`` (the chat
    template already opened the block in the prompt), and - with
    ``assume_open=True`` - output that never closed its thinking (generation was
    cut off): then everything is thinking and the visible answer is empty.
    """
    if not text:
        return "", ""
    thoughts: list[str] = []

    def grab(m: re.Match) -> str:
        thoughts.append(m.group(1).strip())
        return ""

    visible = _THINK_BLOCK.sub(grab, text)
    close = re.search(r"</think(?:ing)?>", visible, re.I)
    if close:  # opening tag was in the prompt
        thoughts.insert(0, visible[: close.start()].strip())
        visible = visible[close.end() :]
    elif assume_open and not thoughts:
        return "", text.strip()
    opener = re.search(r"<think(?:ing)?>", visible, re.I)
    if opener:  # unterminated block at the end
        thoughts.append(visible[opener.end() :].strip())
        visible = visible[: opener.start()]
    return visible.strip(), "\n\n".join(t for t in thoughts if t)


# --------------------------------------------------------------------------- misc
def truncate(text: str, limit: int = 4000, keep_tail: int = 1000) -> str:
    """Shorten ``text`` to about ``limit`` chars, keeping the start and the last ``keep_tail`` chars."""
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text
    keep_tail = min(keep_tail, limit // 2)
    head = limit - keep_tail
    cut = len(text) - head - keep_tail
    return f"{text[:head]}\n...[{cut} characters cut]...\n{text[-keep_tail:] if keep_tail else ''}"


def clip_lines(text: str, max_lines: int = 60) -> str:
    lines = (text or "").splitlines()
    if len(lines) <= max_lines:
        return text or ""
    half = max_lines // 2
    return "\n".join(lines[:half] + [f"... [{len(lines) - max_lines} lines cut] ..."] + lines[-half:])


def first_sentence(text: str, maxlen: int = 200) -> str:
    text = " ".join((text or "").split())
    m = re.search(r"(.+?[.!?])(\s|$)", text)
    out = m.group(1) if m else text
    return out if len(out) <= maxlen else out[: maxlen - 3].rstrip() + "..."


def slugify(text: str, maxlen: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:maxlen].strip("-") or "item"


_WORD = re.compile(r"[A-Za-z0-9_]+")


def word_set(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text or "")}


def similarity(a: str, b: str) -> float:
    """Jaccard overlap of the word sets of ``a`` and ``b`` (0..1)."""
    sa, sb = word_set(a), word_set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def short_id(prefix: str = "") -> str:
    """Sortable, unique-enough id: base-36 milliseconds + 6 random hex chars."""
    ms = int(time.time() * 1000)
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    b36 = ""
    while ms:
        ms, r = divmod(ms, 36)
        b36 = digits[r] + b36
    return f"{prefix}{b36}{secrets.token_hex(3)}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def indent(text: str, prefix: str = "    ") -> str:
    return "\n".join(prefix + line if line.strip() else line for line in (text or "").splitlines())


def numbered(items: list[str], start: int = 1) -> str:
    return "\n".join(f"{i}. {item}" for i, item in enumerate(items, start))
