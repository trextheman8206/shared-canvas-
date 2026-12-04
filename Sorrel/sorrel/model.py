"""Sorrel: a decoder-only Transformer written from scratch in PyTorch.

Pieces: token embedding, rotary positional encoding (RoPE), causal self-attention (grouped-query for the big
presets), SwiGLU feed-forward, RMSNorm, tied input/output embeddings, and an optional ternary-emotion conditioning
layer. Generation is autoregressive with a key/value cache.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.checkpoint import checkpoint

FAMILY = "Sorrel"


@dataclass
class SorrelConfig:
    name: str = "sorrel-tiny"
    vocab_size: int = 4096
    d_model: int = 256
    n_layers: int = 6
    n_heads: int = 4
    n_kv_heads: int | None = None  # None = same as n_heads (plain multi-head attention)
    d_ff: int = 688
    max_seq_len: int = 256
    rope_theta: float = 10000.0
    norm_eps: float = 1e-5
    dropout: float = 0.0
    tie_embeddings: bool = True
    n_emotions: int = 0  # >0 adds the ternary-emotion conditioning layer (see emotions.py)
    activation_checkpointing: bool = False
    # Training plan recorded with the preset (used for estimates and reports, not by the network itself).
    plan: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.n_kv_heads is None:
            self.n_kv_heads = self.n_heads
        if self.d_model % self.n_heads:
            raise ValueError("d_model must be divisible by n_heads")
        if self.n_heads % self.n_kv_heads:
            raise ValueError("n_heads must be a multiple of n_kv_heads")
        if (self.d_model // self.n_heads) % 2:
            raise ValueError("head size must be even for rotary encoding")

    @property
    def head_dim(self) -> int:
        return self.d_model // self.n_heads

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SorrelConfig":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    @classmethod
    def load(cls, path: str | Path) -> "SorrelConfig":
        return cls.from_dict(json.loads(Path(path).read_text("utf-8-sig")))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2), "utf-8")


def analytic_param_count(cfg: SorrelConfig) -> int:
    """Exact parameter count from the config alone (no tensors), shared embedding counted once."""
    d, kv = cfg.d_model, cfg.n_kv_heads * cfg.head_dim
    attn = d * d + 2 * d * kv + d * d  # q, k, v, o (no biases)
    mlp = 3 * d * cfg.d_ff  # SwiGLU: gate, up, down
    norms = 2 * d
    per_layer = attn + mlp + norms
    emb = cfg.vocab_size * d
    head = 0 if cfg.tie_embeddings else cfg.vocab_size * d
    emotion = (cfg.n_emotions * 3 * 2 * d) if cfg.n_emotions else 0  # 3 states per dimension -> scale & shift
    return emb + cfg.n_layers * per_layer + d + head + emotion


class RMSNorm(nn.Module):
    def __init__(self, dim: int, eps: float) -> None:
        super().__init__()
        self.eps = eps
        self.weight = nn.Parameter(torch.ones(dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        norm = x.float().pow(2).mean(-1, keepdim=True).add(self.eps).rsqrt()
        return (x.float() * norm).type_as(x) * self.weight


def rope_tables(head_dim: int, length: int, theta: float, device=None) -> tuple[torch.Tensor, torch.Tensor]:
    inv = 1.0 / (theta ** (torch.arange(0, head_dim, 2, device=device, dtype=torch.float32) / head_dim))
    t = torch.arange(length, device=device, dtype=torch.float32)
    freqs = torch.outer(t, inv)
    return freqs.cos(), freqs.sin()


def apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    # x: (B, H, T, D); cos/sin: (T, D/2)
    x1, x2 = x[..., 0::2].float(), x[..., 1::2].float()
    cos, sin = cos[None, None], sin[None, None]
    out = torch.stack((x1 * cos - x2 * sin, x1 * sin + x2 * cos), dim=-1).flatten(-2)
    return out.type_as(x)


class Attention(nn.Module):
    def __init__(self, cfg: SorrelConfig) -> None:
        super().__init__()
        self.cfg = cfg
        d, hd = cfg.d_model, cfg.head_dim
        self.q = nn.Linear(d, cfg.n_heads * hd, bias=False)
        self.k = nn.Linear(d, cfg.n_kv_heads * hd, bias=False)
        self.v = nn.Linear(d, cfg.n_kv_heads * hd, bias=False)
        self.o = nn.Linear(cfg.n_heads * hd, d, bias=False)

    def forward(self, x, cos, sin, cache: dict | None = None, layer: int = 0):
        B, T, _ = x.shape
        H, KV, hd = self.cfg.n_heads, self.cfg.n_kv_heads, self.cfg.head_dim
        q = self.q(x).view(B, T, H, hd).transpose(1, 2)
        k = self.k(x).view(B, T, KV, hd).transpose(1, 2)
        v = self.v(x).view(B, T, KV, hd).transpose(1, 2)
        q, k = apply_rope(q, cos, sin), apply_rope(k, cos, sin)
        past = 0
        if cache is not None:
            if layer in cache:
                pk, pv = cache[layer]
                past = pk.shape[2]
                k, v = torch.cat([pk, k], 2), torch.cat([pv, v], 2)
            cache[layer] = (k, v)
        if KV != H:
            k = k.repeat_interleave(H // KV, dim=1)
            v = v.repeat_interleave(H // KV, dim=1)
        if past == 0:
            # Causal mask: position t attends to positions <= t only.
            y = F.scaled_dot_product_attention(q, k, v, is_causal=True,
                                               dropout_p=self.cfg.dropout if self.training else 0.0)
        else:
            S = k.shape[2]
            mask = torch.ones(T, S, dtype=torch.bool, device=x.device).tril(diagonal=past)
            y = F.scaled_dot_product_attention(q, k, v, attn_mask=mask)
        return self.o(y.transpose(1, 2).reshape(B, T, H * hd))


class SwiGLU(nn.Module):
    def __init__(self, cfg: SorrelConfig) -> None:
        super().__init__()
        self.gate = nn.Linear(cfg.d_model, cfg.d_ff, bias=False)
        self.up = nn.Linear(cfg.d_model, cfg.d_ff, bias=False)
        self.down = nn.Linear(cfg.d_ff, cfg.d_model, bias=False)

    def forward(self, x):
        return self.down(F.silu(self.gate(x)) * self.up(x))


class Block(nn.Module):
    def __init__(self, cfg: SorrelConfig) -> None:
        super().__init__()
        self.attn_norm = RMSNorm(cfg.d_model, cfg.norm_eps)
        self.attn = Attention(cfg)
        self.mlp_norm = RMSNorm(cfg.d_model, cfg.norm_eps)
        self.mlp = SwiGLU(cfg)
        self.drop = nn.Dropout(cfg.dropout)

    def forward(self, x, cos, sin, cache=None, layer=0):
        x = x + self.drop(self.attn(self.attn_norm(x), cos, sin, cache, layer))
        return x + self.drop(self.mlp(self.mlp_norm(x)))


class Sorrel(nn.Module):
    def __init__(self, cfg: SorrelConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.embed = nn.Embedding(cfg.vocab_size, cfg.d_model)
        self.blocks = nn.ModuleList(Block(cfg) for _ in range(cfg.n_layers))
        self.norm = RMSNorm(cfg.d_model, cfg.norm_eps)
        self.lm_head = nn.Linear(cfg.d_model, cfg.vocab_size, bias=False)
        if cfg.tie_embeddings:
            self.lm_head.weight = self.embed.weight  # one shared matrix
        self.emotion = None
        if cfg.n_emotions:
            from .emotions import EmotionConditioner
            self.emotion = EmotionConditioner(cfg.n_emotions, cfg.d_model)
        self.apply(self._init)
        for name, p in self.named_parameters():
            if name.endswith("o.weight") or name.endswith("down.weight"):
                nn.init.normal_(p, std=0.02 / math.sqrt(2 * cfg.n_layers))

    @staticmethod
    def _init(m: nn.Module) -> None:
        if isinstance(m, nn.Linear):
            nn.init.normal_(m.weight, std=0.02)
        elif isinstance(m, nn.Embedding):
            nn.init.normal_(m.weight, std=0.02)

    def forward(self, idx: torch.Tensor, targets: torch.Tensor | None = None, *, cache: dict | None = None,
                start: int = 0, emotions: torch.Tensor | None = None, loss_mask: torch.Tensor | None = None):
        B, T = idx.shape
        if start + T > self.cfg.max_seq_len:
            raise ValueError(f"sequence of {start + T} tokens exceeds max_seq_len {self.cfg.max_seq_len}")
        cos, sin = rope_tables(self.cfg.head_dim, start + T, self.cfg.rope_theta, idx.device)
        cos, sin = cos[start:], sin[start:]
        x = self.embed(idx)
        if self.emotion is not None and emotions is not None:
            x = self.emotion(x, emotions)
        for i, block in enumerate(self.blocks):
            if self.cfg.activation_checkpointing and self.training and cache is None:
                x = checkpoint(block, x, cos, sin, use_reentrant=False)
            else:
                x = block(x, cos, sin, cache, i)
        logits = self.lm_head(self.norm(x))
        if targets is None:
            return logits, None
        flat = F.cross_entropy(logits.float().view(-1, logits.size(-1)), targets.view(-1), ignore_index=-100,
                               reduction="none")
        if loss_mask is not None:
            m = loss_mask.view(-1).float()
            loss = (flat * m).sum() / m.sum().clamp(min=1)
        else:
            valid = (targets.view(-1) != -100).float()
            loss = (flat * valid).sum() / valid.sum().clamp(min=1)
        return logits, loss

    @torch.inference_mode()
    def generate(self, prompt: list[int], max_new_tokens: int = 128, temperature: float = 0.7, top_k: int = 40,
                 top_p: float = 0.95, stop: Iterable[int] = (), emotions: torch.Tensor | None = None,
                 on_token: Callable[[int], bool | None] | None = None, generator: torch.Generator | None = None) -> list[int]:
        """Autoregressive sampling. on_token(token) may return True to stop early (cancellation)."""
        device = next(self.parameters()).device
        stop = set(stop)
        keep = self.cfg.max_seq_len - max(1, min(max_new_tokens, self.cfg.max_seq_len // 2))
        prompt = prompt[-keep:]
        cache: dict = {}
        idx = torch.tensor([prompt], device=device)
        logits, _ = self(idx, cache=cache, start=0, emotions=emotions)
        pos, out = len(prompt), []
        for _ in range(max_new_tokens):
            nxt = sample(logits[0, -1], temperature, top_k, top_p, generator)
            if nxt in stop:
                break
            out.append(nxt)
            if on_token and on_token(nxt):
                break
            if pos + 1 > self.cfg.max_seq_len:
                break
            logits, _ = self(torch.tensor([[nxt]], device=device), cache=cache, start=pos, emotions=emotions)
            pos += 1
        return out


def sample(logits: torch.Tensor, temperature: float, top_k: int, top_p: float, generator=None) -> int:
    if temperature <= 0:
        return int(logits.argmax())
    logits = logits.float() / temperature
    if top_k:
        kth = torch.topk(logits, min(top_k, logits.numel())).values[-1]
        logits = logits.masked_fill(logits < kth, float("-inf"))
    probs = torch.softmax(logits, -1)
    if 0 < top_p < 1:
        sorted_p, order = probs.sort(descending=True)
        cut = sorted_p.cumsum(0) - sorted_p > top_p
        sorted_p[cut] = 0
        probs = torch.zeros_like(probs).scatter(0, order, sorted_p)
        probs = probs / probs.sum()
    return int(torch.multinomial(probs, 1, generator=generator))


def count_parameters(model: nn.Module) -> int:
    """Actual parameters; a tied embedding/output matrix is one tensor and is counted once."""
    seen, total = set(), 0
    for p in model.parameters():  # .parameters() already de-duplicates shared tensors
        if id(p) not in seen:
            seen.add(id(p))
            total += p.numel()
    return total


def meta_validate(cfg: SorrelConfig) -> dict:
    """Builds the network on PyTorch's 'meta' device: shapes and parameter count are real, no memory is allocated."""
    with torch.device("meta"):
        model = Sorrel(cfg)
        idx = torch.zeros(1, min(16, cfg.max_seq_len), dtype=torch.long)
        logits, _ = model(idx)
    counted = count_parameters(model)
    return {"name": cfg.name, "parameters": counted, "analytic": analytic_param_count(cfg),
            "logits_shape": list(logits.shape), "device": str(logits.device)}


def estimate_memory(cfg: SorrelConfig, *, batch: int = 1, seq: int | None = None, mode: str = "train",
                    weight_bytes: float = 2.0) -> dict:
    """Rough GPU memory estimate in GB. Training uses AdamW mixed precision: fp32 master weights, two fp32 moments,
    half-precision weights and gradients (about 16 bytes per parameter), plus activations."""
    n = analytic_param_count(cfg)
    seq = seq or cfg.max_seq_len
    if mode == "train":
        states = n * 16
        per_tok = cfg.d_model * (2 if cfg.activation_checkpointing else 34) * cfg.n_layers * 2  # bytes, rough
        acts = batch * seq * per_tok + batch * seq * cfg.vocab_size * 4  # plus fp32 logits
    else:
        states = n * weight_bytes
        acts = 2 * batch * seq * cfg.n_layers * cfg.n_kv_heads * cfg.head_dim * 2  # KV cache
    gb = (states + acts) / 1e9
    return {"parameters": n, "weights_gb": round(n * weight_bytes / 1e9, 3), "total_gb": round(gb * 1.1, 3),
            "mode": mode, "batch": batch, "seq": seq}
