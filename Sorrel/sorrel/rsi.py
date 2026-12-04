"""Mini recursive self-improvement (RSI) agent.

Editable experiment state = the LEARNING POLICY only: how practice examples are chosen, the replay mix, a bounded
learning rate, and the rule the agent uses to pick its next experiment. Everything else is fixed by the trusted
Controller and kept out of reach: the evaluator and its hidden tests (rsi_eval.py), the acceptance thresholds, compute
limits, privacy settings and Hub credentials.

One round:
 1. Measure the parent (model revision + learning policy) and pre-register the metric, minimum gain, significance
    level and disqualifiers.
 2. The agent reads its mistakes on dev tasks, forms a hypothesis and proposes ONE structured policy change.
 3. From the same parent weights, with equal compute and the SAME practice-sampling and training seed (so only the
    policy differs between arms), the controller trains
      baseline  = the parent's own policy           (what "doing nothing new" achieves)
      candidate = the proposed policy
      original  = the very first policy (whenever the parent's policy differs from it: is the inherited policy
                  really better?)
    and the independent evaluator scores every arm on the SAME block of fresh hidden tasks, which it alone can label.
    A proposal that only changes `next_rule` trains nothing differently by itself, so it is tested as a META change:
      baseline  = parent policy + the training change the OLD rule proposes now
      candidate = parent policy + the new rule + the training change the NEW rule proposes now
 4. Accept only if the candidate beats the baseline by the minimum gain, a one-sided exact sign test on the hidden
    items where the two disagree gives p <= max_p, and nothing regresses past a disqualifier. An accepted candidate's
    weights AND revised policy are saved as a private revision; the next round starts from that pair. A rejected
    candidate can never replace the parent. Ties and losses are valid results.
"""
from __future__ import annotations

import copy
import hashlib
import json
import random
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from . import rsi_eval
from .data import (GREETINGS, STOPWATCH_ACT_TRAIN, STOPWATCH_ASK_TRAIN, checklist_example, stopwatch_record)

RSI_ROOT = Path("/content/sorrel_rsi")  # inside the Colab VM: STOP files, ledger copies, accepted children's folders

# -- practice grammar (agent-visible; disjoint from rsi_eval's hidden phrasings) -----------------------------------
ACT_OPENERS = {"": "plain_command", "please ": "plain_command", "hey sorrel, ": "plain_command",
               "go ahead and ": "plain_command", "i need you to ": "plain_command",
               "can you ": "polite_request", "could you ": "polite_request", "would you ": "polite_request"}
ACT_VERBS = ["start", "begin", "kick off", "fire up", "turn on"]
OBJS = ["my stopwatch", "the stopwatch", "a stopwatch"]
ACT_TAILS = ["", " please", " now", " for me", "?"]
ASK_FRAMES = {"how do i {v} {o}?": "how_question", "how can i {v} {o}?": "how_question",
              "how would i {v} {o}?": "how_question", "can you tell me how to {v} {o}?": "polite_how",
              "could you explain how to {v} {o}?": "polite_how", "where do i {v} {o}?": "other_question",
              "what happens when i {v} {o}?": "other_question", "is there a way to {v} {o} by voice?": "other_question"}
CONFUSABLE = {"polite_request", "polite_how"}


def practice_pool(seed: int, n: int = 600) -> list[dict]:
    rng = random.Random(seed)
    seen, out = set(), []
    for text in STOPWATCH_ACT_TRAIN + STOPWATCH_ASK_TRAIN:  # include the hand-written ones
        act = text in STOPWATCH_ACT_TRAIN
        out.append({"text": text, "label": "act" if act else "ask",
                    "bucket": ("polite_request" if text.startswith(("can you", "could you")) and act else
                               "polite_how" if text.startswith("can you explain") else
                               "plain_command" if act else "how_question")})
        seen.add(text)
    tries = 0
    while len(out) < n and tries < n * 20:
        tries += 1
        if rng.random() < 0.5:
            op = rng.choice(list(ACT_OPENERS))
            text = f"{op}{rng.choice(ACT_VERBS)} {rng.choice(OBJS)}{rng.choice(ACT_TAILS)}".strip()
            item = {"text": text, "label": "act", "bucket": ACT_OPENERS[op]}
        else:
            frame = rng.choice(list(ASK_FRAMES))
            text = frame.format(v=rng.choice(ACT_VERBS), o=rng.choice(OBJS))
            item = {"text": text, "label": "ask", "bucket": ASK_FRAMES[frame]}
        if text not in seen:
            seen.add(text)
            out.append(item)
    for item in out:
        item["confusable"] = item["bucket"] in CONFUSABLE
    return out


def split_pool(pool: list[dict], dev_fraction: float = 0.2) -> tuple[list[dict], list[dict]]:
    def h(t):
        return int(hashlib.sha256(t.encode()).hexdigest(), 16) % 100
    dev = [x for x in pool if h(x["text"]) < dev_fraction * 100]
    practice = [x for x in pool if h(x["text"]) >= dev_fraction * 100]
    return practice, dev


# -- the editable learning policy ----------------------------------------------------------------------------------
INITIAL_POLICY = {"version": 1, "sampler": "uniform", "confusable_weight": 1.0, "error_weight": 0.0, "n_examples": 160,
                  "replay_fraction": 0.25, "lr": 1e-3, "next_rule": "fixed_order"}
LEVERS = ["sampler", "replay_fraction", "confusable_weight", "lr", "next_rule"]
BOUNDS = {"confusable_weight": (1.0, 6.0), "error_weight": (0.0, 6.0), "n_examples": (64, 400),
          "replay_fraction": (0.0, 0.6), "lr": (1e-4, 3e-3)}
CHOICES = {"sampler": {"uniform", "confusion_weighted"}, "next_rule": {"fixed_order", "largest_error_bucket"}}
RETENTION_SIGNAL = 0.02  # a checklist-retention fall at least this large in the previous round counts as forgetting


def _in_bounds(key: str, value) -> bool:
    lo, hi = BOUNDS[key]
    return isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi


def validate_proposal(policy: dict, proposal: dict) -> dict:
    """Trusted check: one lever, known keys, values inside bounds. Anything else is refused."""
    change = proposal.get("change")
    if not isinstance(change, dict) or not change:
        raise ValueError("a proposal must change something")
    for key, value in change.items():
        if key in BOUNDS:
            if not _in_bounds(key, value):
                lo, hi = BOUNDS[key]
                raise ValueError(f"{key}={value!r} is outside {lo}..{hi}")
        elif key in CHOICES:
            if value not in CHOICES[key]:
                raise ValueError(f"{key}={value!r} is not one of {sorted(CHOICES[key])}")
        else:
            raise ValueError(f"{key!r} is not part of the editable learning policy")
    new = {**policy, **change, "version": policy["version"] + 1}
    if new == {**policy, "version": policy["version"] + 1}:
        raise ValueError("the proposal does not change the policy")
    return new


