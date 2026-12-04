"""TritNet - a from-scratch ternary neural network: TritMind's "gut instinct".

Most of TritMind's thinking happens in a big borrowed language model (the "brain").
TritNet is different: it is a *tiny* transformer written here line by line, and
every one of its linear-layer weights is a **trit** - -1, 0 or +1 (times one scale
number per layer). It learns two things:

* a **gut feeling** about code - "does this look like the buggy code I have seen
  before?" - :meth:`GutInstinct.predict_risk` answers with a risk in [0, 1];
* a little **byte-level language model**, so it gets a feel for what Python looks
  like (it can read the Python standard library, which is always on disk).

How ternary training works (the BitNet b1.58 recipe)
----------------------------------------------------
A normal layer computes ``y = x @ W.T`` with 32-bit floats. :class:`BitLinear` keeps a
full-precision *latent* ("shadow") copy of ``W`` for learning, but every forward pass
uses a quantized version of both the weights and the input:

1. **RMSNorm first.** The input is RMS-normalized so every token arrives at a similar
   scale (that is what makes 8 bits enough in step 3).
2. **Weights -> trits (absmean).** ``s = mean(|W|)`` and
   ``W_q = round(W / s).clamp(-1, 1) * s``. Weights smaller than about half the average
   become 0 (that input is ignored), the rest become +s or -s. Three states carry
   log2(3) = 1.58 bits of information - hence the name "b1.58".
3. **Activations -> 8 bits (absmax, per token).** ``k = 127 / max(|x|)`` for each token
   and ``x_q = round(x * k).clamp(-128, 127) / k``.
4. **Straight-through estimator (STE).** ``round`` has a zero gradient almost
   everywhere, which would stop learning dead. The trick ``x + (q - x).detach()`` makes
   the forward pass use ``q`` while the backward pass pretends the quantizer was not
   there, so gradients flow into the latent weights. Many small nudges add up until a
   latent weight crosses a rounding boundary and its trit flips. Those nudges come from
   :class:`TinyAdamW`, the Adam optimizer written out by hand in this file too.

Everything that is not a ``BitLinear`` (embeddings, norms, the tied output head and the
risk head) stays in full precision, as in the BitNet paper. On disk five trits fit in
one byte (3**5 = 243 <= 256), so :meth:`GutInstinct.export_ternary` stores the ternary
layers at 1.6 bits per weight - 20x smaller than float32.

PyTorch is optional: without it this module still imports, :class:`GutInstinct` logs a
friendly hint and ``predict_risk`` returns ``None`` (no gut feeling, nothing breaks).

Example::

    from tritmind.tritnet import GutInstinct, stdlib_corpus
    gut = GutInstinct(data_dir="tritmind_data")
    gut.train_lm(stdlib_corpus(max_files=50), steps=300)   # learn what Python looks like
    gut.train_on_examples(examples)                       # [(code, 1 = buggy / 0 = ok), ...]
    gut.predict_risk(some_code)                           # -> 0.0 .. 1.0
    gut.save()                                            # data_dir/tritnet.pt
    gut.export_ternary("gut.trit")                        # the whole net with packed trits
"""
from __future__ import annotations

import json
import math
import os
import random
import struct
import sysconfig
import threading
import time
from dataclasses import asdict, dataclass, fields
from typing import Any, Iterable, Sequence

from .log import LogFn, ensure_log
from .trits import pack_trits, to_symbols, unpack_trits

try:  # PyTorch is optional - see the module docstring.
    import torch
    from torch import nn
    from torch.nn import functional as F
except Exception as _exc:  # ImportError, or e.g. OSError from a broken CUDA / DLL install
    torch = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    F = None  # type: ignore[assignment]
    TORCH_IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"
else:
    TORCH_IMPORT_ERROR = ""

#: True when PyTorch could be imported. Tests (and curious users) may set it to False
#: *before* creating a :class:`GutInstinct` to see how TritMind behaves without torch.
TORCH_AVAILABLE = torch is not None

TORCH_HINT = (
    "TritNet (my from-scratch ternary gut-instinct network) needs PyTorch - run `pip install torch` "
    "(Colab already has it). Until then I have no gut feeling: predict_risk() returns None."
)

BITS_PER_WEIGHT = round(math.log2(3), 2)  # 1.58 bits of information in one trit
TRITS_PER_BYTE = 5  # 3**5 = 243 <= 256, so 1.6 bits per trit on disk
TRIT_MAGIC = b"TRITNET1"  # first 8 bytes of an exported ternary file
INIT_STD = 0.02  # standard deviation of the random initial weights
_DENSE_CODES = {"float16": "e", "float32": "f"}  # struct codes for full-precision tensors
_HALF_MAX = 65504.0  # largest float16 value
_RISK_WORDS = {-1: "looks fine", 0: "not sure", 1: "smells buggy"}

__all__ = [
    "TORCH_AVAILABLE",
    "ByteTokenizer",
    "TritNetConfig",
    "RMSNorm",
    "BitLinear",
    "TritNet",
    "TinyAdamW",
    "GutInstinct",
    "weight_quant",
    "activation_quant",
    "ste",
    "ternary_stats",
    "risk_to_trit",
    "stdlib_corpus",
    "examples_from_memory",
    "write_ternary_file",
    "read_ternary_file",
    "export_ternary_model",
    "model_from_ternary_file",
]


def _require_torch(what: str = "TritNet") -> None:
    """Raise a friendly ImportError when PyTorch is missing."""
    if not TORCH_AVAILABLE or torch is None:
        extra = f" (import error: {TORCH_IMPORT_ERROR})" if TORCH_IMPORT_ERROR else ""
        raise ImportError(f"{what} needs PyTorch - run `pip install torch`{extra}")


# =========================================================================== tokenizer
def _flatten_ids(ids: Any) -> list[int]:
    """Ids from a list / nested list / tensor / array; anything that is not a number is skipped."""
    if ids is None:
        return []
    if hasattr(ids, "tolist"):  # torch tensors and numpy arrays
        ids = ids.tolist()
    if isinstance(ids, (int, float)):
        ids = [ids]
    out: list[int] = []
    try:
        items = list(ids)
    except TypeError:
        return out
    for item in items:
        if isinstance(item, (list, tuple)):
            out.extend(_flatten_ids(item))
            continue
        try:
            out.append(int(item))
        except (TypeError, ValueError, OverflowError):
            continue
    return out


class ByteTokenizer:
    """The simplest possible tokenizer: one token per UTF-8 byte.

    Ids 0..255 are raw bytes, followed by three special tokens: ``BOS`` (256, "a text
    starts here"), ``EOS`` (257, "the text ended") and ``PAD`` (258, filler that makes the
    sequences of a batch equally long). Every text in every language - and all code - can
    be encoded: there is no vocabulary to learn and no unknown word.

    >>> tok = ByteTokenizer()
    >>> tok.encode("hi")
    [256, 104, 105]
    >>> tok.decode([256, 104, 105, 257])
    'hi'
    """

    BOS = 256
    EOS = 257
    PAD = 258
    vocab_size = 259
    bos_id = BOS
    eos_id = EOS
    pad_id = PAD
    special_names = {256: "<bos>", 257: "<eos>", 258: "<pad>"}

    def encode(self, text: Any, add_bos: bool = True, add_eos: bool = False) -> list[int]:
        """Text (or bytes) -> list of ids. Unencodable characters (lone surrogates) become '?'."""
        if isinstance(text, (bytes, bytearray, memoryview)):
            data = bytes(text)
        else:
            data = ("" if text is None else str(text)).encode("utf-8", errors="replace")
        ids = list(data)
        if add_bos:
            ids.insert(0, self.BOS)
        if add_eos:
            ids.append(self.EOS)
        return ids

    def decode(self, ids: Any) -> str:
        """Ids -> text. Special tokens are skipped; broken UTF-8 becomes U+FFFD (never raises)."""
        data = bytes(i for i in _flatten_ids(ids) if 0 <= i < 256)
        return data.decode("utf-8", errors="replace")

    def __repr__(self) -> str:
        return f"ByteTokenizer(vocab_size={self.vocab_size})"


# =========================================================================== config
def _whole(name: str, value: Any, minimum: int = 1) -> int:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if ok and isinstance(value, float):
        ok = math.isfinite(value) and value.is_integer()
    if not ok or int(value) < minimum:
        raise ValueError(f"TritNetConfig.{name} must be a whole number >= {minimum}, got {value!r}")
    return int(value)


@dataclass
class TritNetConfig:
    """The shape of a TritNet.

    The defaults make a net with about 1.4 million ternary weights (about 270 KB of
    packed trits) that trains in a few minutes on a Colab GPU. ``TritNetConfig.tiny()``
    is a toy that trains in seconds on a laptop CPU.
    """

    vocab_size: int = 259
    d_model: int = 192
    n_layers: int = 4
    n_heads: int = 6
    d_ff: int = 512
    max_len: int = 256
    dropout: float = 0.0

    def __post_init__(self) -> None:
        for name in ("vocab_size", "d_model", "n_layers", "n_heads", "d_ff"):
            setattr(self, name, _whole(name, getattr(self, name)))
        self.max_len = _whole("max_len", self.max_len, minimum=2)
        if self.d_model % self.n_heads:
            raise ValueError(
                f"d_model ({self.d_model}) must be divisible by n_heads ({self.n_heads}) - "
                f"e.g. d_model={self.n_heads * max(1, round(self.d_model / self.n_heads))}"
            )
        try:
            dropout = float(self.dropout)
        except (TypeError, ValueError):
            raise ValueError(f"TritNetConfig.dropout must be a number, got {self.dropout!r}") from None
        if not 0.0 <= dropout < 1.0:
            raise ValueError(f"TritNetConfig.dropout must be in [0, 1), got {dropout}")
        self.dropout = dropout

    @property
    def d_head(self) -> int:
        """Size of one attention head."""
        return self.d_model // self.n_heads

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "TritNetConfig":
        """Build a config from a dict (unknown keys are ignored) or copy another config."""
        if isinstance(data, TritNetConfig):
            data = data.to_dict()
        if not isinstance(data, dict):
            raise ValueError(f"expected a dict of TritNetConfig fields, got {type(data).__name__}")
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    @classmethod
    def tiny(cls, **overrides: Any) -> "TritNetConfig":
        """A toy-sized net (a few thousand trits) for CPU demos and tests."""
        base = {"d_model": 48, "n_layers": 2, "n_heads": 4, "d_ff": 128, "max_len": 64}
        base.update(overrides)
        return cls(**base)


