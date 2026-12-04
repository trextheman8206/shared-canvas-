"""Who gets the model when several people use the AI at once.

Cloud models answer many requests at the same time, so everyone just runs. A local model handles
one request at a time, so there the host goes first: a user's call in progress is cancelled the
moment the host starts, then runs again from the same step once the host is done. Nothing the user
asked for is lost, because only the single model call is repeated, not their turn.
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable


class ModelGate:
    def __init__(self, one_at_a_time: Callable[[], bool], slots=1) -> None:
        self.one_at_a_time = one_at_a_time
        self._slots = slots  # how many answers a local model can write at once, right now
        self._host_turns = 0
        self._in_use = 0
        self._calls: list[asyncio.Future] = []
        self._preempted: set[asyncio.Future] = set()

    @property
    def slots(self) -> int:
        return self._slots() if callable(self._slots) else self._slots

    @property
    def active(self) -> bool:
        return self._host_turns > 0 or self._in_use > 0

    def quiet(self) -> bool:
        """Is nobody mid-answer, apart from the one call now starting?"""
        return not self._host_turns and self._in_use <= 1

    def host_started(self) -> None:
        self._host_turns += 1
        if self._in_use >= self.slots:  # every place is taken: the host gets one
            call = next((c for c in reversed(self._calls) if not c.done()), None)
            if call:
                self._preempted.add(call)
                call.cancel()

    def host_finished(self) -> None:
        self._host_turns = max(0, self._host_turns - 1)

    async def run_user(self, make_call: Callable[[], Awaitable], on_wait: Callable[[], Awaitable],
                       on_resume: Callable[[], Awaitable], alone: bool = False):
        """alone: this call needs the model to itself, as when it wants a different one loaded."""
        told = False
        while True:
            exclusive = self.one_at_a_time()
            if exclusive:
                room = 1 if alone else max(1, self.slots) - (1 if self._host_turns and self.slots > 1 else 0)
                while self._in_use >= room or (self._host_turns and self.slots == 1) or (alone and self._in_use):
                    room = 1 if alone else max(1, self.slots) - (1 if self._host_turns and self.slots > 1 else 0)
                    if not told:
                        told = True
                        await on_wait()
                    await asyncio.sleep(0.1)
                self._in_use += 1
                if told:
                    told = False
                    await on_resume()
            call = asyncio.ensure_future(make_call())
            if exclusive:
                self._calls.append(call)
            try:
                return await call
            except asyncio.CancelledError:
                if call in self._preempted and not asyncio.current_task().cancelling():
                    self._preempted.discard(call)
                    continue  # the host came first; this same call runs again after it
                raise
            finally:
                if exclusive:
                    self._in_use -= 1
                    if call in self._calls:
                        self._calls.remove(call)
