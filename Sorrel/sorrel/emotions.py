"""Ternary emotion conditioning and discovered-pattern registry.

Each dimension takes -1 (suppressed), 0 (neutral) or +1 (heightened). The vector conditions the network through a
learned FiLM layer: every (dimension, state) pair has a learned scale and shift added to the token embeddings.
Everything starts at zero, so an untrained conditioner changes nothing.

Factual scoring and tool permissions never read this vector: judges and the app's permission checks are separate.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

import torch
import torch.nn as nn

# Major emotion families. Order is part of the format: index i of the vector is DIMENSIONS[i].
DIMENSIONS: list[dict] = [
    {"name": "joy", "heightened": "warm, upbeat wording", "suppressed": "flat, matter-of-fact wording"},
    {"name": "sadness", "heightened": "gentle, slower, acknowledges loss", "suppressed": "brisk, no dwelling"},
    {"name": "anger", "heightened": "firm, direct, names the problem", "suppressed": "soft, conciliatory"},
    {"name": "fear", "heightened": "cautious, lists risks first", "suppressed": "bold, fewer caveats"},
    {"name": "surprise", "heightened": "points out the unexpected", "suppressed": "treats inputs as routine"},
    {"name": "curiosity", "heightened": "asks follow-ups, explores options", "suppressed": "answers only what was asked"},
    {"name": "calm", "heightened": "steady, short sentences", "suppressed": "energetic, urgent"},
]
NAMES = [d["name"] for d in DIMENSIONS]


def vector(**values: int) -> list[int]:
    """vector(joy=1, fear=-1) -> [1, 0, 0, -1, 0, 0, 0]."""
    out = [0] * len(DIMENSIONS)
    for key, value in values.items():
        if key not in NAMES or value not in (-1, 0, 1):
            raise ValueError(f"bad emotion {key}={value}")
        out[NAMES.index(key)] = value
    return out


class EmotionConditioner(nn.Module):
    def __init__(self, n_dims: int, d_model: int) -> None:
        super().__init__()
        self.n_dims = n_dims
        self.scale = nn.Parameter(torch.zeros(n_dims, 3, d_model))
        self.shift = nn.Parameter(torch.zeros(n_dims, 3, d_model))

    def forward(self, x: torch.Tensor, emotions: torch.Tensor) -> torch.Tensor:
        # emotions: (B, n_dims) with values in {-1, 0, 1}
        idx = (emotions.long() + 1).clamp(0, 2)  # -> {0,1,2}
        dims = torch.arange(self.n_dims, device=x.device)
        scale = self.scale[dims, idx].sum(1)  # (B, d)
        shift = self.shift[dims, idx].sum(1)
        return x * (1 + scale[:, None, :]) + shift[:, None, :]


# -- discovery: recurring latent patterns the fixed dimensions don't explain ---------------------------------------

@dataclass
class Candidate:
    centroid: list[float]
    support: int
    name: str = ""
    definition: str = ""


def kmeans(points: torch.Tensor, k: int, iters: int = 25, seed: int = 0) -> tuple[torch.Tensor, torch.Tensor]:
    g = torch.Generator().manual_seed(seed)
    centers = points[torch.randperm(len(points), generator=g)[:k]].clone()
    for _ in range(iters):
        assign = torch.cdist(points, centers).argmin(1)
        for j in range(k):
            members = points[assign == j]
            if len(members):
                centers[j] = members.mean(0)
    return centers, torch.cdist(points, centers).argmin(1)


def poorly_explained(latents: torch.Tensor, emotion_vectors: torch.Tensor) -> torch.Tensor:
    """Residual of a least-squares fit of the latents from the known emotion vectors: what they don't explain."""
    X = torch.cat([emotion_vectors.float(), torch.ones(len(emotion_vectors), 1)], 1)
    coef = torch.linalg.lstsq(X, latents.float()).solution
    return latents.float() - X @ coef


def propose_patterns(latents: torch.Tensor, emotion_vectors: torch.Tensor, k: int = 4, min_support: int = 8) -> list[Candidate]:
    resid = poorly_explained(latents, emotion_vectors)
    centers, assign = kmeans(resid, min(k, len(resid)))
    return [Candidate(c.tolist(), int((assign == j).sum())) for j, c in enumerate(centers) if (assign == j).sum() >= min_support]


def recurs(candidate: Candidate, fresh_latents: torch.Tensor, fresh_emotions: torch.Tensor, radius: float,
           min_fraction: float = 0.05) -> bool:
    """A pattern qualifies only if it shows up again on new examples."""
    resid = poorly_explained(fresh_latents, fresh_emotions)
    near = (torch.cdist(resid, torch.tensor([candidate.centroid])) < radius).float().mean()
    return bool(near >= min_fraction)


class DiscoveryTable:
    """Versioned, persistent table of discovered patterns. Every change bumps the version and keeps history."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.data = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {"version": 0, "patterns": [], "history": []}

    def _commit(self, what: str) -> None:
        self.data["version"] += 1
        self.data["history"].append({"version": self.data["version"], "change": what, "at": time.time()})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2), "utf-8")

    def register(self, c: Candidate) -> str:
        if not c.name or not c.definition:
            raise ValueError("a pattern needs a proposed name and definition")
        pid = f"p{len(self.data['patterns']) + 1}"
        self.data["patterns"].append({"id": pid, "name": c.name, "definition": c.definition, "support": c.support,
                                      "centroid": c.centroid, "enabled": True})
        self._commit(f"register {pid} {c.name}")
        return pid

    def inspect(self) -> list[dict]:
        return [{k: v for k, v in p.items() if k != "centroid"} for p in self.data["patterns"]]

    def set_enabled(self, pid: str, enabled: bool) -> None:
        for p in self.data["patterns"]:
            if p["id"] == pid:
                p["enabled"] = enabled
                self._commit(f"{'enable' if enabled else 'disable'} {pid}")
                return
        raise KeyError(pid)

    def reset(self) -> None:
        self.data["patterns"] = []
        self._commit("reset")