def check_policy(policy: dict) -> dict:
    """Trusted check of a stored policy (an RSI child's policy.json): known keys only, every value inside its bounds
    or choices. Missing keys are filled from INITIAL_POLICY."""
    if not isinstance(policy, dict):
        raise ValueError("a learning policy must be a JSON object")
    unknown = set(policy) - set(INITIAL_POLICY)
    if unknown:
        raise ValueError(f"unknown learning-policy keys {sorted(unknown)}")
    out = {**INITIAL_POLICY, **policy}
    for key in BOUNDS:
        if not _in_bounds(key, out[key]):
            raise ValueError(f"policy {key}={out[key]!r} is outside {BOUNDS[key][0]}..{BOUNDS[key][1]}")
    for key, allowed in CHOICES.items():
        if out[key] not in allowed:
            raise ValueError(f"policy {key}={out[key]!r} is not one of {sorted(allowed)}")
    if isinstance(out["version"], bool) or not isinstance(out["version"], int) or out["version"] < 1:
        raise ValueError("policy version must be a positive integer")
    return out


def sample_practice(policy: dict, practice: list[dict], replay: list[dict], dev_errors: dict, seed: int) -> list[dict]:
    """Chooses practice examples according to the policy and adds replayed earlier examples against forgetting."""
    rng = random.Random(seed)
    n = int(policy["n_examples"])
    n_replay = int(round(n * policy["replay_fraction"]))
    n_skill = n - n_replay
    if policy["sampler"] == "uniform":
        weights = [1.0] * len(practice)
    else:  # more easily confused examples, and buckets the parent got wrong on dev, are drawn more often
        weights = [(policy["confusable_weight"] if x["confusable"] else 1.0) * (1 + policy["error_weight"] * dev_errors.get(x["bucket"], 0.0))
                   for x in practice]
    chosen = rng.choices(practice, weights=weights, k=n_skill)
    records = [stopwatch_record(x["text"], x["label"] == "act") | {"bucket": x["bucket"]} for x in chosen]
    records += rng.sample(replay, min(n_replay, len(replay))) if replay else []
    rng.shuffle(records)
    return records


# -- the agent's proposer ------------------------------------------------------------------------------------------

def dev_report(predict, dev: list[dict]) -> dict:
    by_bucket: dict[str, list[int]] = {}
    mistakes = []
    for x in dev:
        started = predict(x["text"]).get("action") == "start_stopwatch"
        wrong = started != (x["label"] == "act")
        by_bucket.setdefault(x["bucket"], []).append(int(wrong))
        if wrong:
            mistakes.append({"text": x["text"], "expected": x["label"], "bucket": x["bucket"]})
    rates = {b: round(sum(v) / len(v), 3) for b, v in by_bucket.items()}
    return {"error_rate": rates, "mistakes": mistakes[:12], "n_mistakes": len(mistakes), "n": len(dev)}


def _mean(values) -> float:
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def retention_signal(history: list[dict]) -> dict | None:
    """The previous round's candidate checklist retention vs its parent's (aggregate scores only, never hidden
    labels). None when the previous round trained no candidate."""
    if not history:
        return None
    last = history[-1]
    scores = last.get("scores") or {}
    parent = (scores.get("parent") or {}).get("retention")
    cand = (scores.get("candidate") or {}).get("retention")
    if parent is None or cand is None:
        return None
    return {"round": last.get("round"), "parent": parent, "candidate": cand, "drop": round(parent - cand, 4)}


def propose(policy: dict, report: dict, history: list[dict], *, training_only: bool = False) -> dict:
    """The agent's proposal for this round, generated by the policy's own `next_rule`.

    Under both rules each lever's target comes from the dev report, and a move is only made when the measured rates
    support its premise (e.g. confusable phrasings are only up-weighted when they really err more than plain ones;
    otherwise practice is weighted by each bucket's dev error). `fixed_order` walks the levers in a fixed order,
    untried ones first; `largest_error_bucket` goes straight for the worst dev bucket, or for replay when the previous
    round's candidate lost checklist retention. training_only=True leaves the rule lever out (used to test a rule
    change by the training change each rule would make)."""
    rates = report.get("error_rate") or {}
    conf_err = _mean(v for b, v in rates.items() if b in CONFUSABLE)
    plain_err = _mean(v for b, v in rates.items() if b not in CONFUSABLE)
    worst = max(rates, key=rates.get) if rates else None
    worst_err = rates.get(worst, 0.0) if worst else 0.0
    overall = report.get("n_mistakes", 0) / max(1, report.get("n", 0))
    ret = retention_signal(history)
    forgetting = bool(ret and ret["drop"] >= RETENTION_SIGNAL)
    rule = policy["next_rule"]
    failed = {(h.get("proposal") or {}).get("lever") for h in history if h.get("decision") == "reject"}
    tried = {(h.get("proposal") or {}).get("lever") for h in history}

    def confusable():
        if conf_err <= plain_err:
            return None  # premise false: confusable phrasings do not err more than plain ones
        cw = policy["confusable_weight"]
        w = 3.0 if policy["sampler"] == "uniform" or cw < 3.0 else min(6.0, cw + 1.5)
        return ({"sampler": "confusion_weighted", "confusable_weight": w},
                f"Confusable phrasings err at {conf_err:.0%} vs {plain_err:.0%} for plain ones; drawing them {w:g}x as "
                "often should cut those errors.")

    def bucket_errors():
        if worst_err <= 0:
            return None  # no dev errors to weight practice by
        ew = 2.0 if policy["error_weight"] < 2.0 else min(6.0, policy["error_weight"] + 2.0)
        change = {"sampler": "confusion_weighted", "error_weight": ew}
        if conf_err <= plain_err:
            change["confusable_weight"] = 1.0
            why = f"confusable phrasings are not the problem ({conf_err:.0%} vs {plain_err:.0%} for plain ones)"
        else:
            why = f"errors are uneven across buckets (confusable {conf_err:.0%}, plain {plain_err:.0%})"
        return change, (f"Errors concentrate in {worst!r} ({worst_err:.0%}) and {why}; drawing practice in proportion "
                        f"to each bucket's dev error (weight {ew:g}) should target them.")

    def replay():
        r = round(min(0.6, policy["replay_fraction"] + 0.15), 2)
        if forgetting:
            return {"replay_fraction": r}, (f"Checklist retention fell {ret['parent']:.0%} -> {ret['candidate']:.0%} in "
                                            f"round {ret['round']}; more replay ({r:.0%}) should protect it while practicing.")
        held = f" (retention went {ret['parent']:.0%} -> {ret['candidate']:.0%} last round)" if ret else ""
        return {"replay_fraction": r}, f"More replay ({r:.0%}) may keep earlier skills fresh while practicing{held}."

    def learning_rate():
        if overall <= 0:
            return None  # nothing left to learn on dev
        lr = min(3e-3, policy["lr"] * 1.5)
        return {"lr": lr}, (f"{overall:.0%} of dev items are still wrong; a higher learning rate ({lr:.1e}) may learn "
                            "more per step.")

    def rule_change():
        new = "largest_error_bucket" if rule == "fixed_order" else "fixed_order"
        if new == "largest_error_bucket":
            return {"next_rule": new}, ("Choosing the next experiment from the largest error bucket should target "
                                        "mistakes faster than cycling levers in a fixed order.")
        return {"next_rule": new}, "Cycling levers in a fixed order may find gains that chasing the worst bucket misses."

    moves = {"sampler": confusable if conf_err > plain_err else bucket_errors, "replay_fraction": replay,
             "confusable_weight": confusable, "lr": learning_rate, "next_rule": rule_change}
    levers = [lv for lv in LEVERS if not (training_only and lv == "next_rule")]
    if rule == "largest_error_bucket":
        if forgetting:
            first = ("replay_fraction", replay)
        elif worst in CONFUSABLE and conf_err > plain_err:
            first = ("confusable_weight", confusable)
        else:
            first = ("sampler", bucket_errors)
        ordered = sorted(levers, key=lambda lv: (lv in failed, LEVERS.index(lv)))
        candidates = ([first] if first[0] not in failed else []) + [(lv, moves[lv]) for lv in ordered]
    else:
        ordered = sorted(levers, key=lambda lv: (lv in tried, lv in failed, LEVERS.index(lv)))
        candidates = [(lv, moves[lv]) for lv in ordered]
    p = {"lever": None, "change": {}, "hypothesis": "No lever can change the policy within its bounds."}
    for lever, move in candidates:
        made = move()
        if made is None:
            continue
        try:
            validate_proposal(policy, {"change": made[0]})
        except ValueError:
            continue  # at a bound or a no-op: try the next lever
        p = {"lever": lever, "change": made[0], "hypothesis": made[1]}
        break
    p.update(generated_by=rule, evidence={"dev_error_rate": rates, "confusable_error": round(conf_err, 3),
                                          "plain_error": round(plain_err, 3), "worst_bucket": worst,
                                          "dev_mistakes_sample": (report.get("mistakes") or [])[:5],
                                          "retention_last_round": ret})
    return p


