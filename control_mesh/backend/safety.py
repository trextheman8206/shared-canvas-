from __future__ import annotations

import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Literal

from fastapi import WebSocket


@dataclass(frozen=True)
class Ticket:
    role: str
    subject: str | None
    expires_at: float


class Security:
    """The laptop's owner token, and the short-lived single-use tickets that open WebSockets."""

    def __init__(self, owner_token: str):
        if len(owner_token) < 32 or owner_token.startswith("replace-with-"):
            raise RuntimeError("Set CONTROL_TOKEN to a unique random value of at least 32 characters")
        self.owner_token = owner_token
        self._tickets: dict[str, Ticket] = {}

    def is_host_session(self, token: str) -> bool:
        return hmac.compare_digest(token.encode("utf-8"), self.owner_token.encode("utf-8"))

    def issue_ticket(self, role: Literal["telemetry", "chat", "mobile", "canvas"], subject: str | None = None) -> str:
        ticket = secrets.token_urlsafe(32)
        self._tickets[ticket] = Ticket(role, subject, time.time() + 30)
        self._prune()
        return ticket

    def consume_ticket(self, ticket: str, expected_role: str) -> Ticket | None:
        value = self._tickets.pop(ticket, None)
        if not value or value.expires_at < time.time() or value.role != expected_role:
            return None
        return value

    async def accept_ws(self, websocket: WebSocket, role: str) -> Ticket | None:
        ticket = self.consume_ticket(websocket.query_params.get("ticket", ""), role)
        if ticket:
            return ticket
        await websocket.close(code=4401, reason="Invalid or expired single-use ticket")
        return None

    def _prune(self) -> None:
        now = time.time()
        self._tickets = {key: value for key, value in self._tickets.items() if value.expires_at >= now}