def _as_config(config: Any) -> TritNetConfig:
    if config is None:
        return TritNetConfig()
    if isinstance(config, TritNetConfig):
        return config
    if isinstance(config, dict):
        return TritNetConfig.from_dict(config)
    raise TypeError(f"config must be a TritNetConfig or a dict, not {type(config).__name__}")


# =========================================================================== quantizers
# These helpers only touch tensor methods, so they can be defined without torch.
def weight_quant(w: "torch.Tensor", eps: float = 1e-5) -> "tuple[torch.Tensor, torch.Tensor]":
    """Absmean ternarization (BitNet b1.58): ``trits = round(w / mean|w|).clamp(-1, 1)``.

    Returns ``(trits, scale)``. ``trits`` has the dtype of ``w`` but only holds -1, 0 and
    +1; ``scale = mean|w|`` is a single number for the whole matrix, so the weight a
    layer really uses is ``trits * scale``.
    """
    scale = w.abs().mean().clamp(min=eps)
    trits = (w / scale).round().clamp(-1, 1)
    return trits, scale


def activation_quant(x: "torch.Tensor", bits: int = 8, eps: float = 1e-5) -> "torch.Tensor":
    """Per-token absmax quantization to ``bits`` bits (8 by default).

    Each token (each row of the last dimension) is scaled so its largest magnitude maps
    to 127, rounded to whole numbers in [-128, 127] and scaled back: the result is a float
    tensor that can take at most 256 different values per token.
    """
    qmax = 2 ** (int(bits) - 1) - 1
    scale = qmax / x.abs().amax(dim=-1, keepdim=True).clamp(min=eps)
    return (x * scale).round().clamp(-qmax - 1, qmax) / scale


def ste(x: "torch.Tensor", q: "torch.Tensor") -> "torch.Tensor":
    """Straight-through estimator: the *value* of ``q`` with the *gradient* of ``x``.

    ``(q - x).detach()`` is a constant for autograd, so ``x + (q - x).detach()`` equals
    ``q`` in the forward pass while its derivative with respect to ``x`` is 1: rounding
    becomes invisible to backpropagation and the full-precision ``x`` keeps learning.
    """
    return x + (q - x).detach()


# =========================================================================== network
# With torch the building blocks are real nn.Modules. Without it they become plain
# classes whose constructors raise a friendly ImportError, so `import tritmind.tritnet`
# always works and names like `BitLinear` always exist.
_Module: Any = nn.Module if TORCH_AVAILABLE else object
_Linear: Any = nn.Linear if TORCH_AVAILABLE else object


class RMSNorm(_Module):
    """Root-mean-square normalization: ``x / sqrt(mean(x**2) + eps) * gain``.

    LayerNorm without subtracting the mean. It puts every token on the same scale, which
    keeps a stack of layers stable and lets 8-bit activation quantization work, because
    no token is wildly bigger than the others. ``gain`` is learned (it starts at 1).
    """

    def __init__(self, dim: int, eps: float = 1e-6):
        _require_torch("RMSNorm")
        super().__init__()
        self.eps = float(eps)
        self.weight = nn.Parameter(torch.ones(int(dim)))

    def forward(self, x: "torch.Tensor") -> "torch.Tensor":
        x32 = x.float()
        normed = x32 * torch.rsqrt(x32.pow(2).mean(dim=-1, keepdim=True) + self.eps)
        return (normed * self.weight.float()).to(x.dtype)

    def extra_repr(self) -> str:
        return f"{self.weight.shape[0]}, eps={self.eps}"


class BitLinear(_Linear):
    """A linear layer with ternary weights - a drop-in replacement for ``nn.Linear``.

    Forward pass (the BitNet b1.58 recipe)::

        x   = RMSNorm(x)
        x_q = x + (activation_quant(x) - x).detach()        # 8-bit per token, STE
        w_q = W + (trits(W) * mean|W| - W).detach()          # ternary weights, STE
        y   = x_q @ w_q.T (+ bias)

    ``self.weight`` is the latent full-precision matrix the optimizer updates; the net
    itself only ever *uses* ``trits * scale``. See :meth:`ternary_weight`.
    """

    def __init__(self, in_features: int, out_features: int, bias: bool = False, *, act_bits: int = 8, eps: float = 1e-5):
        _require_torch("BitLinear")
        super().__init__(int(in_features), int(out_features), bias=bias)
        self.norm = RMSNorm(in_features)
        self.act_bits = int(act_bits)
        self.eps = float(eps)

    def forward(self, x: "torch.Tensor") -> "torch.Tensor":
        x = self.norm(x)
        with torch.no_grad():  # the quantizers themselves need no gradient (the STE supplies it)
            x_quant = activation_quant(x, self.act_bits, self.eps)
            trits, scale = weight_quant(self.weight, self.eps)
            w_quant = trits * scale
        x_q = ste(x, x_quant)
        w_q = ste(self.weight, w_quant)
        return F.linear(x_q, w_q, self.bias)

    def effective_weight(self) -> "torch.Tensor":
        """The weight matrix the forward pass really uses (``trits * scale``), detached."""
        with torch.no_grad():
            trits, scale = weight_quant(self.weight.detach().float(), self.eps)
            return trits * scale

    def ternary_weight(self) -> "tuple[torch.Tensor, float]":
        """``(trits, scale)``: an int8 tensor of -1/0/+1 (shape ``[out, in]``) and one float."""
        with torch.no_grad():
            trits, scale = weight_quant(self.weight.detach().float(), self.eps)
            return trits.to(torch.int8), float(scale)

    def extra_repr(self) -> str:
        return f"{super().extra_repr()}, weights=ternary(-1/0/+1), activations={self.act_bits}-bit"


class CausalSelfAttention(_Module):
    """Multi-head self-attention, written out by hand, with BitLinear q, k, v and o.

    Every token builds a *query* ("what am I looking for?"), a *key* ("what do I
    contain?") and a *value* ("what do I pass on?"). A token mixes the values of the
    tokens whose keys match its query best - but only tokens *before* it (causal), so the
    net can be trained to predict the next byte without peeking.
    """

    def __init__(self, config: TritNetConfig):
        _require_torch("CausalSelfAttention")
        super().__init__()
        d = config.d_model
        self.n_heads = config.n_heads
        self.d_head = config.d_head
        self.q = BitLinear(d, d)
        self.k = BitLinear(d, d)
        self.v = BitLinear(d, d)
        self.o = BitLinear(d, d)
        self.attn_drop = nn.Dropout(config.dropout)
        self.resid_drop = nn.Dropout(config.dropout)

    def forward(self, x: "torch.Tensor", key_mask: "torch.Tensor | None" = None) -> "torch.Tensor":
        b, t, d = x.shape
        h, dh = self.n_heads, self.d_head
        q = self.q(x).view(b, t, h, dh).transpose(1, 2)  # [b, h, t, dh]
        k = self.k(x).view(b, t, h, dh).transpose(1, 2)
        v = self.v(x).view(b, t, h, dh).transpose(1, 2)
        scores = (q @ k.transpose(-2, -1)) * (1.0 / math.sqrt(dh))  # [b, h, t, t]
        allowed = torch.ones(t, t, dtype=torch.bool, device=x.device).tril()  # causal: look back only
        if key_mask is not None:  # never attend to padding (but always to yourself, so no row is empty)
            eye = torch.eye(t, dtype=torch.bool, device=x.device)
            allowed = allowed & (key_mask.to(torch.bool)[:, None, None, :] | eye)
        scores = scores.masked_fill(~allowed, float("-inf"))
        attn = self.attn_drop(torch.softmax(scores.float(), dim=-1).to(v.dtype))
        y = (attn @ v).transpose(1, 2).contiguous().view(b, t, d)
        return self.resid_drop(self.o(y))


class FeedForward(_Module):
    """The per-token MLP: BitLinear up-projection, SiLU, BitLinear down-projection."""

    def __init__(self, config: TritNetConfig):
        _require_torch("FeedForward")
        super().__init__()
        self.up = BitLinear(config.d_model, config.d_ff)
        self.down = BitLinear(config.d_ff, config.d_model)
        self.drop = nn.Dropout(config.dropout)

    def forward(self, x: "torch.Tensor") -> "torch.Tensor":
        return self.drop(self.down(F.silu(self.up(x))))


class TritBlock(_Module):
    """One pre-norm transformer block: ``x + attn(norm(x))``, then ``x + mlp(norm(x))``."""

    def __init__(self, config: TritNetConfig):
        _require_torch("TritBlock")
        super().__init__()
        self.norm1 = RMSNorm(config.d_model)
        self.attn = CausalSelfAttention(config)
        self.norm2 = RMSNorm(config.d_model)
        self.mlp = FeedForward(config)

    def forward(self, x: "torch.Tensor", key_mask: "torch.Tensor | None" = None) -> "torch.Tensor":
        x = x + self.attn(self.norm1(x), key_mask)
        return x + self.mlp(self.norm2(x))


