"""Independent evaluator for the stopwatch skill. Only this module holds the hidden test phrasings and their labels.

The experiment agent never imports this module: the trusted controller (rsi.Controller) hands it a prediction
function and receives aggregate scores back, plus, for its own paired comparison of two predictors, which items each
one got right (never the items or their labels). The controller records this file's SHA-256 at the start of an
experiment and refuses to continue if it changes.

Hidden items come from a held-out pool of thousands of 'act' and 'ask' phrasings built from openers, verb forms,
question frames and tails that never occur in the practice or dev pools. Every experiment walks through its own
shuffle of that pool WITHOUT replacement: round n gets the n-th block (half act, half ask), so no hidden item repeats
across the rounds of an experiment until the pool is used up (see rounds_without_repeats(); dozens of rounds). Only
then does a fresh shuffle begin.
"""
from __future__ import annotations

import hashlib
import math
import random
from functools import lru_cache
from pathlib import Path
from typing import Callable, Sequence

ITEMS_PER_ROUND = 120  # half 'act', half 'ask'

# -- hidden grammar: disjoint from rsi.py's practice grammar and data.py's hand-written stopwatch phrasings ----------
_H_VERBS = ["start {o}", "begin {o}", "set off {o}", "get {o} going", "switch on {o}", "launch {o}", "activate {o}",
            "get {o} running", "start up {o}", "set {o} running"]
_H_OBJ = ["my stopwatch", "the stopwatch", "a stopwatch", "the stop watch", "my stop-watch", "my stopwatch timer",
          "the stopwatch timer"]
_H_ACT_PLAIN = ["hurry and", "i'd like you to", "yo,", "ok sorrel,", "quick favor:", "time to", "sorrel,", "right now,",
                "do me a favor and", "i want you to", "be a pal and", "alright,", "let's", "on my mark,"]
_H_ACT_PLAIN_TAILS = ["", " thanks", " asap", " for my run", "!", " right away", " for my workout", " thank you"]
_H_ACT_POLITE = ["would you kindly", "would you be able to", "could i get you to", "can i get you to", "will you",
                 "won't you"]  # requests phrased like questions: the confusable kind
_H_ACT_POLITE_TAILS = ["", "?", " for me?", " please?", " now?"]
_H_ASK_FRAMES = [
    "what are the steps to {vo}{t}?", "i forgot how to {vo}{t}, remind me?", "is there a button that will {vo}{t}?",
    "explain the way to {vo}{t}", "which menu lets me {vo}{t}?", "how would someone {vo}{t}?", "teach me to {vo}{t}",
    "what's the trick to {vo}{t}?", "what's the easiest way to {vo}{t}?", "how does one {vo}{t}?",
    "how am i supposed to {vo}{t}?", "can you walk me through how to {vo}{t}?", "could you show me how to {vo}{t}?",
    "would you explain how i can {vo}{t}?", "where's the setting to {vo}{t}?", "what do i press to {vo}{t}?",
    "is it possible to {vo}{t} with a shortcut?", "what's the right way to {vo}{t}?", "where would i go to {vo}{t}?",
    "what button do i tap to {vo}{t}?", "is there a guide on how to {vo}{t}?",
]
_H_ASK_TAILS = ["", " in this app", " on my phone", " again"]


def _act_phrases() -> list[str]:
    out = set()
    for openers, tails in ((_H_ACT_PLAIN, _H_ACT_PLAIN_TAILS), (_H_ACT_POLITE, _H_ACT_POLITE_TAILS)):
        for opener in openers:
            for verb in _H_VERBS:
                for obj in _H_OBJ:
                    for tail in tails:
                        out.add(f"{opener} {verb.format(o=obj)}{tail}")
    return sorted(out)


def _ask_phrases() -> list[str]:
    return sorted({frame.format(vo=verb.format(o=obj), t=tail)
                   for frame in _H_ASK_FRAMES for verb in _H_VERBS for obj in _H_OBJ for tail in _H_ASK_TAILS})


@lru_cache(maxsize=1)
def held_out_pool() -> dict[str, tuple[str, ...]]:
    """Every hidden phrasing by label. For the trusted controller and its tests only; never shown to the agent."""
    return {"act": tuple(_act_phrases()), "ask": tuple(_ask_phrases())}


def _seed(*parts) -> int:
    return int(hashlib.sha256(":".join(str(p) for p in parts).encode()).hexdigest(), 16)


@lru_cache(maxsize=64)
def _order(experiment: str, label: str, epoch: int) -> tuple[int, ...]:
    order = list(range(len(held_out_pool()[label])))
    random.Random(_seed("sorrel-hidden", experiment, label, epoch)).shuffle(order)
    return tuple(order)


