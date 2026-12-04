"""Spoken corrections, cleaned up: "it runs at 15. Oh wait, no, I meant to say 50" types "it runs at 50".

Only clear corrections count: a "wait" or "sorry" on its own is left alone, because people say those for real.
It's plain rules, so it costs nothing and adds no wait.
"""
from __future__ import annotations

import re

_SEP = r"[\s,.!?;:\-–—]*"
_OPEN = r"(?:(?:oh|uh|um|wait|no|nope|sorry|hold on)" + _SEP + r")*"
# What makes it a correction rather than ordinary words.
# Clear on their own...
_SURE = r"(?:i\s+meant\s+to\s+say|i\s+meant(?!\s+(?:it|that|what|well|no\s+harm|every))|what\s+i\s+meant\s+(?:was|is)|make\s+that|scratch\s+that|i\s+should\s+have\s+said|let\s+me\s+rephrase)"
# ...and these only after "oh, wait, no, sorry" or "actually": "I mean it" is just words.
_AFTER = r"(?:i\s+meant|i\s+mean)"
_START = r"(?:oh|uh|um|wait|no|nope|sorry|hold on|actually)"
# "...wait, no, actually Mike": "actually" only counts after a "wait", "no" or "sorry", never on its own.
_ACTUALLY = r"(?:(?:oh|uh|um|wait|no|nope|sorry|hold on)" + _SEP + r")+actually"
MARK = re.compile(r"[\s,.!?;:]*\b(?:" + _OPEN + r"(?:actually" + _SEP + r")?" + _SURE + r"|(?:" + _START + _SEP + r")+" + _AFTER + r"|" + _ACTUALLY + r")\b" + _SEP, re.I)
# Taking back what you just said: "...blue, never mind" / "oh wait, don't put that in there". Only after a pause (a comma
# or full stop) or a "wait"/"no", so "I never mind waiting" stays as it is.
_DROP = (r"(?:never\s*mind|forget\s+(?:that|it)|scratch\s+that|delete\s+that|strike\s+that|cancel\s+that|ignore\s+that|"
         r"take\s+that\s+(?:out|back)|remove\s+that|don'?t\s+(?:put|type|write|include|add|use)\s+that(?:\s+(?:in(?:\s+there)?|down|part|bit|one))?)")
SCRATCH = re.compile(r"(?:[,.!?;:]\s*|\s+(?=(?:oh|uh|um|wait|no|nope|sorry|hold on|actually)\b))(?:(?:oh|uh|um|wait|no|nope|sorry|hold on|actually)" + _SEP + r")*" + _DROP + r"\b" + _SEP, re.I)
# "15, no, 50" / "15, sorry, 50" / "15, I mean 50" between numbers is a correction too.
NUM_WORDS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million".split()
NUMBER = r"(?:\d[\d,.]*%?|(?:" + "|".join(NUM_WORDS) + r")(?:[\s-](?:" + "|".join(NUM_WORDS) + r"))*)(?:\s*(?:percent|%))?"
NUM_FIX = re.compile(r"\b(" + NUMBER + r")" + r"[\s,.]+(?:oh[\s,.]+)?(?:no|sorry|wait)(?:[\s,.]+(?:no|sorry|wait|actually))*[\s,.]+(" + NUMBER + r")\b", re.I)
END = re.compile(r"[.!?](?:\s|$)")


def _swap(before: str, fixed: str, scratch: bool) -> str:
    before = before.rstrip(" ,.;:-–—")
    if scratch or not fixed:
        # "Scratch that": the last thing said goes, and what follows replaces it.
        cut = max(before.rfind(". "), before.rfind("! "), before.rfind("? "), before.rfind(", "))
        kept = before[:cut + 1].rstrip(",") if cut >= 0 else ""
        return (kept + " " + fixed).strip()
    if re.match(NUMBER, fixed, re.I) and (found := list(re.finditer(r"\b" + NUMBER + r"\b", before, re.I))):
        last = found[-1]
        number = re.match(NUMBER, fixed, re.I).group(0)
        tail = fixed[len(number):]
        return before[:last.start()] + (fixed if tail.strip() else number + before[last.end():])
    words, said = fixed.split(), before.split()
    if len(words) <= 6 and len(words) < len(said):
        # "Send it to John, sorry, I meant Mike": as many words as the fix has are the mistake.
        overlap = next((i for i in range(len(said) - 1, max(-1, len(said) - 9), -1) if said[i].lower().strip(",.") == words[0].lower().strip(",.")), None)
        start = overlap if overlap is not None and len(words) > 1 else len(said) - len(words)
        return " ".join(said[:start] + words)
    if len(words) > 6:
        # A whole new version of what you were saying: it replaces the last thing said, rather than both being typed.
        return _swap(before, fixed, True)
    return (before + " " + fixed).strip()


def fix(text: str) -> str:
    """Every correction in it, from the first."""
    text = NUM_FIX.sub(lambda m: m.group(2), text or "")
    for _ in range(8):
        found = [m for m in (MARK.search(text), SCRATCH.search(text)) if m and m.start() > 0]
        if not found:
            break
        m = min(found, key=lambda x: x.start())
        rest = text[m.end():]
        stop = END.search(rest)
        fixed, after = (rest[:stop.start()], rest[stop.start():]) if stop else (rest, "")
        scratch = m.re is SCRATCH or "scratch" in m.group(0).lower()
        text = _swap(text[:m.start()], fixed.strip(), scratch) + after
    text = re.sub(r"\s+([,.!?])", r"\1", text).strip()
    return re.sub(r"^[,.;:\s]+", "", text)