class TritNet(_Module):
    """A tiny GPT-style transformer whose linear layers are all :class:`BitLinear`.

    * token embedding + learned position embedding (full precision)
    * ``n_layers`` pre-norm blocks: causal self-attention (BitLinear q, k, v, o) and an MLP
      (BitLinear up / down with SiLU)
    * a final RMSNorm, then the **tied** LM head (the token embedding matrix reused to
      score the next byte)
    * ``risk_head``: ``Linear(d_model, 1)`` on the mean-pooled hidden state -> one "this
      code is buggy" logit per sequence

    ``ids`` are byte ids from :class:`ByteTokenizer`, shaped ``[batch, time]`` (a 1-D
    tensor is treated as a batch of one). ``mask`` is 1 for real tokens, 0 for padding.
    """

    def __init__(self, config: TritNetConfig | dict | None = None, *, seed: int | None = None):
        _require_torch("TritNet")
        super().__init__()
        cfg = _as_config(config)
        self.config = cfg
        self.tok_emb = nn.Embedding(cfg.vocab_size, cfg.d_model)
        self.pos_emb = nn.Embedding(cfg.max_len, cfg.d_model)
        self.drop = nn.Dropout(cfg.dropout)
        self.blocks = nn.ModuleList([TritBlock(cfg) for _ in range(cfg.n_layers)])
        self.norm = RMSNorm(cfg.d_model)
        self.risk_head = nn.Linear(cfg.d_model, 1)
        self.reset_parameters(seed)

    # ------------------------------------------------------------------ setup
    def reset_parameters(self, seed: int | None = None) -> None:
        """(Re)initialise all weights; with ``seed`` the result is reproducible (global RNG untouched)."""
        gen = torch.Generator().manual_seed(int(seed)) if seed is not None else None

        def normal_(tensor: "torch.Tensor", std: float) -> None:
            tensor.copy_(torch.randn(tuple(tensor.shape), generator=gen) * std)

        with torch.no_grad():
            for module in self.modules():
                if isinstance(module, BitLinear):
                    normal_(module.weight, INIT_STD)
                    if module.bias is not None:
                        module.bias.zero_()
                elif isinstance(module, nn.Embedding):
                    normal_(module.weight, INIT_STD)
                elif isinstance(module, RMSNorm):
                    module.weight.fill_(1.0)
            normal_(self.risk_head.weight, INIT_STD)
            self.risk_head.bias.zero_()

    def bitlinears(self) -> "list[tuple[str, BitLinear]]":
        """Every ternary layer as ``(name, module)``, in a fixed order."""
        return [(name, m) for name, m in self.named_modules() if isinstance(m, BitLinear)]

    def num_parameters(self, ternary_only: bool = False) -> int:
        if ternary_only:
            return sum(m.weight.numel() for _, m in self.bitlinears())
        return sum(p.numel() for p in self.parameters())

    # ------------------------------------------------------------------ checks
    @staticmethod
    def _is_one_d(ids: Any) -> bool:
        """True for a single sequence (1-D tensor / array / flat list), False for a batch."""
        if torch.is_tensor(ids) or hasattr(ids, "ndim"):  # tensors and numpy arrays
            return getattr(ids, "ndim", 1) == 1
        return not (isinstance(ids, (list, tuple)) and len(ids) > 0 and isinstance(ids[0], (list, tuple)))

    def _check_ids(self, ids: Any, check_length: bool = True) -> "torch.Tensor":
        device = self.tok_emb.weight.device
        if not torch.is_tensor(ids):
            if hasattr(ids, "tolist") and not isinstance(ids, (list, tuple)):
                ids = ids.tolist()  # numpy arrays -> (nested) lists
            ids = torch.tensor(_flatten_ids(ids) if self._is_one_d(ids) else ids, dtype=torch.long)
        ids = ids.to(device=device, dtype=torch.long)
        if ids.dim() == 1:
            ids = ids.unsqueeze(0)
        if ids.dim() != 2:
            raise ValueError(f"ids must be shaped [batch, time], got {tuple(ids.shape)}")
        if ids.shape[1] == 0:
            raise ValueError("TritNet needs at least one token (start with ByteTokenizer.BOS)")
        if check_length and ids.shape[1] > self.config.max_len:
            raise ValueError(f"{ids.shape[1]} tokens is longer than max_len={self.config.max_len}; crop or split the input first")
        lo, hi = int(ids.min()), int(ids.max())
        if lo < 0 or hi >= self.config.vocab_size:
            raise ValueError(f"token ids must be in 0..{self.config.vocab_size - 1}, got {lo}..{hi}")
        return ids

    @staticmethod
    def _check_mask(mask: Any, ids: "torch.Tensor") -> "torch.Tensor | None":
        if mask is None:
            return None
        if not torch.is_tensor(mask):
            mask = torch.tensor(mask)
        mask = mask.to(ids.device)
        if mask.dim() == 1:
            mask = mask.unsqueeze(0)
        if tuple(mask.shape) != tuple(ids.shape):
            raise ValueError(f"mask shape {tuple(mask.shape)} does not match ids shape {tuple(ids.shape)}")
        return mask

    # ------------------------------------------------------------------ passes
    def _encode(self, ids: Any, mask: Any = None) -> "tuple[torch.Tensor, torch.Tensor | None]":
        ids = self._check_ids(ids)
        mask = self._check_mask(mask, ids)
        positions = torch.arange(ids.shape[1], device=ids.device)
        x = self.drop(self.tok_emb(ids) + self.pos_emb(positions)[None])
        key_mask = None if mask is None or bool(mask.bool().all()) else mask
        for block in self.blocks:
            x = block(x, key_mask)
        return self.norm(x), mask

    def hidden(self, ids: Any, mask: Any = None) -> "torch.Tensor":
        """Final (normalized) hidden states, ``[batch, time, d_model]``."""
        return self._encode(ids, mask)[0]

    def lm_logits(self, hidden: "torch.Tensor") -> "torch.Tensor":
        """Tied LM head: score every byte by its similarity to the token embeddings."""
        return F.linear(hidden, self.tok_emb.weight)

    def pool_risk(self, hidden: "torch.Tensor", mask: Any = None) -> "torch.Tensor":
        """Risk logit per sequence from the mean of its (unpadded) hidden states, ``[batch]``."""
        if mask is None:
            pooled = hidden.mean(dim=1)
        else:
            if not torch.is_tensor(mask):
                mask = torch.tensor(mask)
            mask = mask.to(hidden.device)
            if mask.dim() == 1:
                mask = mask.unsqueeze(0)
            weights = mask.to(hidden.dtype).unsqueeze(-1)
            pooled = (hidden * weights).sum(dim=1) / weights.sum(dim=1).clamp(min=1.0)
        return self.risk_head(pooled).squeeze(-1)

    def forward(self, ids: Any, mask: Any = None) -> "torch.Tensor":
        """Next-byte logits, ``[batch, time, vocab_size]``."""
        return self.lm_logits(self.hidden(ids, mask))

    def risk_logit(self, ids: Any, mask: Any = None) -> "torch.Tensor":
        """"How buggy does this look?" as a raw logit per sequence (``sigmoid`` -> probability)."""
        hidden, mask = self._encode(ids, mask)
        return self.pool_risk(hidden, mask)

    def generate(
        self,
        ids: Any,
        max_new_tokens: int = 100,
        temperature: float = 0.8,
        top_k: int = 40,
        *,
        eos_id: int | None = None,
        suppress_ids: Iterable[int] | None = None,
        generator: "torch.Generator | None" = None,
    ) -> "torch.Tensor":
        """Sample a continuation of ``ids`` one byte at a time.

        ``temperature <= 0`` means greedy (always the likeliest byte); otherwise only the
        ``top_k`` likeliest bytes are candidates. Generation stops early once every row
        has produced ``eos_id``. ``suppress_ids`` are never sampled (e.g. BOS / PAD).
        The model only sees the last ``max_len`` tokens. Returns the whole prompt plus
        the new ids (1-D in, 1-D out).
        """
        one_d = self._is_one_d(ids)
        ids = self._check_ids(ids, check_length=False)
        banned = sorted({int(i) for i in (suppress_ids or ()) if 0 <= int(i) < self.config.vocab_size})
        finished = torch.zeros(ids.shape[0], dtype=torch.bool, device=ids.device)
        was_training = self.training
        self.eval()
        try:
            with torch.no_grad():
                for _ in range(max(0, int(max_new_tokens))):
                    logits = self(ids[:, -self.config.max_len :])[:, -1, :].float()
                    if banned:
                        logits[:, banned] = float("-inf")
                    if temperature is None or temperature <= 0:
                        nxt = logits.argmax(dim=-1)
                    else:
                        logits = logits / float(temperature)
                        if top_k and 0 < top_k < logits.shape[-1]:
                            kth = torch.topk(logits, int(top_k), dim=-1).values[:, -1:]
                            logits = logits.masked_fill(logits < kth, float("-inf"))
                        probs = torch.softmax(logits, dim=-1)
                        nxt = torch.multinomial(probs, 1, generator=generator).squeeze(-1)
                    if eos_id is not None:
                        nxt = torch.where(finished, torch.full_like(nxt, int(eos_id)), nxt)
                        finished = finished | nxt.eq(int(eos_id))
                    ids = torch.cat([ids, nxt[:, None]], dim=1)
                    if eos_id is not None and bool(finished.all()):
                        break
        finally:
            self.train(was_training)
        return ids[0] if one_d else ids

    def trit_preview(self, n: int = 60) -> dict:
        """The first ``n`` trits of every layer as '+0-' strings - TritNet's 'DNA'."""
        out = {}
        for name, module in self.bitlinears():
            trits, _ = module.ternary_weight()
            out[name] = to_symbols(trits.flatten()[: max(0, int(n))].tolist())
        return out


