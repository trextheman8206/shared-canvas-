"""Training on Colab: hardware detection, batch sizing, pretraining + instruction tuning, resumable checkpoints."""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import torch

from .model import Sorrel, SorrelConfig, count_parameters, estimate_memory
from .tokenizer import SorrelTokenizer


# -- hardware ------------------------------------------------------------------------------------------------------
# bf16 is chosen from the GPU's compute capability, never from torch.cuda.is_bf16_supported(): a T4 (7.5) answers
# True there because PyTorch can emulate bf16, which is slow. Native bf16 starts with Ampere (8.0: A100, L4 is 8.9).

def detect_hardware(path: str = "/content") -> dict:
    hw = {"cuda": torch.cuda.is_available(), "gpu": None, "vram_total_gb": 0.0, "vram_free_gb": 0.0,
          "bf16": False, "fp16": False, "capability": None, "disk_free_gb": None}
    if hw["cuda"]:
        props = torch.cuda.get_device_properties(0)
        free, total = torch.cuda.mem_get_info()
        hw.update(gpu=props.name, vram_total_gb=round(total / 1e9, 2), vram_free_gb=round(free / 1e9, 2),
                  bf16=props.major >= 8, fp16=True, capability=f"{props.major}.{props.minor}")
    try:
        hw["disk_free_gb"] = round(shutil.disk_usage(path if os.path.exists(path) else ".").free / 1e9, 1)
    except OSError:
        pass
    return hw


def precision_for(hw: dict) -> torch.dtype:
    if hw.get("bf16"):
        return torch.bfloat16
    if hw.get("fp16"):
        return torch.float16  # T4 has no native bf16: fp16 with loss scaling
    return torch.float32


def train_dtype(device: str | torch.device) -> torch.dtype:
    """Mixed-precision dtype for training on `device`: bf16 on Ampere and newer (compute capability >= 8), fp16 with
    loss scaling on older GPUs such as the T4, fp32 on the CPU."""
    device = torch.device(device)
    if device.type != "cuda":
        return torch.float32
    return torch.bfloat16 if torch.cuda.get_device_capability(device)[0] >= 8 else torch.float16


