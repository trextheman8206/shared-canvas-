"""Balanced ternary, written from scratch: the number system TritMind feels in.

A *trit* is a ternary digit. TritMind uses **balanced** ternary, where a trit is
one of three values:

    -1  (negative pole)     0  (neutral)     +1  (positive pole)

That is exactly the "negative one, zero, plus one" scale the emotions use: for
the joy axis -1 is *sad*, 0 is *neutral* and +1 is *happy*.

This module has no dependencies. It provides:

* quantizing real numbers to trits (with optional hysteresis so moods don't flicker)
* Kleene three-valued logic (+1 = true, 0 = unknown, -1 = false)
* balanced-ternary integers, half/full adders and a ripple-carry adder
* ``TritVector`` - an immutable, optionally named vector of trits
* packing 5 trits into one byte (3**5 = 243 <= 256) for compact storage
"""
from __future__ import annotations

import math
from typing import Iterable, Iterator, Sequence

NEG, ZERO, POS = -1, 0, 1
TRITS = (NEG, ZERO, POS)
SYMBOL = {NEG: "-", ZERO: "0", POS: "+"}
FROM_SYMBOL = {"-": NEG, "0": ZERO, "+": POS, "T": NEG, "1": POS}


# --------------------------------------------------------------------------- basics
def is_trit(x: object) -> bool:
    """True if ``x`` is one of -1, 0, +1 (ints only; bools are rejected)."""
    return isinstance(x, int) and not isinstance(x, bool) and x in TRITS


def check_trit(x: object) -> int:
    """Return ``x`` as an int trit or raise ``ValueError``."""
    if isinstance(x, bool) or not isinstance(x, (int, float)) or x not in TRITS:
        raise ValueError(f"not a trit: {x!r} (expected -1, 0 or +1)")
    return int(x)


def quantize(x: float, threshold: float = 1 / 3) -> int:
    """Map a real number to a trit: above +threshold -> +1, below -threshold -> -1, else 0."""
    if x > threshold:
        return POS
    if x < -threshold:
        return NEG
    return ZERO


def quantize_hysteresis(x: float, previous: int, enter: float = 0.35, exit: float = 0.2) -> int:
    """Sticky quantization (a Schmitt trigger).

    Entering a +/-1 state needs ``|x| > enter``; once there, the state is kept until
    ``|x|`` falls below ``exit``. This stops an emotion flickering on and off when its
    hidden charge hovers around the threshold.
    """
    if exit > enter:
        raise ValueError("exit threshold must be <= enter threshold")
    if previous == POS and x > exit:
        return POS
    if previous == NEG and x < -exit:
        return NEG
    return quantize(x, enter)