# =========================================================================== optimizer
class TinyAdamW:
    """The Adam optimizer with decoupled weight decay ("AdamW"), written out by hand.

    Plain gradient descent moves every weight by ``lr * gradient``. Adam keeps two running
    averages per weight: ``m``, the average gradient (*momentum*: which way have I been
    pushed lately?) and ``v``, the average squared gradient (how big and how noisy are the
    pushes?). The step is ``lr * m / sqrt(v)``: steady pushes give full steps, noisy ones
    careful small steps, and every weight moves about ``lr`` per step however large its
    gradients are. That evenness suits ternary nets: a latent weight drifts at a
    predictable speed until it crosses a rounding boundary and its trit flips.

    For every weight ``w`` with gradient ``g``, at its ``t``-th step::

        w = w * (1 - lr * weight_decay)                   # decoupled weight decay (the "W")
        m = b1 * m + (1 - b1) * g                         # average gradient
        v = b2 * v + (1 - b2) * g * g                     # average squared gradient
        w = w - lr * (m / (1 - b1**t)) / (sqrt(v / (1 - b2**t)) + eps)

    The ``1 - b**t`` terms undo the bias of starting ``m`` and ``v`` at zero. This is the same
    update rule as ``torch.optim.AdamW``; writing it here keeps TritNet from-scratch and
    skips the several-second start-up cost of the first ``torch.optim`` optimizer. Like
    torch optimizers it has ``param_groups[0]["lr"]`` (for schedules), ``zero_grad()`` and
    ``step()``.
    """

    def __init__(
        self,
        params: Iterable[Any],
        lr: float = 3e-3,
        betas: tuple[float, float] = (0.9, 0.95),
        eps: float = 1e-8,
        weight_decay: float = 0.0,
    ):
        _require_torch("TinyAdamW")
        self.params = [p for p in params if getattr(p, "requires_grad", False)]
        if not self.params:
            raise ValueError("TinyAdamW got no trainable parameters")
        b1, b2 = (float(b) for b in betas)
        if not (0.0 <= b1 < 1.0 and 0.0 <= b2 < 1.0):
            raise ValueError(f"betas must be in [0, 1), got {betas!r}")
        if not float(lr) >= 0.0:
            raise ValueError(f"learning rate must be >= 0, got {lr!r}")
        self.param_groups = [{"lr": float(lr)}]
        self.betas = (b1, b2)
        self.eps = float(eps)
        self.weight_decay = float(weight_decay)
        self.state = [{"step": 0, "m": torch.zeros_like(p), "v": torch.zeros_like(p)} for p in self.params]

    def zero_grad(self, set_to_none: bool = True) -> None:
        """Forget the gradients of the last backward pass (they would add up otherwise)."""
        for p in self.params:
            if set_to_none:
                p.grad = None
            elif p.grad is not None:
                p.grad.detach_()
                p.grad.zero_()

    def step(self) -> None:
        """Nudge every weight that has a gradient (weights without one are left alone)."""
        lr = float(self.param_groups[0]["lr"])
        b1, b2 = self.betas
        with torch.no_grad():
            for p, st in zip(self.params, self.state):
                g = p.grad
                if g is None:
                    continue
                if g.is_sparse:
                    raise RuntimeError("TinyAdamW does not support sparse gradients")
                st["step"] += 1
                t = st["step"]
                if self.weight_decay:
                    p.mul_(1.0 - lr * self.weight_decay)
                m, v = st["m"], st["v"]
                m.mul_(b1).add_(g, alpha=1.0 - b1)
                v.mul_(b2).addcmul_(g, g, value=1.0 - b2)
                denom = (v / (1.0 - b2**t)).sqrt_().add_(self.eps)
                p.addcdiv_(m, denom, value=-lr / (1.0 - b1**t))


# =========================================================================== statistics
def _as_model(obj: Any) -> Any:
    """Accept a TritNet or anything holding one in ``.model`` (e.g. a GutInstinct)."""
    if isinstance(obj, GutInstinct):
        return obj.model
    return obj


def _bitlinear_modules(model: Any) -> "list[tuple[str, BitLinear]]":
    if model is None or not hasattr(model, "named_modules"):
        return []
    return [(name, m) for name, m in model.named_modules() if isinstance(m, BitLinear)]


def ternary_stats(model: Any) -> dict:
    """How the ternary weights of ``model`` (a TritNet or GutInstinct) are spread.

    Returns ``{"weights": n, "neg": frac, "zero": frac, "pos": frac,
    "bits_per_weight": 1.58, "packed_bytes": n, ...}`` plus ``layers``, ``fp32_bytes``
    (the size as ordinary floats) and ``compression`` (fp32 size / packed size).
    """
    stats = {
        "weights": 0,
        "neg": 0.0,
        "zero": 0.0,
        "pos": 0.0,
        "bits_per_weight": BITS_PER_WEIGHT,
        "packed_bytes": 0,
        "layers": 0,
        "fp32_bytes": 0,
        "compression": 0.0,
    }
    if not TORCH_AVAILABLE:
        return stats
    neg = pos = 0
    for _, module in _bitlinear_modules(_as_model(model)):
        trits, _ = module.ternary_weight()
        count = int(trits.numel())
        neg += int((trits == -1).sum())
        pos += int((trits == 1).sum())
        stats["weights"] += count
        stats["packed_bytes"] += (count + TRITS_PER_BYTE - 1) // TRITS_PER_BYTE
        stats["layers"] += 1
    n = stats["weights"]
    if n:
        stats.update(
            neg=neg / n,
            zero=(n - neg - pos) / n,
            pos=pos / n,
            fp32_bytes=4 * n,
            compression=round(4 * n / max(1, stats["packed_bytes"]), 2),
        )
    return stats


def risk_to_trit(risk: float, low: float = 0.3, high: float = 0.7) -> int:
    """A risk probability as a trit: +1 smells buggy (> high), -1 looks fine (< low), else 0."""
    if risk > high:
        return 1
    if risk < low:
        return -1
    return 0


# =========================================================================== small helpers
def _normalize_code(text: Any) -> str:
    """Code in a canonical form: '\\n' line ends, no trailing spaces, no blank edges."""
    if text is None:
        return ""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", errors="replace")
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip("\n")


def _coerce_label(label: Any) -> int | None:
    """1 = buggy, 0 = ok. Accepts bools, numbers (>= 0.5 -> 1), and words like 'buggy' / 'ok'."""
    if hasattr(label, "item") and not isinstance(label, (str, bytes)):
        try:
            label = label.item()
        except Exception:
            return None
    if isinstance(label, bool):
        return int(label)
    if isinstance(label, (int, float)):
        if isinstance(label, float) and math.isnan(label):
            return None
        return 1 if label >= 0.5 else 0
    if isinstance(label, str):
        word = label.strip().lower()
        if word in ("buggy", "bug", "bad", "risky", "fail", "failed", "error", "true", "yes"):
            return 1
        if word in ("ok", "okay", "good", "fine", "clean", "safe", "pass", "passed", "false", "no"):
            return 0
        try:
            return 1 if float(word) >= 0.5 else 0
        except ValueError:
            return None
    return None


def _clean_examples(examples: Any) -> list[tuple[str, int]]:
    """Keep the usable ``(code, label)`` pairs; skip anything malformed (never raises)."""
    out: list[tuple[str, int]] = []
    if examples is None:
        return out
    try:
        items = list(examples)
    except TypeError:
        return out
    for ex in items:
        try:
            if isinstance(ex, dict):
                code = ex.get("code", ex.get("text"))
                label = ex.get("label", ex.get("buggy"))
            else:
                code, label = ex[0], ex[1]
        except Exception:
            continue
        if not isinstance(code, (str, bytes, bytearray)):
            continue
        text = _normalize_code(code)
        lab = _coerce_label(label)
        if text.strip() and lab is not None:
            out.append((text, lab))
    return out


def _as_int(value: Any, default: int, minimum: int = 1) -> int:
    """``value`` as a whole number >= ``minimum`` (``default`` when it is not a number at all)."""
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        number = int(default)
    return max(int(minimum), number)