def pick_batch(cfg: SorrelConfig, hw: dict, *, tokens_per_step: int = 32_768, headroom: float = 0.8) -> dict:
    """Largest power-of-two micro-batch whose estimated memory fits, then gradient accumulation to reach the
    target tokens per optimizer step. Turns on activation checkpointing if even batch 1 doesn't fit."""
    budget = (hw.get("vram_free_gb") or 4.0) * headroom
    seq = cfg.max_seq_len
    for ckpt in (False, True):
        cfg.activation_checkpointing = ckpt
        for micro in (64, 32, 16, 8, 4, 2, 1):
            if estimate_memory(cfg, batch=micro, seq=seq)["total_gb"] <= budget:
                accum = max(1, tokens_per_step // (micro * seq))
                return {"micro_batch": micro, "seq_len": seq, "grad_accum": accum,
                        "activation_checkpointing": ckpt, "tokens_per_step": micro * seq * accum}
    raise RuntimeError(f"{cfg.name} does not fit in {budget:.1f} GB even with batch 1 and checkpointing; "
                       "choose a smaller preset or a larger GPU")


def plan_pretraining(batch: dict, token_budget: int | None, default_steps: int) -> dict:
    """Pretraining length that the step budget, the token budget and the LR schedule all agree on.

    With a token budget the run is TOKEN_BUDGET // tokens_per_step optimizer steps (so the cosine schedule finishes
    exactly when the budget does, instead of being cut early); without one it is `default_steps`. Four checkpoints
    land in every run, at least 50 steps apart."""
    tps = int(batch["tokens_per_step"])
    steps = max(1, int(token_budget) // tps) if token_budget else max(1, int(default_steps))
    return {"steps": steps, "checkpoint_every": max(50, steps // 4), "tokens_per_step": tps, "tokens": steps * tps}


# -- data ----------------------------------------------------------------------------------------------------------

class PackedStream:
    """Pretraining batches: documents joined with <|eos|>, cut into seq_len+1 windows, visited in a seeded order.
    `position` (epoch, index) is saved in checkpoints so a resumed run continues with the next unseen window."""

    def __init__(self, tok: SorrelTokenizer, texts: list[str], seq_len: int, seed: int = 0) -> None:
        ids: list[int] = []
        for t in texts:
            ids.extend(tok.encode(t) + [tok.sp("<|eos|>")])
        n = (len(ids) - 1) // seq_len
        self.data = torch.tensor(ids[: n * seq_len + 1], dtype=torch.long)
        self.seq, self.windows, self.seed = seq_len, n, seed
        self.epoch, self.index = 0, 0
        self._order = self._perm()

    def _perm(self) -> list[int]:
        order = list(range(self.windows))
        random.Random(self.seed + self.epoch).shuffle(order)
        return order

    @property
    def tokens(self) -> int:
        return self.windows * self.seq

    def position(self) -> dict:
        return {"epoch": self.epoch, "index": self.index, "seed": self.seed}

    def restore(self, pos: dict) -> None:
        self.epoch, self.index, self.seed = pos["epoch"], pos["index"], pos["seed"]
        self._order = self._perm()

    def batch(self, size: int) -> tuple[torch.Tensor, torch.Tensor, None]:
        xs, ys = [], []
        for _ in range(size):
            if self.index >= self.windows:
                self.epoch, self.index = self.epoch + 1, 0
                self._order = self._perm()
            w = self._order[self.index]
            self.index += 1
            chunk = self.data[w * self.seq: w * self.seq + self.seq + 1]
            xs.append(chunk[:-1])
            ys.append(chunk[1:])
        return torch.stack(xs), torch.stack(ys), None


class ChatStream(PackedStream):
    """Instruction tuning batches: one conversation per row, loss only on assistant tokens."""

    def __init__(self, tok: SorrelTokenizer, records: list[dict], seq_len: int, seed: int = 0) -> None:
        self.rows = []
        pad = tok.sp("<|pad|>")
        for r in records:
            ids, mask = tok.encode_chat(r["messages"])
            ids, mask = ids[: seq_len + 1], mask[: seq_len + 1]
            if sum(mask[1:]) == 0:
                continue
            fill = seq_len + 1 - len(ids)
            self.rows.append((ids + [pad] * fill, mask + [0] * fill))
        self.seq, self.windows, self.seed = seq_len, len(self.rows), seed
        self.epoch, self.index = 0, 0
        self._order = self._perm()

    @property
    def tokens(self) -> int:
        return sum(sum(m) for _, m in self.rows)

    def batch(self, size: int):
        xs, ys, ms = [], [], []
        for _ in range(size):
            if self.index >= self.windows:
                self.epoch, self.index = self.epoch + 1, 0
                self._order = self._perm()
            ids, mask = self.rows[self._order[self.index]]
            self.index += 1
            t = torch.tensor(ids)
            m = torch.tensor(mask[1:])
            y = t[1:].masked_fill(m == 0, -100)
            xs.append(t[:-1])
            ys.append(y)
            ms.append(m)
        return torch.stack(xs), torch.stack(ys), torch.stack(ms)


# -- training ------------------------------------------------------------------------------------------------------

@dataclass
class Budget:
    max_steps: int = 600
    max_tokens: int | None = None
    max_minutes: float | None = 20.0
    eval_every: int = 100
    checkpoint_every: int = 200


@dataclass
class TrainState:
    step: int = 0
    tokens: int = 0
    phase: str = "pretrain"
    seconds: float = 0.0
    history: list = field(default_factory=list)


class Trainer:
    def __init__(self, model: Sorrel, *, lr: float = 3e-3, min_lr: float = 3e-4, warmup: int = 50, total_steps: int = 600,
                 weight_decay: float = 0.1, micro_batch: int = 16, grad_accum: int = 1, dtype: torch.dtype = torch.float32,
                 device: str | None = None, seed: int = 0) -> None:
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model = model.to(self.device)
        self.dtype = dtype
        decay = [p for n, p in model.named_parameters() if p.dim() >= 2]
        no_decay = [p for n, p in model.named_parameters() if p.dim() < 2]
        self.opt = torch.optim.AdamW([{"params": decay, "weight_decay": weight_decay}, {"params": no_decay, "weight_decay": 0.0}],
                                     lr=lr, betas=(0.9, 0.95), fused=self.device == "cuda")
        self.lr, self.min_lr, self.warmup, self.total = lr, min_lr, warmup, total_steps
        self.phase_start = 0
        self.sched = torch.optim.lr_scheduler.LambdaLR(self.opt, self._lr_lambda)
        self.scaler = torch.amp.GradScaler("cuda", enabled=dtype == torch.float16)
        self.micro, self.accum = micro_batch, grad_accum
        self.state = TrainState()
        self.seed = seed
        torch.manual_seed(seed)
        random.seed(seed)
        self.peak_vram_gb = 0.0

    def _lr_lambda(self, step: int) -> float:
        step -= self.phase_start
        if step < self.warmup:
            return (step + 1) / self.warmup
        progress = min(1.0, (step - self.warmup) / max(1, self.total - self.warmup))
        return (self.min_lr + 0.5 * (self.lr - self.min_lr) * (1 + math.cos(math.pi * progress))) / self.lr

    def set_schedule(self, lr: float, min_lr: float, warmup: int, steps: int) -> None:
        """Starts a new phase (e.g. instruction tuning) with its own warmup and cosine decay over `steps`."""
        self.lr, self.min_lr, self.warmup, self.total = lr, min_lr, warmup, steps
        self.phase_start = self.state.step
        self.sched.base_lrs = [lr for _ in self.opt.param_groups]
        for g in self.opt.param_groups:
            g["lr"] = lr * self._lr_lambda(self.state.step)

    def _autocast(self):
        return torch.autocast(device_type="cuda" if self.device == "cuda" else "cpu", dtype=self.dtype,
                              enabled=self.dtype != torch.float32)

    @torch.no_grad()
    def evaluate(self, stream: PackedStream, batches: int = 8) -> float:
        self.model.eval()
        saved = stream.position()
        stream.restore({"epoch": 0, "index": 0, "seed": stream.seed})
        losses = []
        for _ in range(min(batches, max(1, stream.windows // self.micro))):
            x, y, m = stream.batch(self.micro)
            with self._autocast():
                _, loss = self.model(x.to(self.device), y.to(self.device), loss_mask=m.to(self.device) if m is not None else None)
            losses.append(float(loss))
        stream.restore(saved)
        self.model.train()
        return sum(losses) / len(losses)

    def budget_reached(self, budget: Budget) -> str | None:
        """Why `budget` leaves nothing more to train from the current state (its steps or tokens are used up), else
        None. A resumed run uses this to say so out loud instead of silently training 0 steps."""
        if self.state.step >= budget.max_steps:
            return f"step {self.state.step} reached max_steps {budget.max_steps}"
        if budget.max_tokens and self.state.tokens >= budget.max_tokens:
            return f"{self.state.tokens:,} tokens reached max_tokens {budget.max_tokens:,}"
        return None

    def train(self, stream: PackedStream, budget: Budget, *, val: PackedStream | None = None, phase: str = "pretrain",
              on_checkpoint=None, log=print, on_step=None) -> dict:
        """Trains until a budget runs out. `on_step(step, loss)` runs after every optimizer step (heartbeats, stop
        checks); an exception it raises ends training."""
        self.model.train()
        self.state.phase = phase
        start, start_tokens, start_step = time.time(), self.state.tokens, self.state.step
        already = self.budget_reached(budget)
        if already:
            log(f"[{phase}] nothing to train: the budget is already met ({already})")
        if self.device == "cuda":
            torch.cuda.reset_peak_memory_stats()
        while True:
            elapsed = time.time() - start
            if self.budget_reached(budget):
                break
            if budget.max_minutes and elapsed / 60 >= budget.max_minutes:
                log(f"time budget reached at step {self.state.step}")
                break
            self.opt.zero_grad(set_to_none=True)
            total = 0.0
            for _ in range(self.accum):
                x, y, m = stream.batch(self.micro)
                with self._autocast():
                    _, loss = self.model(x.to(self.device), y.to(self.device), loss_mask=m.to(self.device) if m is not None else None)
                self.scaler.scale(loss / self.accum).backward()
                total += float(loss.detach()) / self.accum
                self.state.tokens += int((y != -100).sum())
            self.scaler.unscale_(self.opt)
            torch.nn.utils.clip_grad_norm_(self.model.parameters(), 1.0)
            self.scaler.step(self.opt)
            self.scaler.update()
            self.sched.step()
            self.state.step += 1
            if on_step is not None:
                on_step(self.state.step, total)
            if self.state.step % 20 == 0 or self.state.step == 1:
                tps = (self.state.tokens - start_tokens) / max(1e-6, time.time() - start)
                log(f"[{phase}] step {self.state.step} loss {total:.3f} lr {self.sched.get_last_lr()[0]:.2e} {tps:,.0f} tok/s")
            if val is not None and self.state.step % budget.eval_every == 0:
                v = self.evaluate(val)
                self.state.history.append({"step": self.state.step, "phase": phase, "train_loss": total, "val_loss": v})
                log(f"[{phase}] step {self.state.step} validation loss {v:.3f}")
            if on_checkpoint and self.state.step % budget.checkpoint_every == 0:
                on_checkpoint(self, stream)
        secs = time.time() - start
        self.state.seconds += secs
        if self.device == "cuda":
            self.peak_vram_gb = max(self.peak_vram_gb, torch.cuda.max_memory_allocated() / 1e9)
        trained = self.state.tokens - start_tokens
        return {"phase": phase, "steps": self.state.step, "steps_trained": self.state.step - start_step, "tokens": trained,
                "seconds": round(secs, 1), "tokens_per_second": round(trained / max(secs, 1e-6), 1),
                "peak_vram_gb": round(self.peak_vram_gb, 3), "val_loss": self.evaluate(val) if val is not None else None}

    # -- resumable checkpoints -------------------------------------------------------------------------------------
    def save_checkpoint(self, folder: str | Path, stream: PackedStream, extra: dict | None = None, *, tokenizer=None,
                        extra_files: dict | None = None) -> dict:
        """Weights, optimizer/scheduler/scaler/RNG state, data position and step, then a SHA-256 manifest.

        `tokenizer` (saved as tokenizer.json) and `extra_files` ({file name: text | bytes | Path to copy}) are written
        BEFORE the manifest is computed, so verify_manifest covers them like every other checkpoint file."""
        from safetensors.torch import save_model
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        save_model(self.model, str(folder / "model.safetensors"))
        rng = {"python": random.getstate(), "torch": torch.get_rng_state(),
               "cuda": torch.cuda.get_rng_state_all() if torch.cuda.is_available() else None}
        torch.save({"optimizer": self.opt.state_dict(), "scheduler": self.sched.state_dict(),
                    "scaler": self.scaler.state_dict(), "rng": rng}, folder / "trainer_state.pt")
        meta = {"step": self.state.step, "tokens": self.state.tokens, "phase": self.state.phase,
                "seconds": self.state.seconds, "history": self.state.history, "data_position": stream.position(),
                "config": self.model.cfg.to_dict(), **(extra or {})}
        (folder / "state.json").write_text(json.dumps(meta, indent=2), "utf-8")
        if tokenizer is not None:
            tokenizer.save(folder / "tokenizer.json")
        for name, content in (extra_files or {}).items():
            if Path(name).name != name or name in ("", ".", "..", "manifest.json"):
                raise ValueError(f"extra checkpoint file {name!r} must be a plain file name")
            target = folder / name
            if isinstance(content, Path):
                shutil.copyfile(content, target)
            elif isinstance(content, (bytes, bytearray)):
                target.write_bytes(bytes(content))
            else:
                target.write_text(str(content), "utf-8")
        manifest = {"files": {p.name: sha256(p) for p in sorted(folder.iterdir()) if p.is_file() and p.name != "manifest.json"},
                    "step": self.state.step, "created": time.time()}
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
        return manifest

    def restore_scaler(self, saved: dict | None) -> bool:
        """Loads a saved GradScaler state only when it is non-empty AND this run scales losses (fp16). A bf16 or fp32
        checkpoint carries an empty scaler state, and a bf16 run needs none, so the fresh scaler is kept: resuming a
        bf16 checkpoint on an fp16 GPU (or the other way round) works."""
        if saved and self.scaler.is_enabled():
            self.scaler.load_state_dict(saved)
            return True
        return False

    def load_checkpoint(self, folder: str | Path, stream: PackedStream) -> dict:
        from safetensors.torch import load_model
        folder = Path(folder)
        verify_manifest(folder)
        load_model(self.model, str(folder / "model.safetensors"), device=self.device)
        st = torch.load(folder / "trainer_state.pt", map_location=self.device, weights_only=False)
        self.opt.load_state_dict(st["optimizer"])
        self.sched.load_state_dict(st["scheduler"])
        self.restore_scaler(st.get("scaler"))
        random.setstate(st["rng"]["python"])
        torch.set_rng_state(st["rng"]["torch"].cpu())
        if st["rng"]["cuda"] is not None and torch.cuda.is_available():
            torch.cuda.set_rng_state_all([s.cpu() for s in st["rng"]["cuda"]])
        meta = json.loads((folder / "state.json").read_text("utf-8"))
        self.state = TrainState(step=meta["step"], tokens=meta["tokens"], phase=meta["phase"],
                                seconds=meta["seconds"], history=meta["history"])
        stream.restore(meta["data_position"])
        return meta


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_manifest(folder: str | Path) -> dict:
    folder = Path(folder)
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    for name, digest in manifest["files"].items():
        if sha256(folder / name) != digest:
            raise ValueError(f"checkpoint file {name} does not match its manifest")
    return manifest


# -- evaluation on the narrow task ---------------------------------------------------------------------------------

def reply(model: Sorrel, tok: SorrelTokenizer, messages: list[dict], max_new_tokens: int = 96, temperature: float = 0.0,
          emotions=None) -> dict:
    """One assistant turn for `messages`, encoded exactly as training and serving encode scratch models: no system
    turn is added (Sorrel Tiny is trained and served without one)."""
    ids, _ = tok.encode_chat(messages, add_generation_prompt=True)
    out = model.generate(ids, max_new_tokens=max_new_tokens, temperature=temperature, stop=tok.stop_ids, emotions=emotions)
    return tok.parse_reply(out)


def evaluate_checklist(model: Sorrel, tok: SorrelTokenizer, test: list[dict], show: int = 3, on_item=None) -> dict:
    """Notes -> checklist success on `test` (user turn only, no system turn). `on_item(k)` runs after each item."""
    from .data import parse_checklist
    model.eval()
    ok, samples = 0, []
    for k, r in enumerate(test, 1):
        got = reply(model, tok, r["messages"][:1])
        items = parse_checklist(got["content"])
        hit = [i.lower() for i in items] == [a.lower() for a in r["answer"]]
        ok += hit
        if len(samples) < show:
            samples.append({"input": r["messages"][0]["content"], "output": got["content"], "correct": hit})
        if on_item is not None:
            on_item(k)
    return {"task": "notes_to_checklist", "n": len(test), "success": round(ok / max(1, len(test)), 3), "samples": samples}


def estimate_gpu_hours(params: int, tokens: float, measured: dict) -> float | None:
    """Extrapolates from a measured run using the standard 6*N*D training FLOPs and the same achieved FLOP/s.
    Small models reach lower utilisation than large ones, so this tends to overestimate. None when there is no
    measured speed to extrapolate from (e.g. a resumed run that had nothing left to pretrain)."""
    achieved = 6 * float(measured.get("parameters") or 0) * float(measured.get("tokens_per_second") or 0)
    if achieved <= 0:
        return None
    return 6 * params * tokens / achieved / 3600


def build_model(cfg: SorrelConfig) -> tuple[Sorrel, int]:
    m = Sorrel(cfg)
    return m, count_parameters(m)