def clamp(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


# --------------------------------------------------------------------------- Kleene logic
def t_not(a: int) -> int:
    """Ternary NOT (negation): flips the poles, keeps 0."""
    return -a


def t_and(a: int, b: int) -> int:
    """Kleene AND = min."""
    return min(a, b)


def t_or(a: int, b: int) -> int:
    """Kleene OR = max."""
    return max(a, b)


def t_xor(a: int, b: int) -> int:
    """Ternary XOR: -(a*b). True when exactly one side is true; unknown if either is unknown."""
    return -(a * b)


def t_implies(a: int, b: int) -> int:
    """Kleene implication: (NOT a) OR b."""
    return max(-a, b)


def t_consensus(a: int, b: int) -> int:
    """Agreement: the shared value if both agree, otherwise 0 (unknown)."""
    return a if a == b else ZERO


def t_accept_any(a: int, b: int) -> int:
    """'Gullible' merge: an unknown side defers to the other; a conflict becomes 0."""
    if a == ZERO:
        return b
    if b == ZERO:
        return a
    return a if a == b else ZERO


def t_mul(a: int, b: int) -> int:
    return a * b


# --------------------------------------------------------------------------- arithmetic
def half_add(a: int, b: int) -> tuple[int, int]:
    """Balanced-ternary half adder. Returns ``(sum_trit, carry_trit)``."""
    s = a + b
    if s > 1:
        return s - 3, POS
    if s < -1:
        return s + 3, NEG
    return s, ZERO


def full_add(a: int, b: int, carry_in: int = 0) -> tuple[int, int]:
    """Balanced-ternary full adder. Returns ``(sum_trit, carry_trit)``."""
    s = a + b + carry_in
    if s > 1:
        return s - 3, POS
    if s < -1:
        return s + 3, NEG
    return s, ZERO


def int_to_trits(n: int, width: int | None = None) -> list[int]:
    """Encode an integer in balanced ternary, **least significant trit first**.

    >>> int_to_trits(5)      # 5 = -1 + -1*3 + 1*9
    [-1, -1, 1]
    """
    n = int(n)
    out: list[int] = []
    while n != 0:
        r = n % 3  # Python's % is always 0, 1 or 2
        if r == 0:
            out.append(ZERO)
            n //= 3
        elif r == 1:
            out.append(POS)
            n = (n - 1) // 3
        else:
            out.append(NEG)
            n = (n + 1) // 3
    if width is not None:
        if len(out) > width:
            raise OverflowError(f"{len(out)} trits needed but width is {width}")
        out.extend([ZERO] * (width - len(out)))
    return out


def trits_to_int(trits: Iterable[int]) -> int:
    """Decode balanced ternary (least significant trit first) back to an int."""
    total, power = 0, 1
    for t in trits:
        total += check_trit(t) * power
        power *= 3
    return total


def add_trits(a: Sequence[int], b: Sequence[int]) -> list[int]:
    """Ripple-carry addition of two LSB-first trit lists, built from ``full_add``."""
    out: list[int] = []
    carry = ZERO
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else ZERO
        y = b[i] if i < len(b) else ZERO
        s, carry = full_add(x, y, carry)
        out.append(s)
    if carry != ZERO:
        out.append(carry)
    while len(out) > 1 and out[-1] == ZERO:  # drop leading zeros (but keep [0])
        out.pop()
    return out


def int_to_bt_str(n: int) -> str:
    """Balanced-ternary string, most significant trit first: 5 -> '+--'."""
    trits = int_to_trits(n)
    return "".join(SYMBOL[t] for t in reversed(trits)) or "0"


def bt_str_to_int(s: str) -> int:
    """Inverse of :func:`int_to_bt_str` ('+--' -> 5)."""
    return trits_to_int(from_symbols(s)[::-1])


def to_symbols(trits: Iterable[int]) -> str:
    """Trits to a symbol string in the given order: [1, 0, -1] -> '+0-'."""
    return "".join(SYMBOL[check_trit(t)] for t in trits)


def from_symbols(s: str) -> list[int]:
    """Symbol string to trits: '+0-' -> [1, 0, -1]. Accepts '+', '0', '-', 'T' (=-1), '1' (=+1)."""
    try:
        return [FROM_SYMBOL[ch] for ch in s.strip()]
    except KeyError as exc:
        raise ValueError(f"bad trit symbol {exc.args[0]!r} in {s!r}") from None


# --------------------------------------------------------------------------- packing
def pack_trits(trits: Sequence[int]) -> bytes:
    """Pack trits 5 per byte (3**5 = 243 values fit in 256). Store the count separately."""
    out = bytearray()
    for i in range(0, len(trits), 5):
        value, power = 0, 1
        for t in trits[i : i + 5]:
            value += (check_trit(t) + 1) * power
            power *= 3
        out.append(value)
    return bytes(out)


def unpack_trits(data: bytes, count: int) -> list[int]:
    """Inverse of :func:`pack_trits`; ``count`` is the number of trits originally packed."""
    out: list[int] = []
    for byte in data:
        if byte > 242:
            raise ValueError(f"byte {byte} is not a valid packed-trit value")
        for _ in range(5):
            out.append(byte % 3 - 1)
            byte //= 3
    if count > len(out):
        raise ValueError(f"asked for {count} trits but data holds at most {len(out)}")
    return out[:count]


# --------------------------------------------------------------------------- TritVector
class TritVector:
    """An immutable vector of trits, optionally with a name per position.

    >>> v = TritVector([1, 0, -1], names=["joy", "calm", "trust"])
    >>> v["joy"], str(v), -v
    (1, '+0-', TritVector('-0+', names=['joy', 'calm', 'trust']))
    """

    __slots__ = ("_values", "_names", "_index")

    def __init__(self, values: Iterable[int], names: Sequence[str] | None = None):
        vals = tuple(check_trit(v) for v in values)
        if names is not None:
            names = tuple(names)
            if len(names) != len(vals):
                raise ValueError(f"{len(names)} names for {len(vals)} trits")
            if len(set(names)) != len(names):
                raise ValueError("names must be unique")
        self._values = vals
        self._names = names
        self._index = {n: i for i, n in enumerate(names)} if names else {}

    # -- container protocol
    @property
    def values(self) -> tuple[int, ...]:
        return self._values

    @property
    def names(self) -> tuple[str, ...] | None:
        return self._names

    def __len__(self) -> int:
        return len(self._values)

    def __iter__(self) -> Iterator[int]:
        return iter(self._values)

    def __getitem__(self, key: int | str) -> int:
        if isinstance(key, str):
            if key not in self._index:
                raise KeyError(key)
            return self._values[self._index[key]]
        return self._values[key]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, TritVector):
            return self._values == other._values and self._names == other._names
        if isinstance(other, (list, tuple)):
            return list(self._values) == list(other)
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self._values, self._names))

    def __repr__(self) -> str:
        if self._names:
            return f"TritVector({self.to_str()!r}, names={list(self._names)!r})"
        return f"TritVector({self.to_str()!r})"

    def __str__(self) -> str:
        return self.to_str()

    # -- elementwise ternary logic
    def _zip(self, other: "TritVector | Sequence[int]") -> list[tuple[int, int]]:
        other_vals = other.values if isinstance(other, TritVector) else tuple(other)
        if len(other_vals) != len(self._values):
            raise ValueError("length mismatch")
        return list(zip(self._values, other_vals))

    def _new(self, vals: Iterable[int]) -> "TritVector":
        return TritVector(vals, self._names)

    def __neg__(self) -> "TritVector":
        return self._new(-v for v in self._values)

    def __and__(self, other: "TritVector | Sequence[int]") -> "TritVector":
        return self._new(min(a, b) for a, b in self._zip(other))

    def __or__(self, other: "TritVector | Sequence[int]") -> "TritVector":
        return self._new(max(a, b) for a, b in self._zip(other))

    def __mul__(self, other: "TritVector | Sequence[int]") -> "TritVector":
        return self._new(a * b for a, b in self._zip(other))

    def consensus(self, other: "TritVector | Sequence[int]") -> "TritVector":
        return self._new(a if a == b else 0 for a, b in self._zip(other))

    def accept_any(self, other: "TritVector | Sequence[int]") -> "TritVector":
        return self._new(t_accept_any(a, b) for a, b in self._zip(other))

    # -- measures
    def dot(self, other: "TritVector | Sequence[int]") -> int:
        return sum(a * b for a, b in self._zip(other))

    def hamming(self, other: "TritVector | Sequence[int]") -> int:
        return sum(1 for a, b in self._zip(other) if a != b)

    def nonzero(self) -> int:
        return sum(1 for v in self._values if v)

    def balance(self) -> int:
        """Sum of all trits (positive minus negative)."""
        return sum(self._values)

    def similarity(self, other: "TritVector | Sequence[int]") -> float:
        """Cosine similarity in [-1, 1]; 0.0 if either vector is all zeros."""
        other_vec = other if isinstance(other, TritVector) else TritVector(other)
        na, nb = self.nonzero(), other_vec.nonzero()
        if not na or not nb:
            return 0.0
        return self.dot(other_vec) / math.sqrt(na * nb)

    # -- conversions
    def to_str(self) -> str:
        return to_symbols(self._values)

    @classmethod
    def from_str(cls, s: str, names: Sequence[str] | None = None) -> "TritVector":
        return cls(from_symbols(s), names)

    def to_int(self) -> int:
        """Read the vector as a balanced-ternary number (position 0 = least significant)."""
        return trits_to_int(self._values)

    @classmethod
    def from_int(cls, n: int, length: int, names: Sequence[str] | None = None) -> "TritVector":
        return cls(int_to_trits(n, width=length), names)

    def as_dict(self) -> dict[str, int]:
        if not self._names:
            return {str(i): v for i, v in enumerate(self._values)}
        return dict(zip(self._names, self._values))

    def with_value(self, key: int | str, value: int) -> "TritVector":
        idx = self._index[key] if isinstance(key, str) else key
        vals = list(self._values)
        vals[idx] = check_trit(value)
        return self._new(vals)

    @classmethod
    def zeros(cls, length: int, names: Sequence[str] | None = None) -> "TritVector":
        return cls([0] * length, names)