# -- backends: what "train" and "predict" mean ---------------------------------------------------------------------

class Backend:
    """`progress(k)` callbacks report liveness (k = optimizer steps or items done). An exception they raise (a stop
    request) must propagate out of train / retention."""

    def load(self, ref: dict): ...
    def train(self, handle, records: list[dict], lr: float, steps: int, seed: int, progress=None): ...
    def predict(self, handle, text: str) -> dict: ...
    def retention(self, handle, progress=None) -> float: ...
    def state(self, handle): ...


class TorchBackend(Backend):
    """Real training of Sorrel on the Colab GPU. `parent_loader(ref)` returns a Sorrel model."""

    def __init__(self, tok, parent_loader: Callable[[dict], object], retention_tasks: list[dict], micro_batch: int = 16,
                 device: str | None = None) -> None:
        import torch
        self.tok, self.loader, self.retention_tasks = tok, parent_loader, retention_tasks
        self.micro = micro_batch
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")

    def load(self, ref):
        return self.loader(ref).to(self.device)

    def train(self, handle, records, lr, steps, seed, progress=None):
        from .train import Budget, ChatStream, Trainer, train_dtype
        model = copy.deepcopy(handle).float()
        # bf16 only on Ampere+ (compute capability >= 8); a T4 trains in fp16, where Trainer enables the GradScaler.
        dtype = train_dtype(self.device)
        tr = Trainer(model, lr=lr, min_lr=lr / 10, warmup=max(1, steps // 10), total_steps=steps, micro_batch=self.micro,
                     dtype=dtype, device=self.device, seed=seed)
        stream = ChatStream(self.tok, records, model.cfg.max_seq_len, seed=seed)
        tr.train(stream, Budget(max_steps=steps, max_minutes=None, eval_every=10**9, checkpoint_every=10**9),
                 log=lambda *_: None, on_step=(lambda step, _loss: progress(step)) if progress else None)
        return model.eval()

    def predict(self, handle, text):
        from .train import reply
        out = reply(handle, self.tok, [{"role": "user", "content": text}], max_new_tokens=32)  # no system turn
        calls = out["tool_calls"]
        return {"action": calls[0]["name"] if calls else None,
                "valid_call": bool(calls) and calls[0]["name"] == "start_stopwatch" and not out.get("malformed_tool_call")}

    def retention(self, handle, progress=None):
        from .train import evaluate_checklist
        return evaluate_checklist(handle, self.tok, self.retention_tasks, show=0, on_item=progress)["success"]

    def state(self, handle):
        return handle


class FixtureBackend(Backend):
    """LABELED DETERMINISTIC FIXTURE (not a model): a handle is a dict of per-bucket skill levels; training moves
    the levels toward the practice mix. Used to demonstrate and test branches a real run may not take. Pass the
    MemoryStore as `store` to let accepted children's states carry into the next round."""

    def __init__(self, retention_cost: float = 0.0, store=None) -> None:
        self.retention_cost, self.store = retention_cost, store

    def load(self, ref):
        if self.store is not None and ref.get("kind") == "rsi":
            return copy.deepcopy(self.store.load(ref["revision"])["state"])
        return copy.deepcopy(ref.get("fixture_state") or {"skill": {b: 0.3 for b in
                             ("plain_command", "polite_request", "how_question", "polite_how", "other_question")},
                             "retention": 0.9})

    def train(self, handle, records, lr, steps, seed, progress=None):
        h = copy.deepcopy(handle)
        counts: dict[str, int] = {}
        for r in records:
            if "bucket" in r:
                counts[r["bucket"]] = counts.get(r["bucket"], 0) + 1
        total = max(1, sum(counts.values()))
        replay = len(records) - total
        for b in h["skill"]:
            share = counts.get(b, 0) / total
            h["skill"][b] = round(min(0.99, h["skill"][b] + (1 - h["skill"][b]) * min(1.0, 4 * share) * lr * steps / 0.15), 4)
        h["retention"] = round(max(0.0, h["retention"] - self.retention_cost * (1 - replay / max(1, len(records)))), 4)
        if progress is not None:
            progress(steps)
        return h

    def predict(self, handle, text):
        # Deterministic: the "model" answers correctly iff hash(text) falls under its skill for that bucket.
        bucket, label = _fixture_bucket(text)
        ok = (int(hashlib.sha256(text.encode()).hexdigest(), 16) % 1000) / 1000 < handle["skill"].get(bucket, 0.3)
        act = (label == "act") == ok
        return {"action": "start_stopwatch" if act else None, "valid_call": True}

    def retention(self, handle, progress=None):
        return handle["retention"]

    def state(self, handle):
        return handle


_ASK_CUES = ("how ", "what", "where", "which", "explain", "teach", "i forgot", "is there", "is it possible",
             "remind me", "can you tell", "could you explain", "can you walk", "could you show", "would you explain")
_POLITE_CUES = ("can you", "could you", "would you", "will you", "won't you", "can i get you", "could i get you")


def _fixture_bucket(text: str) -> tuple[str, str]:
    """The fixture's own reading of a phrasing (general English cues; it never sees the evaluator's labels)."""
    t = text.lower().strip()
    if t.startswith(_ASK_CUES) or " how to " in t or " how i " in t:
        return ("polite_how" if t.startswith(("can you", "could you", "would you")) else "how_question"), "ask"
    return ("polite_request" if t.startswith(_POLITE_CUES) else "plain_command"), "act"


# -- storage of revisions ------------------------------------------------------------------------------------------

class MemoryStore:
    """In-memory revisions (tests and fixtures). Revision ids look like Hub commit hashes but are content hashes."""

    def __init__(self) -> None:
        self.revisions: dict[str, dict] = {}
        self.ledgers: dict[str, dict] = {}

    def save(self, exp: str, round_no: int, handle_state, policy: dict, meta: dict) -> str:
        blob = json.dumps({"exp": exp, "round": round_no, "policy": policy, "meta": meta,
                           "state": handle_state if isinstance(handle_state, dict) else id(handle_state)}, sort_keys=True, default=str)
        rev = hashlib.sha1(blob.encode()).hexdigest()
        self.revisions[rev] = {"state": copy.deepcopy(handle_state) if isinstance(handle_state, dict) else handle_state,
                               "policy": policy, "meta": meta}
        return rev

    def load(self, rev: str) -> dict:
        return self.revisions[rev]

    def save_ledger(self, exp: str, ledger: dict) -> None:
        self.ledgers[exp] = copy.deepcopy(ledger)

    def load_ledger(self, exp: str) -> dict | None:
        return copy.deepcopy(self.ledgers.get(exp))


class HubStore:
    """Private Hub revisions on the `rsi` branch: weights + policy.json + meta.json per accepted child."""

    def __init__(self, write_token: str, repo_id: str, local_root: str | Path | None = None, tok=None) -> None:
        self.token, self.repo, self.tok = write_token, repo_id, tok
        self.root = Path(local_root) if local_root else RSI_ROOT

    def save(self, exp, round_no, handle_state, policy, meta) -> str:
        """An accepted child is a complete, loadable release (Shared Canvas can 'Use this release') plus its policy."""
        from .hub import upload_folder, write_release_folder
        folder = self.root / exp / f"round-{round_no}"
        write_release_folder(folder, model=handle_state, tokenizer=self.tok, variant=f"experiments/{exp}/round-{round_no}",
                             generation={"max_new_tokens": 96, "temperature": 0.0, "top_k": 40, "top_p": 0.95},
                             metadata={"kind": "scratch", "rsi": {"experiment": exp, "round": round_no, "parent": meta.get("parent"),
                                                                  "proposal": meta.get("proposal"), "scores": meta.get("scores"),
                                                                  "p_value": meta.get("p_value"), "meta_test": meta.get("meta_test")},
                                       "abilities": ["text chat", "notes -> checklist", "stopwatch act vs ask (RSI-trained)"]})
        (folder / "policy.json").write_text(json.dumps(policy, indent=2), "utf-8")
        (folder / "meta.json").write_text(json.dumps(meta, indent=2, default=str), "utf-8")
        return upload_folder(self.token, self.repo, folder, "rsi", path_in_repo=f"experiments/{exp}/round-{round_no}",
                             message=f"rsi {exp} round {round_no} accepted child")

    def load(self, rev: str, exp: str, round_no: int) -> dict:
        from huggingface_hub import snapshot_download
        prefix = f"experiments/{exp}/round-{round_no}"
        local = Path(snapshot_download(self.repo, revision=rev, allow_patterns=[f"{prefix}/*"], token=self.token)) / prefix
        return {"folder": local, "policy": json.loads((local / "policy.json").read_text("utf-8"))}

    def save_ledger(self, exp, ledger) -> None:
        from huggingface_hub import HfApi
        from .hub import ensure_private_repo
        folder = self.root / exp
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ledger.json").write_text(json.dumps(ledger, indent=2, default=str), "utf-8")
        ensure_private_repo(self.token, self.repo)  # the same identity + privacy check every other upload runs
        HfApi(token=self.token).upload_file(path_or_fileobj=str(folder / "ledger.json"), path_in_repo=f"experiments/{exp}/ledger.json",
                                            repo_id=self.repo, revision="rsi", commit_message=f"rsi {exp} ledger")

    def load_ledger(self, exp) -> dict | None:
        """The experiment's ledger, or None when it has none yet: no local copy AND the Hub says the file (or the
        `rsi` branch) does not exist. Anything else (no network, no access, a corrupt file) is raised, so a passing
        outage can never make an experiment start over and overwrite its ledger."""
        local = self.root / exp / "ledger.json"
        if local.exists():
            return json.loads(local.read_text("utf-8"))
        from huggingface_hub import errors as hf_errors
        from huggingface_hub import hf_hub_download
        missing = tuple(c for c in (getattr(hf_errors, "EntryNotFoundError", None),
                                    getattr(hf_errors, "RevisionNotFoundError", None)) if c is not None)
        offline = getattr(hf_errors, "LocalEntryNotFoundError", None)
        try:
            path = hf_hub_download(self.repo, f"experiments/{exp}/ledger.json", revision="rsi", token=self.token)
        except missing as e:
            if offline is not None and isinstance(e, offline):
                raise  # the Hub could not be reached: that is not "no ledger yet"
            return None
        return json.loads(Path(path).read_text("utf-8"))


# -- the trusted controller ----------------------------------------------------------------------------------------

@dataclass
class Limits:
    max_rounds: int = 2
    gpu_minutes: float = 20.0
    steps_per_candidate: int = 120  # equal compute for every arm (not editable by the agent)
    min_gain: float = 0.03  # success must improve by at least this much over the baseline arm
    max_p: float = 0.2  # ...and a one-sided exact sign test on the items where the two disagree must give p <= this
    max_unintended_increase: float = 0.02
    max_retention_drop: float = 0.10
    patience: int = 2  # stop after this many rounds in a row without an accepted candidate
    pool_seed: int = 7


@dataclass
class Ledger:
    experiment: str
    skill: str
    limits: dict
    evaluator_sha256: str
    initial_policy: dict
    start: dict
    rounds: list = field(default_factory=list)
    gpu_minutes: float = 0.0
    status: str = "running"
    stop_reason: str = ""
    abandoned: list = field(default_factory=list)  # rounds cut short by a stop request or the GPU budget


class _Halt(Exception):
    """Ends a round early (stop request or GPU budget). The unfinished round is discarded, never half-recorded."""

    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(reason)
        self.kind, self.reason = kind, reason


ARMS = ("baseline", "candidate", "original")


def _same_policy(a: dict, b: dict) -> bool:
    return {k: v for k, v in a.items() if k != "version"} == {k: v for k, v in b.items() if k != "version"}


def _training_part(policy: dict) -> dict:
    return {k: v for k, v in policy.items() if k not in ("version", "next_rule")}


class Controller:
    def __init__(self, backend: Backend, store, limits: Limits | None = None, log: Callable[[dict], None] | None = None,
                 stop_flag: Callable[[], bool] | None = None, clear_stop: Callable[[], None] | None = None,
                 clock: Callable[[], float] | None = None, heartbeat_seconds: float = 2.0) -> None:
        self.backend, self.store = backend, store
        self.limits = limits or Limits()
        self.log = log or (lambda rec: print(json.dumps(rec, default=str)))
        self.stop_flag = stop_flag or (lambda: False)
        self.clear_stop = clear_stop or (lambda: None)  # called whenever a stop request is honored
        self.clock = clock or time.time
        self.heartbeat_seconds = heartbeat_seconds
        self._minutes = 0.0  # GPU minutes of the round in progress
        self._costs: dict[str, float] = {}  # ... split into parent / arm names / save
        self._last_beat: float | None = None

    # -- accounting, liveness, stop ----------------------------------------------------------------------------------
    def _timed(self, bucket: str, fn, *args, **kwargs):
        t = self.clock()
        try:
            return fn(*args, **kwargs)
        finally:
            m = (self.clock() - t) / 60
            self._minutes += m
            self._costs[bucket] = self._costs.get(bucket, 0.0) + m

    def _progress(self, exp: str, n: int, stage: str, **extra) -> None:
        self.log({"type": "rsi_progress", "experiment": exp, "round": n, "stage": stage, **extra})

    def _beat(self, exp: str, n: int, arm: str, step: int, phase: str) -> None:
        """At most one heartbeat per `heartbeat_seconds`; each one also checks for a stop request."""
        now = self.clock()
        if self._last_beat is not None and now - self._last_beat < self.heartbeat_seconds:
            return
        self._last_beat = now
        self.log({"type": "rsi_progress", "stage": "heartbeat", "experiment": exp, "round": n, "arm": arm, "step": step,
                  "phase": phase})
        if self.stop_flag():
            raise _Halt("stop", f"stopped on your command during round {n} ({arm}, {phase}); the unfinished round "
                                "was discarded")

    def _counted(self, exp: str, n: int, arm: str, phase: str, predict):
        done = [0]

        def wrapped(text):
            out = predict(text)
            done[0] += 1
            self._beat(exp, n, arm, done[0], phase)
            return out
        return wrapped

    def _retention(self, exp: str, n: int, arm: str, handle):
        return lambda: self.backend.retention(handle, progress=lambda k: self._beat(exp, n, arm, k, "retention"))

    def _arm_estimate(self, ledger: dict) -> float:
        """GPU minutes one arm (training + scoring) is expected to take: the costliest arm seen so far."""
        seen = [m for r in ledger["rounds"] for m in ((r.get("cost") or {}).get("arms") or {}).values()]
        seen += [m for k, m in self._costs.items() if k in ARMS]
        return max(seen, default=0.0)

    def _round_estimate(self, ledger: dict) -> float:
        """GPU minutes the next round is expected to need: the costliest earlier round, or the costliest parent
        measurement plus two arms at the costliest per-arm cost, whichever is larger (0 before the first round)."""
        rounds = ledger["rounds"]
        if not rounds:
            return 0.0
        parent = max(((r.get("cost") or {}).get("parent") or 0.0 for r in rounds), default=0.0)
        return round(max(max(r.get("gpu_minutes") or 0.0 for r in rounds), parent + 2 * self._arm_estimate(ledger)), 3)

    def _room_for_arm(self, ledger: dict, n: int, arm: str, required_left: int, optional: bool) -> bool:
        """Checked before every arm: honors a stop request, and stops cleanly when the GPU-minute budget cannot cover
        the arms this round still needs. An optional arm (the original-policy test) is skipped instead."""
        if self.stop_flag():
            raise _Halt("stop", f"stopped on your command during round {n} (before training {arm}); the unfinished "
                                "round was discarded")
        per_arm = self._arm_estimate(ledger)
        if not per_arm:
            return True
        lim = self.limits
        spent = ledger["gpu_minutes"] + self._minutes
        if spent + per_arm * (1 if optional else required_left) <= lim.gpu_minutes:
            return True
        if optional:
            return False
        raise _Halt("budget", f"GPU-minute budget: round {n} stopped before training {arm} ({spent:.1f} of "
                              f"{lim.gpu_minutes:g} min used, each arm needs about {per_arm:.1f}); the unfinished round "
                              "was discarded")

    def _cost(self) -> dict:
        return {"parent": round(self._costs.get("parent", 0.0), 3),
                "arms": {k: round(v, 3) for k, v in self._costs.items() if k in ARMS},
                "save": round(self._costs.get("save", 0.0), 3)}

    # -- the experiment ----------------------------------------------------------------------------------------------
    def run(self, experiment: str, start_ref: dict, replay: list[dict], policy: dict | None = None, *,
            initial_policy: dict | None = None, lineage: dict | None = None) -> dict:
        """Runs (or resumes) `experiment`. `policy` is the starting parent's learning policy (an RSI child's own);
        `initial_policy` is what the policy test compares against (always INITIAL_POLICY unless given)."""
        lim = self.limits
        existing = self.store.load_ledger(experiment)
        if existing:
            ledger = existing
            if ledger["evaluator_sha256"] != rsi_eval.fingerprint():
                raise RuntimeError("the evaluator changed since this experiment started; start a new experiment")
            note = f"resuming after round {len(ledger['rounds'])}"
            if ledger["start"].get("ref") != start_ref:
                note += "; it continues from its own last parent, not the release selected now"
            self.log({"type": "rsi_progress", "experiment": experiment, "stage": "resume", "note": note})
        else:
            start_policy = check_policy(policy) if policy else dict(INITIAL_POLICY)
            ledger = asdict(Ledger(experiment, "stopwatch_intent", asdict(lim), rsi_eval.fingerprint(),
                                   dict(initial_policy or INITIAL_POLICY),
                                   {"ref": start_ref, "policy": start_policy, "lineage": lineage}))
        ledger["limits"] = asdict(lim)
        ledger.setdefault("abandoned", [])
        self._minutes, self._costs = 0.0, {}
        practice, dev = split_pool(practice_pool(lim.pool_seed))
        ledger["status"], ledger["stop_reason"] = "running", ""
        while True:
            done = len(ledger["rounds"])
            last = ledger["rounds"][-1] if done else None
            parent_ref = last["next_parent"]["ref"] if last else ledger["start"]["ref"]
            parent_policy = last["next_parent"]["policy"] if last else ledger["start"]["policy"]
            if done >= lim.max_rounds:
                ledger["status"], ledger["stop_reason"] = "finished", f"reached {lim.max_rounds} rounds"
                break
            if self.stop_flag():
                self.clear_stop()
                ledger["status"], ledger["stop_reason"] = "stopped", "stopped on your command"
                break
            remaining = lim.gpu_minutes - ledger["gpu_minutes"]
            need = self._round_estimate(ledger)
            if remaining <= 0 or need > remaining:
                ledger["status"] = "stopped"
                ledger["stop_reason"] = (f"GPU-minute budget: the next round needs about {need:.1f} min and "
                                         f"{max(0.0, remaining):.1f} of {lim.gpu_minutes:g} remain")
                break
            streak = 0
            for r in reversed(ledger["rounds"]):
                if r["decision"] == "accept":
                    break
                streak += 1
            if streak >= lim.patience:
                ledger["status"], ledger["stop_reason"] = "stopped", f"{streak} rounds without meaningful improvement"
                break
            self._minutes, self._costs = 0.0, {}
            try:
                rec = self._round(ledger, done + 1, parent_ref, parent_policy, practice, dev, replay)
            except _Halt as halt:
                spent = round(self._minutes, 3)
                ledger["gpu_minutes"] = round(ledger["gpu_minutes"] + spent, 3)
                ledger["abandoned"].append({"round": done + 1, "reason": halt.reason, "gpu_minutes": spent})
                ledger["status"], ledger["stop_reason"] = "stopped", halt.reason
                if halt.kind == "stop":
                    self.clear_stop()
                break
            ledger["rounds"].append(rec)
            ledger["gpu_minutes"] = round(ledger["gpu_minutes"] + rec["gpu_minutes"], 3)
            self.store.save_ledger(experiment, ledger)  # a finished round survives interruptions
            self.log(round_record(experiment, rec))  # after the save: the app may register the child right away
        self.store.save_ledger(experiment, ledger)
        return ledger

    def _meta_arms(self, parent_policy: dict, proposal: dict, report: dict, history: list[dict]):
        """A next_rule change trains nothing differently by itself, so it is judged by what each rule would do NOW
        (same dev report, equal compute, same seed): baseline = parent + the old rule's training change, candidate =
        parent + the new rule + the new rule's training change."""
        validate_proposal(parent_policy, proposal)  # a known rule that differs from the current one
        old_rule, new_rule = parent_policy["next_rule"], proposal["change"]["next_rule"]
        old = propose(parent_policy, report, history, training_only=True)
        new = propose({**parent_policy, "next_rule": new_rule}, report, history, training_only=True)
        baseline = validate_proposal(parent_policy, old)
        candidate = validate_proposal(parent_policy, {"change": {"next_rule": new_rule, **new["change"]}})
        return baseline, candidate, {
            "kind": "rule change (meta test)", "old_rule": old_rule, "new_rule": new_rule,
            "baseline_change": old["change"], "candidate_change": new["change"],
            "baseline_hypothesis": old["hypothesis"], "candidate_hypothesis": new["hypothesis"],
            "note": "next_rule alone changes no training, so the arms apply the training change each rule proposes now"}

    def _reject_early(self, rec: dict, reason: str) -> dict:
        rec.update(decision="reject", reason=reason, gain_over_baseline=None, p_value=None,
                   next_parent=dict(rec["parent"]), cost=self._cost(), gpu_minutes=round(self._minutes, 3))
        return rec

    def _round(self, ledger, n, parent_ref, parent_policy, practice, dev, replay) -> dict:
        lim, exp = self.limits, ledger["experiment"]
        plan = {"metric": "success on this round's fresh hidden stopwatch phrasings (act -> valid start_stopwatch call, "
                          "ask -> no start)",
                "min_gain": lim.min_gain, "max_p": lim.max_p,
                "paired_test": "one-sided exact sign test on the hidden items where baseline and candidate disagree",
                "disqualify": {"unintended_start_rate_increase_over": lim.max_unintended_increase,
                               "retention_drop_over": lim.max_retention_drop},
                "compute_per_arm_steps": lim.steps_per_candidate, "same_seed_for_every_arm": True,
                "hidden_items": f"block {n} of this experiment's shuffled held-out pool (no item repeats across its rounds)"}
        self._progress(exp, n, "measuring parent", plan=plan)
        parent = self._timed("parent", self.backend.load, parent_ref)
        predict_parent = lambda t: self.backend.predict(parent, t)  # noqa: E731
        report = self._timed("parent", dev_report, self._counted(exp, n, "parent", "dev", predict_parent), dev)
        parent_score, _ = self._timed("parent", rsi_eval.evaluate, self._counted(exp, n, "parent", "hidden", predict_parent),
                                      exp, n, self._retention(exp, n, "parent", parent))
        seed = int(hashlib.sha256(f"{exp}:{n}".encode()).hexdigest(), 16) % 10**8
        proposal = propose(parent_policy, report, ledger["rounds"])
        self._progress(exp, n, "proposal", proposal=proposal)
        rec = {"round": n, "parent": {"ref": parent_ref, "policy": parent_policy}, "plan": plan, "proposal": proposal,
               "dev_report": {k: report[k] for k in ("error_rate", "n_mistakes", "n")}, "meta": False,
               "scores": {"parent": parent_score}}
        is_meta = set(proposal.get("change") or {}) == {"next_rule"}
        rec["meta"] = is_meta
        try:
            if is_meta:
                baseline_policy, cand_policy, rec["meta_test"] = self._meta_arms(parent_policy, proposal, report, ledger["rounds"])
            else:
                baseline_policy, cand_policy = parent_policy, validate_proposal(parent_policy, proposal)
        except ValueError as e:
            return self._reject_early(rec, f"{'the rule change cannot be tested' if is_meta else 'invalid proposal'}: {e}")
        rec["baseline_policy"], rec["candidate_policy"] = baseline_policy, cand_policy
        if is_meta and _training_part(baseline_policy) == _training_part(cand_policy):
            return self._reject_early(rec, "rule change: both rules propose the same training change now, so the new "
                                           "rule makes no measurable difference this round")
        arms = {"baseline": baseline_policy, "candidate": cand_policy}
        if not is_meta and not _same_policy(parent_policy, ledger["initial_policy"]):
            arms["original"] = ledger["initial_policy"]
        trained, sheets, required_left = {}, {}, 2
        for name, pol in arms.items():
            optional = name == "original"
            if not self._room_for_arm(ledger, n, name, required_left, optional):
                rec["policy_test"] = {"skipped": "not enough GPU-minute budget left for the original-policy arm"}
                continue
            self._progress(exp, n, f"training {name}", arm=name)
            records = sample_practice(pol, practice, replay, report["error_rate"], seed)  # the SAME seed for every arm
            handle = self._timed(name, self.backend.train, parent, records, float(pol["lr"]), lim.steps_per_candidate, seed,
                                 progress=lambda step, arm=name: self._beat(exp, n, arm, step, "train"))
            trained[name] = handle
            rec["scores"][name], sheets[name] = self._timed(
                name, rsi_eval.evaluate, self._counted(exp, n, name, "hidden", lambda t, h=handle: self.backend.predict(h, t)),
                exp, n, self._retention(exp, n, name, handle))
            if not optional:
                required_left -= 1
        scores = rec["scores"]
        b, c = scores["baseline"], scores["candidate"]
        pair = rsi_eval.paired(sheets["baseline"], sheets["candidate"])
        gain, p = round(c["success"] - b["success"], 4), pair["p_value"]
        regressions = []
        if c["unintended_start_rate"] > b["unintended_start_rate"] + lim.max_unintended_increase:
            regressions.append(f"unintended starts rose {b['unintended_start_rate']:.1%} -> {c['unintended_start_rate']:.1%}")
        if c.get("retention", 1) < parent_score.get("retention", 1) - lim.max_retention_drop:
            regressions.append(f"checklist retention fell {parent_score['retention']:.1%} -> {c['retention']:.1%}")
        accept = gain >= lim.min_gain and p <= lim.max_p and not regressions
        evidence = f"{pair['candidate_only']} hidden items fixed vs {pair['baseline_only']} broken, one-sided sign test p={p:.3f}"
        if accept:
            reason = f"candidate beat the baseline by {gain:+.1%} ({evidence})"
        elif regressions:
            reason = "; ".join(regressions)
        elif gain < lim.min_gain:
            reason = f"gain {gain:+.1%} below the {lim.min_gain:.0%} minimum ({evidence})"
        else:
            reason = f"gain {gain:+.1%} is not significant: p={p:.3f} > {lim.max_p:g} ({evidence})"
        if is_meta:
            reason = f"rule change {rec['meta_test']['old_rule']} -> {rec['meta_test']['new_rule']} (meta test): {reason}"
        rec.update(paired=pair, p_value=p, gain_over_baseline=gain, regressions=regressions,
                   decision="accept" if accept else "reject", reason=reason)
        if "original" in scores:
            o = scores["original"]
            delta = round(b["success"] - o["success"], 4)
            rec["policy_test"] = {"inherited_policy_success": b["success"], "original_policy_success": o["success"],
                                  "delta": delta, "p_value": rsi_eval.paired(sheets["original"], sheets["baseline"])["p_value"],
                                  "verdict": "inherited policy better" if delta >= lim.min_gain else
                                  "no meaningful difference" if abs(delta) < lim.min_gain else "original policy better"}
        if accept:
            variant = f"experiments/{exp}/round-{n}"
            meta = {"experiment": exp, "round": n, "parent": parent_ref, "proposal": proposal, "scores": scores,
                    "p_value": p, "gain_over_baseline": gain, "meta_test": rec.get("meta_test")}
            self._progress(exp, n, "saving child")
            rev = self._timed("save", self.store.save, exp, n, self.backend.state(trained["candidate"]), cand_policy, meta)
            rec["child"] = {"ref": {"kind": "rsi", "revision": rev, "experiment": exp, "round": n, "variant": variant},
                            "policy": cand_policy}
            rec["next_parent"] = rec["child"]
        else:
            rec["next_parent"] = {"ref": parent_ref, "policy": parent_policy}  # a losing candidate never replaces the parent
        rec["cost"] = self._cost()
        rec["gpu_minutes"] = round(self._minutes, 3)
        return rec


def round_record(experiment: str, rec: dict) -> dict:
    """The `rsi_round` record emitted after every finished round; Shared Canvas registers `child` as a release."""
    cand = (rec.get("scores") or {}).get("candidate") or {}
    child = (rec.get("child") or {}).get("ref")
    prop = rec.get("proposal") or {}
    return {"type": "rsi_round", "experiment": experiment, "round": rec["round"], "decision": rec["decision"],
            "reason": rec["reason"], "scores": rec.get("scores") or {}, "gain_over_baseline": rec.get("gain_over_baseline"),
            "p_value": rec.get("p_value"), "meta": bool(rec.get("meta")), "candidate_success": cand.get("success"),
            "unintended": cand.get("unintended_start_rate"),
            "child": ({"revision": child["revision"], "experiment": experiment, "round": rec["round"],
                       "variant": child.get("variant") or f"experiments/{experiment}/round-{rec['round']}"} if child else None),
            "next_parent": rec["next_parent"],
            "proposal": {k: prop.get(k) for k in ("lever", "change", "hypothesis", "generated_by")},
            "paired": rec.get("paired"), "gpu_minutes": rec.get("gpu_minutes")}


def summary(ledger: dict) -> list[dict]:
    rows = []
    for r in ledger["rounds"]:
        rows.append({"round": r["round"], "parent": r["parent"]["ref"].get("revision"), "proposal": r["proposal"]["change"],
                     "generated_by": r["proposal"].get("generated_by"), "parent_success": r["scores"]["parent"]["success"],
                     "baseline_success": r["scores"].get("baseline", {}).get("success"),
                     "candidate_success": r["scores"].get("candidate", {}).get("success"),
                     "unintended": r["scores"].get("candidate", {}).get("unintended_start_rate"),
                     "decision": r["decision"], "reason": r["reason"], "child": (r.get("child") or {}).get("ref", {}).get("revision"),
                     "next_policy": r["next_parent"]["policy"], "gpu_minutes": r["gpu_minutes"],
                     "policy_test": r.get("policy_test"), "p_value": r.get("p_value"),
                     "gain_over_baseline": r.get("gain_over_baseline"), "meta": bool(r.get("meta"))})
    return rows


def replay_buffer(seed: int = 3) -> list[dict]:
    """Verified earlier examples mixed into practice to check for forgetting (labels are known by construction)."""
    rng = random.Random(seed)
    recs = [checklist_example(rng, False) for _ in range(120)]
    recs += [{"family": "greeting", "messages": [{"role": "user", "content": q}, {"role": "assistant", "content": a}]} for q, a in GREETINGS]
    return recs


# -- Shared Canvas entry point -------------------------------------------------------------------------------------
_EXPERIMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
SCRATCH_ONLY = "experiments run on Sorrel Tiny (from scratch) releases or their RSI children"


def stop_files(root: Path, experiment: str | None) -> list[Path]:
    """<root>/<experiment>.STOP (when an experiment is named) and the global <root>/STOP."""
    return ([Path(root) / f"{experiment}.STOP"] if experiment else []) + [Path(root) / "STOP"]


def stop_requested(root: Path, experiment: str | None) -> bool:
    return any(p.exists() for p in stop_files(root, experiment))


def clear_stop_files(root: Path, experiment: str | None) -> None:
    for p in stop_files(root, experiment):
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def start_point(folder: str | Path) -> tuple[dict | None, dict | None]:
    """(policy, lineage) for the release an experiment starts from. Only scratch releases qualify (RSI children are
    scratch releases too). A child's folder holds policy.json: the experiment then starts from that policy, and its
    lineage comes from release.json's 'rsi' entry. A plain release gives (None, None): INITIAL_POLICY."""
    folder = Path(folder)
    try:
        meta = json.loads((folder / "release.json").read_text("utf-8"))
    except (OSError, ValueError):
        meta = {}
    kind = meta.get("kind") if isinstance(meta, dict) else None
    if kind != "scratch":
        what = f"This release's kind is {kind!r}" if kind else "This is not a Sorrel release (release.json names no kind)"
        raise ValueError(f"{what}: {SCRATCH_ONLY}.")
    policy_file = folder / "policy.json"
    if not policy_file.exists():
        return None, None
    policy = check_policy(json.loads(policy_file.read_text("utf-8")))
    return policy, (meta.get("rsi") or {"note": "this release has policy.json but no 'rsi' entry in release.json"})


def app_entry(req: dict, emit) -> dict:
    """op=rsi from Shared Canvas: sub=run | status | stop. Runs in its own kernel so chat stays pinned and responsive.

    run     resumes the named experiment when it has a ledger, else starts it. Clears that experiment's STOP file and
            the global STOP file first. Emits rsi_progress records (stages and throttled heartbeats) and one
            rsi_round record per finished round, then returns rsi_done.
    stop    writes <RSI_ROOT>/<experiment>.STOP when an experiment is named, and always <RSI_ROOT>/STOP.
    status  the ledger and its summary."""
    from .hub import fetch_release
    sub = req.get("sub")
    root = RSI_ROOT
    named = str(req.get("experiment") or "").strip()
    valid_name = bool(_EXPERIMENT_NAME.fullmatch(named))
    if sub == "stop":
        root.mkdir(parents=True, exist_ok=True)
        for p in stop_files(root, named if valid_name else None):
            p.write_text("stop", "utf-8")
        return {"type": "rsi_stop_requested", "experiment": named or None}
    if named and not valid_name:
        return {"type": "error", "error": f"experiment names use letters, digits, '.', '_' and '-' only (got {named!r})",
                "recover": "choose another experiment name"}
    exp = named or "stopwatch-1"
    if sub == "run":
        clear_stop_files(root, exp)  # a stop left over from an earlier run must not end this one
    write = req.pop("hf_write_token", None)
    read = req.pop("hf_read_token", None) or write
    store = HubStore(write, req["repo"]) if write else None
    if sub == "status":
        led = store.load_ledger(exp) if store else None
        return {"type": "rsi_status", "experiment": exp, "ledger": led, "summary": summary(led) if led else []}
    if sub != "run":
        return {"type": "error", "error": f"unknown rsi sub-op {sub!r}"}
    if not store:
        return {"type": "error", "error": "Saving experiment revisions needs the write token.", "recover": "add the write token"}
    import torch
    from safetensors.torch import load_model
    from .model import Sorrel, SorrelConfig
    from .tokenizer import SorrelTokenizer
    if not torch.cuda.is_available():
        return {"type": "error", "error": "No GPU on this runtime.", "recover": "reconnect to a GPU runtime"}
    free = torch.cuda.mem_get_info()[0] / 1e9
    if free < float(req.get("min_free_gb", 1.0)):
        return {"type": "error", "error": f"Only {free:.1f} GB of GPU memory is free while chat is loaded.",
                "recover": "run the experiment after the chat session (Stop chat, then Run improvement experiment)"}
    base = fetch_release(read, req["repo"], req["revision"], req["variant"])
    try:
        start_policy, lineage = start_point(base)
    except ValueError as e:
        return {"type": "error", "error": str(e),
                "recover": "choose a Sorrel Tiny (from scratch) release or one of its RSI children"}
    tok = SorrelTokenizer.load(base / "tokenizer.json")
    store.tok = tok

    def loader(ref):
        if ref.get("kind") == "rsi":
            folder = store.load(ref["revision"], ref["experiment"], ref["round"])["folder"]
        else:
            folder = fetch_release(read, ref["repo"], ref["revision"], ref["variant"])
        m = Sorrel(SorrelConfig.load(folder / "config.json"))
        load_model(m, str(folder / "model.safetensors"))
        return m

    retention = [checklist_example(random.Random(4242 + i), True) for i in range(30)]
    backend = TorchBackend(tok, loader, retention)
    lim = Limits(max_rounds=int(req.get("max_rounds", 2)), gpu_minutes=float(req.get("gpu_minutes", 20)))
    ctl = Controller(backend, store, lim, log=emit, stop_flag=lambda: stop_requested(root, exp),
                     clear_stop=lambda: clear_stop_files(root, exp))
    start = {"kind": "release", "repo": req["repo"], "revision": req["revision"], "variant": req["variant"]}
    led = ctl.run(exp, start, replay_buffer(), policy=start_policy, lineage=lineage)
    return {"type": "rsi_done", "experiment": exp, "summary": summary(led), "status": led["status"],
            "stop_reason": led["stop_reason"], "gpu_minutes": led["gpu_minutes"]}
