"""Pure domain models for auth — no I/O."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class User:
    """A registered user.

    ``password_hash`` exists because the store round-trips it, and it must
    **never** appear in an API ``response_model`` — P1.3 builds a separate
    public shape.
    """

    id: int
    email: str
    password_hash: str
    created_at: datetime
    is_active: bool


@dataclass(frozen=True, slots=True)
class Session:
    """A login session.

    ``token_hash`` is the SHA-256 of the bearer token; the plaintext is
    returned to the caller once and never stored.
    """

    token_hash: str
    user_id: int
    created_at: datetime
    expires_at: datetime
    last_seen_at: datetime


@dataclass(frozen=True, slots=True)
class AgentSession:
    """A labelled long-lived session: the agent token of tunatale-v6ip."""

    label: str
    session: Session


@dataclass(frozen=True, slots=True)
class Invite:
    """A single-use registration invite.

    ``token_hash`` is the SHA-256 of the invite token; the plaintext is
    returned to the caller once and never stored. ``redeemed_at`` /
    ``redeemed_by`` are ``None`` until the invite is spent, and their presence
    is the record that the invite was used and by whom.
    """

    token_hash: str
    created_at: datetime
    expires_at: datetime
    redeemed_at: datetime | None
    redeemed_by: int | None