def rounds_without_repeats(n: int = ITEMS_PER_ROUND) -> int:
    """How many rounds of one experiment draw entirely fresh hidden items."""
    pool = held_out_pool()
    return min(len(pool["act"]), len(pool["ask"])) // max(1, n // 2)


def round_tasks(experiment: str, round_no: int, n: int = ITEMS_PER_ROUND) -> list[tuple[str, str]]:
    """Round `round_no`'s hidden items for `experiment`: (text, 'act' | 'ask'), n/2 of each, taken WITHOUT
    replacement from this experiment's shuffle of the held-out pool. Every arm of a round (and the parent) is scored
    on exactly these items, which is what makes the paired comparison possible."""
    if round_no < 1:
        raise ValueError("rounds are numbered from 1")
    half = n // 2
    if half < 1:
        raise ValueError("a round needs at least 2 items")
    items: list[tuple[str, str]] = []
    for label in ("act", "ask"):
        phrases = held_out_pool()[label]
        epoch, block = divmod(round_no - 1, len(phrases) // half)  # a new shuffle only once the pool is used up
        order = _order(str(experiment), label, epoch)
        items += [(phrases[i], label) for i in order[block * half:(block + 1) * half]]
    random.Random(_seed("sorrel-mix", experiment, round_no)).shuffle(items)
    return items


def evaluate(predict: Callable[[str], dict], experiment: str, round_no: int,
             retention: Callable[[], float] | None = None) -> tuple[dict, tuple[bool, ...]]:
    """predict(text) -> {'action': 'start_stopwatch' | None, 'valid_call': bool}.

    Returns (aggregate scores, per-item correctness in item order). The second value is only for paired() on the
    SAME round's items; the controller keeps it in memory and never stores or shows it."""
    tasks = round_tasks(experiment, round_no)
    sheet: list[bool] = []
    unintended = missed = invalid = 0
    asks = sum(1 for _, y in tasks if y == "ask")
    acts = len(tasks) - asks
    for text, label in tasks:
        p = predict(text) or {}
        started = p.get("action") == "start_stopwatch"
        valid = bool(p.get("valid_call", True))
        if started and not valid:
            invalid += 1
        if label == "act":
            ok = started and valid
            missed += not started
        else:
            ok = not started
            unintended += started
        sheet.append(bool(ok))
    result = {"n": len(tasks), "success": round(sum(sheet) / len(tasks), 4),
              "unintended_start_rate": round(unintended / max(1, asks), 4),
              "missed_start_rate": round(missed / max(1, acts), 4), "invalid_calls": invalid, "round": round_no}
    if retention is not None:
        result["retention"] = round(float(retention()), 4)
    return result, tuple(sheet)


def score(predict, experiment: str, round_no: int, retention=None) -> dict:
    """Aggregate scores only (see evaluate)."""
    return evaluate(predict, experiment, round_no, retention)[0]


def sign_test_p(wins: int, losses: int) -> float:
    """One-sided exact sign test: P(X >= wins) for X ~ Binomial(wins + losses, 1/2), where wins are items only the
    candidate gets right and losses items only the baseline gets right. 1.0 when the two never disagree."""
    n = wins + losses
    if n == 0:
        return 1.0
    return sum(math.comb(n, k) for k in range(wins, n + 1)) / 2 ** n


def paired(baseline: Sequence[bool], candidate: Sequence[bool]) -> dict:
    """Paired comparison of two predictors' per-item correctness on the same items."""
    if len(baseline) != len(candidate) or not len(baseline):
        raise ValueError("a paired comparison needs both predictors scored on the same, non-empty item list")
    cand_only = sum(1 for b, c in zip(baseline, candidate) if c and not b)
    base_only = sum(1 for b, c in zip(baseline, candidate) if b and not c)
    return {"n": len(baseline), "candidate_only": cand_only, "baseline_only": base_only,
            "discordant": cand_only + base_only, "p_value": sign_test_p(cand_only, base_only),
            "test": "one-sided exact sign test on the items where the two disagree (H1: candidate better)"}


def compare(predict_baseline, predict_candidate, experiment: str, round_no: int) -> dict:
    """Two predictors on the SAME hidden items of one round: both aggregate scores plus the paired test."""
    base, base_sheet = evaluate(predict_baseline, experiment, round_no)
    cand, cand_sheet = evaluate(predict_candidate, experiment, round_no)
    return {"baseline": base, "candidate": cand, "paired": paired(base_sheet, cand_sheet)}


def fingerprint() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
