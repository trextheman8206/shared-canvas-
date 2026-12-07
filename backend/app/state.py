"""Central workspace state store: the single source of truth that both the human and the AI write to.

Every tool exposes a flat map of element id -> JSON value. Patches are partial maps; a value of
None deletes the element. Human edits take priority: touching an element locks it against AI
writes for a short grace period (or for as long as the human keeps it focused).
"""
from __future__ import annotations

import time
from typing import Any

from .code_project import CODE_FIELDS, signature

HUMAN_LOCK_SECONDS = 2.5   # grace period after the last human keystroke / blur
FOCUS_LOCK_SECONDS = 30.0  # safety TTL while an element is focused (refreshed on each edit)

Source = str  # "human" | "ai" | "action" | "sync"


class Workspace:
    def __init__(self) -> None:
        self.tool: dict | None = None
        self.manifest: dict = {}
        self.state: dict[str, Any] = {}
        self.version = 0
        self._locks: dict[str, float] = {}
        self.states = None  # notebooks.ToolStates: what's made in a tool stays
        self.owner: str | None = None
        self.code_history = None
        self.dirty = False

    # -- lifecycle ---------------------------------------------------------------------------
    def save(self) -> None:
        if self.dirty and self.states and self.tool and self.version:
            if self.states.save(self.owner, self.tool["id"], dict(self.state)) is False:
                raise OSError("The tool is too large to save; your changes are still waiting to be saved")
            self.dirty = False

    def load_tool(self, tool: dict) -> None:
        self.save()
        self.tool = tool
        self.manifest = {}
        self.state = {}
        self.version = 0
        self._locks.clear()

    def adopt(self, manifest: dict, initial_state: dict) -> bool:
        """Called when a client's iframe reports ready. The first report seeds the master state;
        later ones (other tabs, reloads) are overridden by it. Returns True if state was seeded."""
        self.manifest = manifest or {}
        if self.version == 0:
            saved = self.states.load(self.owner, self.tool["id"]) if self.states and self.tool else None
            self.state = saved if saved is not None else dict(initial_state or {})
            self.version = 1
            return True
        return False

    # -- locking -----------------------------------------------------------------------------
    def locks(self) -> list[str]:
        now = time.monotonic()
        self._locks = {k: t for k, t in self._locks.items() if t > now}
        return sorted(self._locks)

    def is_locked(self, element_id: str) -> bool:
        return self.lock_remaining(element_id) > 0

    def lock_remaining(self, element_id: str) -> float:
        return max(0.0, self._locks.get(element_id, 0) - time.monotonic())

    def focus(self, element_id: str, active: bool) -> None:
        seconds = FOCUS_LOCK_SECONDS if active else HUMAN_LOCK_SECONDS
        self._locks[element_id] = time.monotonic() + seconds

    # -- mutation ----------------------------------------------------------------------------
    def apply(self, patch: dict[str, Any], source: Source, *, expected: dict[str, Any] | None = None) -> tuple[dict, dict]:
        """Apply a patch. AI writes to human-locked elements are rejected, everything else wins."""
        if expected is not None and (expected.keys() != patch.keys()
                                     or any(self.state.get(key) != value for key, value in expected.items())):
            return {}, dict.fromkeys(patch, "changed since the edit")
        accepted: dict[str, Any] = {}
        rejected: dict[str, str] = {}
        if (source in ("ai", "action") and self.code_history and (self.tool or {}).get("id") == "sample-code"
                and any(key in patch and not self.is_locked(key) and patch[key] != self.state.get(key) for key in CODE_FIELDS)):
            incoming = {**self.state, **{key: patch[key] for key in CODE_FIELDS
                                         if key in patch and not self.is_locked(key)}}
            if signature(incoming) != signature(self.state):
                try:
                    self.code_history.add(self.owner, self.state, "Before AI edit")
                except Exception:
                    return {}, dict.fromkeys(patch, "Could not save a code checkpoint. No changes applied.")
        now = time.monotonic()
        for key, value in patch.items():
            if source in ("ai", "action") and self.is_locked(key):
                rejected[key] = "locked: the human is editing this element right now"
                continue
            if value is None:
                self.state.pop(key, None)
            else:
                self.state[key] = value
            accepted[key] = value
            if source == "human":
                # keep a focused element's long lock, otherwise start the short grace period
                self._locks[key] = max(self._locks.get(key, 0), now + HUMAN_LOCK_SECONDS)
        if accepted:
            self.version += 1
            self.dirty = True
        return accepted, rejected

    def snapshot(self) -> dict:
        return {
            "tool": self.tool,
            "manifest": self.manifest,
            "state": self.state,
            "version": self.version,
            "locks": self.locks(),
        }