def _stable_sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def _lr_factor(step: int, total: int, floor: float = 0.1) -> float:
    """Learning-rate multiplier: short linear warm-up, then cosine decay to ``floor``."""
    total = max(1, int(total))
    warmup = max(1, min(30, total // 20))
    if step < warmup:
        return (step + 1) / warmup
    progress = min(1.0, (step - warmup) / max(1, total - warmup))
    return floor + (1.0 - floor) * 0.5 * (1.0 + math.cos(math.pi * progress))


def _set_lr(optimizer: Any, lr: float) -> None:
    for group in optimizer.param_groups:
        group["lr"] = lr


def _pad(seqs: Sequence[Sequence[int]], pad_id: int, device: Any) -> "tuple[torch.Tensor, torch.Tensor]":
    """Right-pad id lists into ``(ids, mask)`` tensors of shape ``[batch, longest]``."""
    width = max(1, max((len(s) for s in seqs), default=1))
    ids = torch.full((len(seqs), width), int(pad_id), dtype=torch.long)
    mask = torch.zeros((len(seqs), width), dtype=torch.long)
    for i, seq in enumerate(seqs):
        if seq:
            ids[i, : len(seq)] = torch.tensor(list(seq), dtype=torch.long)
            mask[i, : len(seq)] = 1
    return ids.to(device), mask.to(device)


def _lm_loss(logits: "torch.Tensor", ids: "torch.Tensor", pad_id: int = ByteTokenizer.PAD) -> "torch.Tensor | None":
    """Next-byte cross-entropy for a padded batch (``None`` if there is nothing to predict)."""
    if ids.shape[1] < 2:
        return None
    target = ids[:, 1:]
    if not bool((target != pad_id).any()):
        return None
    return F.cross_entropy(logits[:, :-1].reshape(-1, logits.shape[-1]).float(), target.reshape(-1), ignore_index=pad_id)


def _pick_device(device: Any, log: LogFn) -> "torch.device":
    if device is None or device == "auto":
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")
    try:
        dev = torch.device(device)
    except Exception:
        log("gut", f"unknown device {device!r} - using the CPU", "warn")
        return torch.device("cpu")
    if dev.type == "cuda" and not torch.cuda.is_available():
        log("gut", "no CUDA GPU found - TritNet will run on the CPU", "warn")
        return torch.device("cpu")
    if dev.type == "mps":
        mps = getattr(torch.backends, "mps", None)
        if mps is None or not mps.is_available():
            log("gut", "Apple MPS is not available - TritNet will run on the CPU", "warn")
            return torch.device("cpu")
    return dev


# =========================================================================== the gut
class GutInstinct:
    """TritMind's gut feeling: a :class:`TritNet` that learns which code "smells" buggy.

    * :meth:`train_on_examples` - learn from ``(code, 1 = buggy / 0 = ok)`` pairs (for
      example :func:`examples_from_memory`: the bad and good snippets of past lessons);
    * :meth:`predict_risk` - a probability in [0, 1] that new code is buggy, or ``None``
      while untrained / without torch (callers simply skip the gut then);
    * :meth:`train_lm` / :meth:`generate` - the same net as a tiny byte-level language
      model (e.g. trained on :func:`stdlib_corpus`);
    * :meth:`save` / :meth:`load` - ``data_dir/tritnet.pt``, loaded automatically on start;
    * :meth:`export_ternary` - every ternary layer packed 5 trits per byte.

    Code longer than the context (``max_len`` bytes) is read in overlapping windows; the
    risk of the whole is the risk of its most suspicious window (one bad spot is enough
    to make the gut nervous), and training uses the same rule.

    Attributes: ``available`` (torch importable), ``is_trained`` (risk head trained at
    least once), ``model``, ``config``, ``device``, ``lm_steps``, ``accuracy``.
    """

    FILENAME = "tritnet.pt"
    EXPORT_FILENAME = "tritnet.trit"
    TRAIN_WINDOWS = 4  # windows per example per epoch while training (keeps CPU training quick)
    PREDICT_WINDOWS = 16  # windows looked at when judging one piece of code

    def __init__(
        self,
        data_dir: str | None = None,
        config: TritNetConfig | dict | None = None,
        device: str | None = None,
        log: LogFn | None = None,
        *,
        seed: int | None = 0,
        autoload: bool = True,
    ):
        self.log = ensure_log(log)
        self.data_dir = data_dir
        self.config = _as_config(config)
        if self.config.vocab_size < ByteTokenizer.vocab_size:
            raise ValueError(f"vocab_size must be at least {ByteTokenizer.vocab_size} for the byte tokenizer")
        self.tokenizer = ByteTokenizer()
        self.seed = None if seed is None else int(seed)
        self.available = bool(TORCH_AVAILABLE and torch is not None)
        self.is_trained = False
        self.lm_steps = 0
        self.risk_runs = 0
        self.accuracy: float | None = None
        self.model: Any = None
        self.device: Any = None
        self._lock = threading.RLock()
        self._said: set = set()
        self._synced: tuple | None = None  # stamp of the checkpoint the model currently equals
        if not self.available:
            self._hint_once("torch", TORCH_HINT)
            return
        self.device = _pick_device(device, self.log)
        self.model = TritNet(self.config, seed=self.seed).to(self.device)
        if autoload and self.path and os.path.exists(self.path):
            self._autoload(explicit_config=config is not None)

    # ------------------------------------------------------------------ basics
    @property
    def path(self) -> str | None:
        """Where :meth:`save` writes the checkpoint (``None`` without a data_dir)."""
        return os.path.join(self.data_dir, self.FILENAME) if self.data_dir else None

    def __repr__(self) -> str:
        if not self.available or self.model is None:
            return "GutInstinct(available=False)"
        return (
            f"GutInstinct(trained={self.is_trained}, device={self.device}, "
            f"ternary_weights={self.model.num_parameters(ternary_only=True):,})"
        )

    def _hint_once(self, key: str, text: str, kind: str = "warn") -> None:
        if key not in self._said:
            self._said.add(key)
            self.log("gut", text, kind)

    def _ready(self) -> bool:
        if self.available and self.model is not None and TORCH_AVAILABLE:
            return True
        self._hint_once("torch", TORCH_HINT)
        return False

    def _optimizer(self, lr: float) -> TinyAdamW:
        return TinyAdamW(self.model.parameters(), lr=lr, betas=(0.9, 0.95), weight_decay=0.0)

    def _run_seed(self, seed: int | None, runs: int) -> int | None:
        """Seed for one training call: the caller's, else ``self.seed`` shifted by how much
        training already happened (reproducible, yet each call sees a fresh data order)."""
        if seed is not None:
            return int(seed)
        return None if self.seed is None else self.seed + int(runs)

    def _checkpoint_stamp(self) -> tuple | None:
        """(path, modification time, size) of the checkpoint file, or None if there is none."""
        try:
            st = os.stat(self.path)  # type: ignore[arg-type]
        except (OSError, TypeError, ValueError):
            return None
        return (os.path.abspath(self.path), st.st_mtime_ns, st.st_size)  # type: ignore[arg-type]

    def _windows(self, text: str, max_windows: int) -> list[list[int]]:
        """Split normalized code into BOS-prefixed byte windows that fit the context."""
        data = list(text.encode("utf-8", errors="replace"))
        width = max(1, self.config.max_len - 1)
        if len(data) <= width:
            return [[ByteTokenizer.BOS] + data]
        stride = max(1, (width * 3) // 4)  # windows overlap by a quarter
        last = len(data) - width
        starts = list(range(0, last + 1, stride))
        if starts[-1] != last:
            starts.append(last)  # always cover the tail
        if len(starts) > max_windows:  # too long: spread the windows evenly over the code
            if max_windows <= 1:
                starts = [0]
            else:
                starts = sorted({starts[round(i * (len(starts) - 1) / (max_windows - 1))] for i in range(max_windows)})
        return [[ByteTokenizer.BOS] + data[s : s + width] for s in starts]

    def _max_risk_logits(self, groups: Sequence[Sequence[Sequence[int]]], chunk: int = 64) -> list[float]:
        """For each group of windows, the largest risk logit (no gradients, eval mode)."""
        flat: list[Sequence[int]] = []
        owner: list[int] = []
        for gi, windows in enumerate(groups):
            for window in windows:
                flat.append(window)
                owner.append(gi)
        best = [float("-inf")] * len(groups)
        model = self.model
        was_training = model.training
        model.eval()
        try:
            with torch.no_grad():
                for start in range(0, len(flat), chunk):
                    ids, mask = _pad(flat[start : start + chunk], ByteTokenizer.PAD, self.device)
                    for j, value in enumerate(model.risk_logit(ids, mask).float().cpu().tolist()):
                        g = owner[start + j]
                        if value > best[g]:
                            best[g] = value
        finally:
            model.train(was_training)
        return best

    # ------------------------------------------------------------------ the gut feeling
    def predict_risk(self, code: str) -> float | None:
        """Probability (0..1) that ``code`` is buggy, judged by its most suspicious window.

        Returns ``None`` (no opinion) without torch, before the first
        :meth:`train_on_examples`, for empty code, or if anything goes wrong - it never raises.
        """
        if not self._ready():
            return None
        if not self.is_trained:
            self._hint_once(
                "untrained",
                "my gut has no training yet - train_on_examples() (or TritMind.sleep()) teaches it; no gut feeling for now",
                "gut",
            )
            return None
        try:
            text = _normalize_code(code)
            if not text.strip():
                return None
            with self._lock:
                logit = self._max_risk_logits([self._windows(text, self.PREDICT_WINDOWS)])[0]
            risk = _stable_sigmoid(logit)
            self.log("gut", f"gut feeling: {risk:.0%} risk - {_RISK_WORDS[risk_to_trit(risk)]}", "gut")
            return risk
        except Exception as exc:
            self.log("gut", f"could not read my gut feeling ({type(exc).__name__}: {exc})", "warn")
            return None

    def risk_trit(self, code: str) -> int | None:
        """The gut feeling as a trit: +1 smells buggy, 0 not sure, -1 looks fine (None = no opinion)."""
        risk = self.predict_risk(code)
        return None if risk is None else risk_to_trit(risk)

    def train_on_examples(
        self,
        examples: Iterable[tuple[str, int]],
        epochs: int = 30,
        lr: float = 3e-3,
        batch_size: int = 16,
        *,
        lm_weight: float = 0.2,
        seed: int | None = None,
    ) -> dict:
        """Teach the gut which code is buggy (label 1) and which is fine (label 0).

        The whole net learns (not only the risk head). ``lm_weight`` adds a little
        next-byte prediction on the same code so the language side is not forgotten
        (0 turns that off). Buggy and ok examples are weighted equally even when one
        kind is rarer. Malformed examples are skipped; both kinds are required.
        ``seed`` fixes the shuffling (by default it follows the GutInstinct's own seed,
        so runs are reproducible).

        Returns ``{"loss": [mean risk loss per epoch], "accuracy": training accuracy,
        "examples", "buggy", "ok", "epochs", "seconds"}`` (+ ``"lm_loss"``, or ``"error"``).
        """
        result: dict = {"loss": [], "accuracy": 0.0, "examples": 0, "buggy": 0, "ok": 0, "epochs": 0, "seconds": 0.0}
        if not self._ready():
            result["error"] = TORCH_HINT
            return result
        data = _clean_examples(examples)
        n_pos = sum(label for _, label in data)
        n_neg = len(data) - n_pos
        result.update(examples=len(data), buggy=n_pos, ok=n_neg)
        if not n_pos or not n_neg:
            why = "no usable (code, label) examples" if not data else f"only {'buggy' if n_pos else 'ok'} examples"
            msg = f"can't train my gut: {why} - I need both buggy (1) and ok (0) code to compare"
            self.log("gut", msg, "warn")
            result["error"] = msg
            return result
        t0 = time.time()
        try:
            with self._lock:
                self._synced = None  # the weights are about to change
                result.update(
                    self._fit_risk(data, _as_int(epochs, 30), float(lr), _as_int(batch_size, 16), max(0.0, float(lm_weight)), seed)
                )
        except Exception as exc:
            msg = f"gut training stopped: {type(exc).__name__}: {exc}"
            self.log("gut", msg, "error")
            result["error"] = msg
        result["seconds"] = round(time.time() - t0, 3)
        return result

    def _fit_risk(self, data: list[tuple[str, int]], epochs: int, lr: float, batch_size: int, lm_weight: float, seed: int | None) -> dict:
        model = self.model
        rng = random.Random(self._run_seed(seed, self.risk_runs))
        windows = [self._windows(code, self.PREDICT_WINDOWS) for code, _ in data]
        labels = [float(label) for _, label in data]
        n = len(data)
        n_pos = int(sum(labels))
        n_neg = n - n_pos
        pos_weight = torch.tensor([min(10.0, max(0.1, n_neg / n_pos))], device=self.device)  # balance the classes
        total_steps = epochs * math.ceil(n / batch_size)
        opt = self._optimizer(lr)
        log_every = max(1, epochs // 5)
        self.log("gut", f"training my gut on {n} examples ({n_pos} buggy / {n_neg} ok) for {epochs} epochs", "gut")
        losses: list[float] = []
        lm_losses: list[float] = []
        step = 0
        model.train()
        for epoch in range(epochs):
            order = list(range(n))
            rng.shuffle(order)
            risk_sum = lm_sum = 0.0
            batches = 0
            for start in range(0, n, batch_size):
                idx = order[start : start + batch_size]
                flat: list[list[int]] = []
                spans: list[tuple[int, int]] = []
                for i in idx:
                    ws = windows[i]
                    if len(ws) > self.TRAIN_WINDOWS:
                        ws = rng.sample(ws, self.TRAIN_WINDOWS)
                    spans.append((len(flat), len(flat) + len(ws)))
                    flat.extend(ws)
                ids, mask = _pad(flat, ByteTokenizer.PAD, self.device)
                hidden, _ = model._encode(ids, mask)
                window_logits = model.pool_risk(hidden, mask)
                logits = torch.stack([window_logits[a:b].max() for a, b in spans])  # most suspicious window
                target = torch.tensor([labels[i] for i in idx], device=self.device)
                risk_loss = F.binary_cross_entropy_with_logits(logits, target, pos_weight=pos_weight)
                loss = risk_loss
                if lm_weight > 0:
                    lm_loss = _lm_loss(model.lm_logits(hidden), ids)
                    if lm_loss is not None:
                        loss = loss + lm_weight * lm_loss
                        lm_sum += float(lm_loss.detach())
                _set_lr(opt, lr * _lr_factor(step, total_steps))
                opt.zero_grad(set_to_none=True)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                opt.step()
                step += 1
                risk_sum += float(risk_loss.detach())
                batches += 1
            losses.append(risk_sum / batches)
            if lm_weight > 0:
                lm_losses.append(lm_sum / batches)
            if (epoch + 1) % log_every == 0 or epoch + 1 == epochs:
                self.log("gut", f"epoch {epoch + 1}/{epochs}: risk loss {losses[-1]:.3f}", "gut")
        best = self._max_risk_logits(windows)
        correct = sum(1 for logit, label in zip(best, labels) if (logit > 0) == (label > 0.5))
        accuracy = correct / n
        self.is_trained = True
        self.risk_runs += 1
        self.accuracy = accuracy
        self.log(
            "gut",
            f"my gut learned from {n} examples: {accuracy:.0%} right (risk loss {losses[0]:.3f} -> {losses[-1]:.3f})",
            "learn",
        )
        out: dict = {"loss": losses, "accuracy": accuracy, "epochs": epochs}
        if lm_losses:
            out["lm_loss"] = lm_losses
        return out

    # ------------------------------------------------------------------ language model
    def train_lm(
        self,
        texts: Iterable[str] | str,
        steps: int = 300,
        lr: float = 3e-3,
        batch_size: int = 16,
        seq_len: int = 128,
        *,
        seed: int | None = None,
    ) -> dict:
        """Next-byte language modelling on ``texts`` (each wrapped in BOS ... EOS).

        Every step trains on ``batch_size`` random slices of ``seq_len`` bytes (``seed``
        fixes which slices; by default it follows the GutInstinct's own seed). Returns
        ``{"loss": [loss per step], "steps", "tokens", "seconds", "final_loss",
        "bits_per_byte"}`` - bits per byte is how many bits the net needs, on average, to
        encode the next byte (8 = clueless, lower = it learned the patterns).
        """
        result: dict = {"loss": [], "steps": 0, "tokens": 0, "seconds": 0.0}
        if not self._ready():
            result["error"] = TORCH_HINT
            return result
        if isinstance(texts, (str, bytes, bytearray)):
            texts = [texts]  # type: ignore[list-item]
        stream: list[int] = []
        try:
            for text in texts or []:
                if isinstance(text, (bytes, bytearray)):
                    text = bytes(text).decode("utf-8", errors="replace")
                if isinstance(text, str) and text.strip():
                    stream.extend(self.tokenizer.encode(text.replace("\r\n", "\n"), add_bos=True, add_eos=True))
        except TypeError:
            pass
        result["tokens"] = len(stream)
        if len(stream) < 3:
            msg = "can't train the language model: no text given"
            self.log("gut", msg, "warn")
            result["error"] = msg
            return result
        steps = _as_int(steps, 0, minimum=0)
        if steps == 0:
            return result
        t0 = time.time()
        try:
            with self._lock:
                self._synced = None  # the weights are about to change
                result.update(
                    self._fit_lm(stream, steps, float(lr), _as_int(batch_size, 16), _as_int(seq_len, 128), seed)
                )
        except Exception as exc:
            msg = f"language-model training stopped: {type(exc).__name__}: {exc}"
            self.log("gut", msg, "error")
            result["error"] = msg
        result["seconds"] = round(time.time() - t0, 3)
        return result

    def _fit_lm(self, stream: list[int], steps: int, lr: float, batch_size: int, seq_len: int, seed: int | None) -> dict:
        model = self.model
        data = torch.tensor(stream, dtype=torch.long)
        n = int(data.numel())
        length = max(1, min(seq_len, self.config.max_len, n - 1))
        use_seed = self._run_seed(seed, self.lm_steps)
        gen = torch.Generator().manual_seed(int(use_seed) if use_seed is not None else random.randrange(2**31))
        offsets = torch.arange(length + 1)
        opt = self._optimizer(lr)
        log_every = max(1, steps // 5)
        self.log("gut", f"reading {n:,} bytes of text to learn what code looks like ({steps} steps)", "gut")
        losses: list[float] = []
        model.train()
        for step in range(steps):
            starts = torch.randint(0, n - length, (batch_size,), generator=gen)
            chunk = data[starts[:, None] + offsets[None, :]].to(self.device)
            inputs, targets = chunk[:, :-1], chunk[:, 1:]
            logits = model(inputs)
            loss = F.cross_entropy(
                logits.reshape(-1, logits.shape[-1]).float(), targets.reshape(-1), ignore_index=ByteTokenizer.PAD
            )
            _set_lr(opt, lr * _lr_factor(step, steps))
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            losses.append(float(loss.detach()))
            if (step + 1) % log_every == 0 or step + 1 == steps:
                recent = losses[-log_every:]
                avg = sum(recent) / len(recent)
                self.log("gut", f"LM step {step + 1}/{steps}: loss {avg:.3f} ({avg / math.log(2):.2f} bits per byte)", "gut")
        self.lm_steps += steps
        tail = losses[-10:]
        final = sum(tail) / len(tail)
        return {"loss": losses, "steps": steps, "seq_len": length, "final_loss": final, "bits_per_byte": final / math.log(2)}

    def generate(self, prompt: str, max_new_tokens: int = 200, temperature: float = 0.8, *, top_k: int = 40, seed: int | None = None) -> str:
        """Continue ``prompt`` with the byte-level language model; returns only the new text.

        ``temperature`` 0 = always the likeliest byte; higher = more adventurous. Returns
        ``""`` without torch or on error. Train with :meth:`train_lm` first, or the output
        is random bytes.
        """
        if not self._ready():
            return ""
        try:
            if isinstance(prompt, (bytes, bytearray)):
                prompt = bytes(prompt).decode("utf-8", errors="replace")
            text = ("" if prompt is None else str(prompt)).replace("\r\n", "\n")
            ids = self.tokenizer.encode(text, add_bos=True)[-self.config.max_len :]
            if self.lm_steps == 0:
                self._hint_once("lm", "my language side has not read anything yet - train_lm(stdlib_corpus()) teaches it what Python looks like", "gut")
            gen = torch.Generator(device=self.device).manual_seed(int(seed)) if seed is not None else None
            with self._lock:
                out = self.model.generate(
                    torch.tensor([ids], dtype=torch.long, device=self.device),
                    max_new_tokens=max(0, int(max_new_tokens)),
                    temperature=float(temperature),
                    top_k=int(top_k or 0),
                    eos_id=ByteTokenizer.EOS,
                    suppress_ids=(ByteTokenizer.BOS, ByteTokenizer.PAD),
                    generator=gen,
                )
            return self.tokenizer.decode(out[0, len(ids) :])
        except Exception as exc:
            self.log("gut", f"could not generate text ({type(exc).__name__}: {exc})", "warn")
            return ""

    # ------------------------------------------------------------------ persistence
    def save(self) -> str | None:
        """Write ``data_dir/tritnet.pt`` (weights + config + training state); returns the path."""
        if not self._ready():
            return None
        if not self.path:
            self._hint_once("nodir", "I can't save my gut instinct without a data_dir (GutInstinct(data_dir=...))", "warn")
            return None
        try:
            with self._lock:
                os.makedirs(self.data_dir, exist_ok=True)
                payload = {
                    "format": "tritnet",
                    "version": 1,
                    "config": self.config.to_dict(),
                    "state": {k: v.detach().cpu() for k, v in self.model.state_dict().items()},
                    "is_trained": bool(self.is_trained),
                    "lm_steps": int(self.lm_steps),
                    "risk_runs": int(self.risk_runs),
                    "accuracy": None if self.accuracy is None else float(self.accuracy),
                    "saved": time.time(),
                }
                tmp = f"{self.path}.tmp"
                torch.save(payload, tmp)
                os.replace(tmp, self.path)
                self._synced = self._checkpoint_stamp()
            self.log("gut", f"saved my gut instinct to {self.path}", "memory")
            return self.path
        except Exception as exc:
            self.log("gut", f"could not save my gut instinct ({type(exc).__name__}: {exc})", "warn")
            return None

    def load(self, *, force: bool = False) -> bool:
        """Load ``data_dir/tritnet.pt`` (its saved config wins). False if missing or unreadable.

        If the net already equals that file (it was just loaded or saved and not trained
        since) there is nothing to do and this simply returns True; ``force=True`` re-reads
        the file anyway (e.g. after changing ``model`` weights by hand).
        """
        if not self._ready() or not self.path or not os.path.exists(self.path):
            return False
        stamp = self._checkpoint_stamp()
        if not force and stamp is not None and stamp == self._synced:
            return True
        payload = self._read_checkpoint(self.path)
        return payload is not None and self._apply_checkpoint(payload, stamp)

    def _read_checkpoint(self, path: str) -> dict | None:
        try:
            try:
                # weights_only=True: only tensors and plain data are unpickled, never code.
                payload = torch.load(path, map_location="cpu", weights_only=True)
            except TypeError:  # PyTorch < 1.13 has no weights_only (and this is our own file)
                payload = torch.load(path, map_location="cpu")
            if not isinstance(payload, dict) or "state" not in payload or "config" not in payload:
                raise ValueError("not a TritNet checkpoint")
            return payload
        except Exception as exc:
            self.log("gut", f"could not read my saved gut instinct {path} ({type(exc).__name__}: {exc}) - starting fresh", "warn")
            return None

    def _apply_checkpoint(self, payload: dict, stamp: tuple | None = None) -> bool:
        try:
            config = TritNetConfig.from_dict(payload["config"])
            model = TritNet(config, seed=0)  # seeded: building it must not disturb the global RNG
            model.load_state_dict(payload["state"], strict=True)
            model.to(self.device)
        except Exception as exc:
            self.log("gut", f"my saved gut instinct does not fit ({type(exc).__name__}: {exc}) - starting fresh", "warn")
            return False
        with self._lock:
            self.config = config
            self.model = model
            self.is_trained = bool(payload.get("is_trained", False))
            self.lm_steps = int(payload.get("lm_steps", 0) or 0)
            self.risk_runs = int(payload.get("risk_runs", 0) or 0)
            acc = payload.get("accuracy")
            self.accuracy = None if acc is None else float(acc)
            self._synced = stamp
        self.log("gut", f"loaded my gut instinct ({'trained' if self.is_trained else 'untrained'}) from {self.path}", "memory")
        return True

    def _autoload(self, explicit_config: bool) -> None:
        stamp = self._checkpoint_stamp()
        payload = self._read_checkpoint(self.path)  # type: ignore[arg-type]
        if payload is None:
            return
        if explicit_config:
            try:
                same = TritNetConfig.from_dict(payload["config"]).to_dict() == self.config.to_dict()
            except Exception:
                same = False
            if not same:
                self.log("gut", "found a saved gut with a different shape - starting fresh (call load() to use the saved one)", "warn")
                return
        self._apply_checkpoint(payload, stamp)

    def export_ternary(self, path: str | None = None) -> int:
        """Pack every BitLinear's trits (5 per byte, with ``trits.pack_trits``) plus scales,
        shapes and the full-precision rest into one file; returns the bytes written (0 on failure).

        ``path`` defaults to ``data_dir/tritnet.trit``. Read it back with
        :func:`read_ternary_file` (no torch needed) or :func:`model_from_ternary_file`.
        """
        if not self._ready():
            return 0
        if not path:
            if not self.data_dir:
                self.log("gut", "export_ternary needs a path (or a data_dir)", "warn")
                return 0
            path = os.path.join(self.data_dir, self.EXPORT_FILENAME)
        try:
            with self._lock:
                written = export_ternary_model(
                    self.model, path, meta={"is_trained": bool(self.is_trained), "lm_steps": int(self.lm_steps)}
                )
                stats = ternary_stats(self.model)
            self.log(
                "gut",
                f"exported {stats['weights']:,} trits ({stats['packed_bytes']:,} bytes packed, "
                f"{stats['compression']}x smaller than float32) to {path} - {written:,} bytes in total",
                "memory",
            )
            return written
        except Exception as exc:
            self.log("gut", f"could not export my trits ({type(exc).__name__}: {exc})", "warn")
            return 0

    # ------------------------------------------------------------------ reporting
    def stats(self) -> dict:
        """Everything worth showing about the gut (works with and without torch)."""
        info: dict = {
            "available": bool(self.available),
            "is_trained": bool(self.is_trained),
            "lm_steps": int(self.lm_steps),
            "risk_runs": int(self.risk_runs),
            "accuracy": self.accuracy,
            "config": self.config.to_dict(),
            "path": self.path,
            "saved": bool(self.path and os.path.exists(self.path)),
        }
        if not self._ready():
            info["hint"] = TORCH_HINT
            return info
        with self._lock:
            info.update(
                device=str(self.device),
                parameters=self.model.num_parameters(),
                ternary=ternary_stats(self.model),
            )
        return info

    def describe(self) -> str:
        """One friendly line, e.g. for TritMind.status()."""
        if not self._ready():
            return "TritNet gut: off (needs PyTorch - pip install torch)"
        s = ternary_stats(self.model)
        trained = f"trained ({self.accuracy:.0%} right on its examples)" if self.is_trained and self.accuracy is not None else (
            "trained" if self.is_trained else "untrained"
        )
        return (
            f"TritNet gut: {s['weights']:,} ternary weights ({s['neg']:.0%} -1 / {s['zero']:.0%} 0 / {s['pos']:.0%} +1, "
            f"{s['packed_bytes']:,} bytes packed), {trained}, {self.lm_steps:,} LM steps, on {self.device}"
        )


# =========================================================================== training data
_STDLIB_SKIP_DIRS = {
    "test",
    "tests",
    "idle_test",
    "site-packages",
    "dist-packages",
    "__pycache__",
    "pydoc_data",
    "encodings",
    "ensurepip",
    "turtledemo",
    "lib2to3",
    "venv",
}
_FALLBACK_MODULES = (
    "textwrap", "string", "random", "heapq", "bisect", "fractions", "statistics", "functools", "dataclasses",
    "shlex", "difflib", "calendar", "csv", "base64", "pprint", "queue", "contextlib", "copy", "enum", "glob",
    "fnmatch", "ipaddress", "operator", "argparse", "json.decoder", "json.encoder", "html.parser", "tokenize",
)


def _stdlib_files() -> list[str]:
    roots: list[str] = []
    try:
        roots.append(sysconfig.get_paths()["stdlib"])
    except Exception:
        pass
    roots.append(os.path.dirname(os.__file__))
    seen: set = set()
    out: list[str] = []
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        real = os.path.realpath(root)
        if real in seen:
            continue
        seen.add(real)
        for dirpath, dirnames, filenames in os.walk(real):
            dirnames[:] = sorted(
                d for d in dirnames if d not in _STDLIB_SKIP_DIRS and not d.startswith((".", "test"))
            )
            for name in sorted(filenames):
                if name.endswith(".py") and not name.startswith("test"):
                    out.append(os.path.join(dirpath, name))
    return out


def _stdlib_sources_via_import(max_files: int, max_chars: int, per_file: int) -> list[str]:
    """Fallback for zipped / frozen standard libraries: ask the import system for sources."""
    import importlib.util

    texts: list[str] = []
    total = 0
    for name in _FALLBACK_MODULES:
        if len(texts) >= max_files or total >= max_chars:
            break
        try:
            spec = importlib.util.find_spec(name)
            source = spec.loader.get_source(name) if spec and spec.loader and hasattr(spec.loader, "get_source") else None
        except Exception:
            source = None
        if source:
            text = source.replace("\r\n", "\n").strip()[: min(per_file, max_chars - total)]
            if text:
                texts.append(text)
                total += len(text)
    return texts


def stdlib_corpus(max_files: int = 200, max_chars: int = 2_000_000, *, seed: int = 0) -> list[str]:
    """Source files of the Python standard library: free, offline training text.

    Test suites, third-party packages and generated tables are skipped; files are picked
    in a fixed pseudo-random order (``seed``) and long ones are cut at a line break so no
    single file dominates. At most ``max_files`` texts and ``max_chars`` characters.
    """
    max_files, max_chars = int(max_files), int(max_chars)
    if max_files <= 0 or max_chars <= 0:
        return []
    per_file = max(4000, (2 * max_chars) // max_files)
    paths = _stdlib_files()
    random.Random(seed).shuffle(paths)
    texts: list[str] = []
    total = 0
    for path in paths:
        if len(texts) >= max_files or total >= max_chars:
            break
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read(per_file + 1)
        except OSError:
            continue
        text = text.replace("\r\n", "\n").strip()
        if len(text) < 200:  # near-empty __init__.py files teach nothing
            continue
        budget = min(per_file, max_chars - total)
        if len(text) > budget:
            cut = text[:budget]
            text = cut.rsplit("\n", 1)[0] if "\n" in cut else cut
        if text:
            texts.append(text)
            total += len(text)
    if not texts:
        texts = _stdlib_sources_via_import(max_files, max_chars, per_file)
    return texts


def _memory_items(memory: Any, kind: str) -> list:
    """``memory.all(kind)`` for a MemoryStore, or a filter over a plain list of items."""
    try:
        if hasattr(memory, "all"):
            try:
                return list(memory.all(kind) or [])
            except TypeError:
                return [i for i in (memory.all() or []) if _item_get(i, "kind") == kind]
        if isinstance(memory, (list, tuple)):
            return [i for i in memory if _item_get(i, "kind") == kind]
    except Exception:
        pass
    return []


def _item_get(item: Any, key: str) -> Any:
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


def _item_field(item: Any, key: str) -> Any:
    """``item.data[key]`` (how lessons / episodes store snippets), else ``item.key``."""
    data = _item_get(item, "data")
    if isinstance(data, dict) and data.get(key) is not None:
        return data.get(key)
    return _item_get(item, key)


def _passed_to_label(passed: Any) -> int | None:
    if passed is None:
        return None
    if isinstance(passed, str):
        word = passed.strip().lower()
        if word in ("true", "yes", "1", "pass", "passed", "ok", "success"):
            return 0
        if word in ("false", "no", "0", "fail", "failed", "error"):
            return 1
        return None
    try:
        return 0 if bool(passed) else 1
    except Exception:
        return None


def examples_from_memory(memory: Any) -> list[tuple[str, int]]:
    """Training pairs for :meth:`GutInstinct.train_on_examples` from TritMind's memory.

    * lessons: ``data["bad"]`` (the buggy snippet) -> 1, ``data["good"]`` (the fix) -> 0
    * episodes with ``data["code"]`` and ``data["passed"]``: passed -> 0, failed -> 1
    * skills with ``data["code"]`` (code that is known to work) -> 0

    Duplicates are dropped; an unusable memory gives ``[]`` (never raises).
    """
    out: list[tuple[str, int]] = []
    if memory is None:
        return out
    seen: set = set()

    def add(code: Any, label: int | None) -> None:
        if label is None or not isinstance(code, (str, bytes, bytearray)):
            return
        text = _normalize_code(code)
        if text.strip() and (text, label) not in seen:
            seen.add((text, label))
            out.append((text, label))

    for item in _memory_items(memory, "lesson"):
        add(_item_field(item, "bad"), 1)
        add(_item_field(item, "good"), 0)
    for item in _memory_items(memory, "episode"):
        add(_item_field(item, "code"), _passed_to_label(_item_field(item, "passed")))
    for item in _memory_items(memory, "skill"):
        add(_item_field(item, "code"), 0)
    return out


# =========================================================================== ternary files
def _prod(shape: Sequence[int]) -> int:
    n = 1
    for s in shape:
        n *= int(s)
    return n


def _clamp_half(v: float) -> float:
    if v != v:  # NaN stays NaN
        return v
    return max(-_HALF_MAX, min(_HALF_MAX, v))


def write_ternary_file(
    path: str,
    trit_layers: Iterable[dict],
    dense: Iterable[dict] = (),
    *,
    config: dict | None = None,
    meta: dict | None = None,
    dense_dtype: str = "float16",
) -> int:
    """Write a TritNet ternary file and return the number of bytes written (pure Python).

    ``trit_layers``: dicts ``{"name", "shape", "scale", "trits": [-1/0/+1, ...]}`` (row-major;
    optional ``"param"`` = state-dict key, default ``name + ".weight"``). ``dense``: dicts
    ``{"name", "shape", "values": [float, ...]}`` stored as float16 or float32.

    File layout (all little-endian)::

        8 bytes   b"TRITNET1"
        4 bytes   header length H (uint32)
        H bytes   JSON header: config, meta, and for every tensor its shape and the
                  offset / length of its bytes in the payload (plus "scale" and "count"
                  for ternary layers)
        payload   ternary layers packed 5 trits per byte (trits.pack_trits), then the
                  dense tensors
    """
    if dense_dtype not in _DENSE_CODES:
        raise ValueError(f"dense_dtype must be one of {sorted(_DENSE_CODES)}")
    payload = bytearray()
    layer_headers = []
    for layer in trit_layers:
        trits = [int(t) for t in layer["trits"]]
        shape = [int(s) for s in layer["shape"]]
        count = _prod(shape)
        if count != len(trits):
            raise ValueError(f"layer {layer['name']}: shape {shape} needs {count} trits, got {len(trits)}")
        packed = pack_trits(trits)
        layer_headers.append(
            {
                "name": str(layer["name"]),
                "param": str(layer.get("param") or f"{layer['name']}.weight"),
                "shape": shape,
                "count": count,
                "scale": float(layer["scale"]),
                "offset": len(payload),
                "nbytes": len(packed),
            }
        )
        payload += packed
    code = _DENSE_CODES[dense_dtype]
    dense_headers = []
    for item in dense:
        values = [float(v) for v in item["values"]]
        shape = [int(s) for s in item["shape"]]
        if _prod(shape) != len(values):
            raise ValueError(f"tensor {item['name']}: shape {shape} needs {_prod(shape)} values, got {len(values)}")
        if code == "e":
            values = [_clamp_half(v) for v in values]
        blob = struct.pack(f"<{len(values)}{code}", *values)
        dense_headers.append(
            {"name": str(item["name"]), "shape": shape, "dtype": dense_dtype, "offset": len(payload), "nbytes": len(blob)}
        )
        payload += blob
    header = {
        "format": "tritnet-ternary",
        "version": 1,
        "bits_per_weight": BITS_PER_WEIGHT,
        "trits_per_byte": TRITS_PER_BYTE,
        "config": dict(config or {}),
        "meta": dict(meta or {}),
        "trit_layers": layer_headers,
        "dense": dense_headers,
        "payload_bytes": len(payload),
    }
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(TRIT_MAGIC)
        fh.write(struct.pack("<I", len(header_bytes)))
        fh.write(header_bytes)
        fh.write(bytes(payload))
    os.replace(tmp, path)
    return len(TRIT_MAGIC) + 4 + len(header_bytes) + len(payload)


def read_ternary_file(path: str) -> dict:
    """Read a file written by :func:`write_ternary_file` / :meth:`GutInstinct.export_ternary`.

    Returns the JSON header where every entry of ``"trit_layers"`` gained ``"trits"`` (a
    list of -1/0/+1, unpacked with ``trits.unpack_trits``) and every ``"dense"`` entry
    gained ``"values"``. Needs no torch. Raises ``ValueError`` for anything that is not a
    valid ternary file.
    """
    with open(path, "rb") as fh:
        blob = fh.read()
    head = len(TRIT_MAGIC) + 4
    if len(blob) < head or not blob.startswith(TRIT_MAGIC):
        raise ValueError(f"{path} is not a TritNet ternary file")
    (header_len,) = struct.unpack_from("<I", blob, len(TRIT_MAGIC))
    start = head + header_len
    if start > len(blob):
        raise ValueError(f"{path} is truncated (header)")
    try:
        header = json.loads(blob[head:start].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path} has a corrupt header: {exc}") from None
    if not isinstance(header, dict):
        raise ValueError(f"{path} has a corrupt header")
    payload = blob[start:]

    def chunk(entry: dict) -> bytes:
        offset, nbytes = int(entry["offset"]), int(entry["nbytes"])
        data = payload[offset : offset + nbytes]
        if offset < 0 or len(data) != nbytes:
            raise ValueError(f"{path} is truncated ({entry.get('name')})")
        return data

    for layer in header.get("trit_layers", []):
        layer["trits"] = unpack_trits(chunk(layer), int(layer["count"]))
    for item in header.get("dense", []):
        code = _DENSE_CODES.get(item.get("dtype"))
        if code is None:
            raise ValueError(f"{path}: unknown dtype {item.get('dtype')!r}")
        item["values"] = list(struct.unpack(f"<{_prod(item['shape'])}{code}", chunk(item)))
    header["file_bytes"] = len(blob)
    return header


def export_ternary_model(model: Any, path: str, *, dense_dtype: str = "float16", meta: dict | None = None) -> int:
    """Export a TritNet (or GutInstinct): packed trits for every BitLinear, the rest as floats."""
    _require_torch("export_ternary_model")
    model = _as_model(model)
    layers = []
    ternary_keys = set()
    for name, module in _bitlinear_modules(model):
        trits, scale = module.ternary_weight()
        layers.append({"name": name, "param": f"{name}.weight", "shape": list(trits.shape), "scale": scale, "trits": trits.flatten().tolist()})
        ternary_keys.add(f"{name}.weight")
    dense = []
    for key, tensor in model.state_dict().items():
        if key in ternary_keys:
            continue
        values = tensor.detach().float().cpu()
        dense.append({"name": key, "shape": list(values.shape), "values": values.flatten().tolist()})
    config = model.config.to_dict() if isinstance(getattr(model, "config", None), TritNetConfig) else None
    return write_ternary_file(path, layers, dense, config=config, meta=meta, dense_dtype=dense_dtype)


def model_from_ternary_file(path: str, device: Any = None) -> "TritNet":
    """Rebuild a working TritNet from a ternary file.

    The latent weights are set to ``trits * scale / fraction_nonzero``: re-ternarizing those
    gives back exactly the stored trits *and* the stored scale, so the rebuilt net computes
    what the exported one did (up to float16 rounding of the dense tensors).
    """
    _require_torch("model_from_ternary_file")
    header = read_ternary_file(path)
    model = TritNet(TritNetConfig.from_dict(header.get("config") or {}), seed=0)  # every weight is overwritten below
    state = {}
    for item in header.get("dense", []):
        state[item["name"]] = torch.tensor(item["values"], dtype=torch.float32).reshape(item["shape"])
    for layer in header.get("trit_layers", []):
        trits = torch.tensor(layer["trits"], dtype=torch.float32).reshape(layer["shape"])
        nonzero = float((trits != 0).float().mean()) if trits.numel() else 0.0
        state[layer["param"]] = trits * (float(layer["scale"]) / nonzero) if nonzero > 0 else torch.zeros_like(trits)
    model.load_state_dict(state, strict=True)
    if device is not None:
        model.to(device)
    return model
