"""Spending limits for the paid Claude API.

Every Claude request is checked first and its real usage is added afterwards. Before a request, the
worst it could cost (estimated input + max_tokens of output) is held against the limits, and
max_tokens is lowered so the reply can't pass them. Input is only an estimate before sending, so a
request can overshoot by a little; Anthropic Console limits are the backstop for a hard guarantee.
Windows are UTC days and months. A limit of 0 means no limit.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

# (input, output) in US dollars per million tokens. Unknown models use the most expensive row, so a
# new model can't quietly get past a limit.
PRICES = {
    "claude-fable-5-1": (10, 50), "claude-mythos-5-1": (10, 50), "claude-fable-5": (10, 50),
    "claude-opus-5-5": (4, 20), "claude-opus-5": (5, 25), "claude-opus-4-8": (5, 25),
    "claude-opus-4-7": (5, 25), "claude-opus-4-6": (5, 25),
    "claude-sonnet-5-5": (2, 10), "claude-sonnet-5": (2, 10), "claude-sonnet-4-6": (3, 15),
    "claude-haiku-5-5": (0.1, 0.5), "claude-haiku-4-5": (1, 5),
}
FALLBACK_PRICE = (10, 50)
MIN_REPLY_TOKENS = 256  # below this a reply would be useless, so the request is refused instead
DEFAULT_LIMITS = {"daily_usd": 0, "monthly_usd": 0, "daily_tokens": 0, "monthly_tokens": 0, "max_tokens": 16000}


class BudgetExceeded(Exception):
    pass


def clean_limits(value: dict) -> dict:
    limits = dict(DEFAULT_LIMITS)
    for key in limits:
        if key in value:
            number = float(value[key] or 0)
            if number < 0:
                raise ValueError(f"{key} can't be negative")
            limits[key] = number if key.endswith("usd") else int(number)
    limits["max_tokens"] = max(MIN_REPLY_TOKENS, min(128000, int(limits["max_tokens"] or 16000)))
    return limits


def price_of(model: str) -> tuple[float, float]:
    return PRICES.get(model.lower(), FALLBACK_PRICE)


def estimate_input_tokens(messages: list[dict], tools: list[dict] | None) -> int:
    chars, images = len(json.dumps(tools or [])), 0
    for m in messages:
        chars += len(str(m.get("content") or ""))
        images += len(m.get("images") or [])
    return chars // 3 + images * 1600


class Budget:
    def __init__(self, path: Path, get_limits) -> None:
        self.path = path
        self.get_limits = get_limits
        self._lock = threading.Lock()
        self._held_usd = 0.0
        self._held_tokens = 0
        self.data: dict = {}
        if path.exists():
            try:
                self.data = json.loads(path.read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                pass

    @staticmethod
    def _keys() -> tuple[str, str]:
        now = time.gmtime()
        return time.strftime("%Y-%m-%d", now), time.strftime("%Y-%m", now)

    def _row(self, key: str) -> dict:
        return self.data.setdefault(key, {"input": 0, "output": 0, "usd": 0.0})

    def reserve(self, model: str, input_tokens: int, wanted_output: int) -> tuple[int, tuple[float, int]]:
        """Returns (max_tokens to send, hold). Raises BudgetExceeded when nothing useful fits."""
        limits, (day, month) = self.get_limits(), self._keys()
        in_price, out_price = price_of(model)
        input_usd = input_tokens * in_price / 1e6
        with self._lock:
            allowed = min(int(limits["max_tokens"]), int(wanted_output))
            for label, limit, row in (("today's", limits["daily_usd"], self._row(day)),
                                      ("this month's", limits["monthly_usd"], self._row(month))):
                if limit:
                    room = limit - row["usd"] - self._held_usd - input_usd
                    if room * 1e6 / out_price < MIN_REPLY_TOKENS:
                        raise BudgetExceeded(f"Claude stopped: {label} spending limit of ${limit:g} is used up. "
                                             "Raise it in Settings → Claude spending.")
                    allowed = min(allowed, int(room * 1e6 / out_price))
            for label, limit, row in (("today's", limits["daily_tokens"], self._row(day)),
                                      ("this month's", limits["monthly_tokens"], self._row(month))):
                if limit:
                    room = limit - row["input"] - row["output"] - self._held_tokens - input_tokens
                    if room < MIN_REPLY_TOKENS:
                        raise BudgetExceeded(f"Claude stopped: {label} token limit of {limit:,} is used up. "
                                             "Raise it in Settings → Claude spending.")
                    allowed = min(allowed, room)
            hold = (input_usd + allowed * out_price / 1e6, input_tokens + allowed)
            self._held_usd += hold[0]
            self._held_tokens += hold[1]
        return allowed, hold

    def release(self, hold: tuple[float, int]) -> None:
        with self._lock:
            self._held_usd = max(0.0, self._held_usd - hold[0])
            self._held_tokens = max(0, self._held_tokens - hold[1])

    def record(self, model: str, usage: dict) -> None:
        in_price, out_price = price_of(model)
        tokens_in = int(usage.get("input_tokens") or 0)
        written = int(usage.get("cache_creation_input_tokens") or 0)
        read = int(usage.get("cache_read_input_tokens") or 0)
        tokens_out = int(usage.get("output_tokens") or 0)
        usd = (tokens_in * in_price + written * in_price * 1.25 + read * in_price * 0.1 + tokens_out * out_price) / 1e6
        with self._lock:
            for key in self._keys():
                row = self._row(key)
                row["input"] += tokens_in + written + read
                row["output"] += tokens_out
                row["usd"] = round(row["usd"] + usd, 6)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data), "utf-8")

    def describe(self) -> dict:
        day, month = self._keys()
        with self._lock:
            today, this_month = dict(self._row(day)), dict(self._row(month))
        return {"limits": self.get_limits(), "today": today, "month": this_month}
