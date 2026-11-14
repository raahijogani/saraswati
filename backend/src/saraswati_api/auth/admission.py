"""Authentication admission and rate-limiting enforcement.

Provides bounded rate-limiting admission gates for peer TCP addresses and
usernames before resource-intensive credential or authentication operations.
Uses PostgreSQL-backed shared counters via AuthRateLimitRepository.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from typing import Any, Final

from sqlalchemy.orm import Session, sessionmaker

from saraswati_db.auth_rate_repository import (
    AuthRateLimitRepository,
    RateLimitDecision,
)

__all__ = [
    "AuthAdmissionError",
    "admit_peer",
    "admit_username",
]

AUTH_ADMISSION_ERROR_MESSAGE: Final[str] = "Authentication unavailable"

GLOBAL_RATE_LIMIT: Final[int] = 60
GLOBAL_RATE_WINDOW_SECONDS: Final[int] = 60

PEER_RATE_LIMIT: Final[int] = 10
PEER_RATE_WINDOW_SECONDS: Final[int] = 60
PEER_CLEANUP_LIMIT: Final[int] = 50

USERNAME_RATE_LIMIT: Final[int] = 10
USERNAME_RATE_WINDOW_SECONDS: Final[int] = 300

GLOBAL_SUBJECT_DIGEST: Final[str] = hashlib.sha256(b"saraswati-auth:global:v1").hexdigest()

_USERNAME_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[a-z0-9][a-z0-9_.-]{2,63}$",
    re.ASCII,
)


class AuthAdmissionError(RuntimeError):
    """Raised when authentication admission fails or is unavailable."""

    def __init__(self, message: str = AUTH_ADMISSION_ERROR_MESSAGE, *args: object) -> None:
        super().__init__(AUTH_ADMISSION_ERROR_MESSAGE)


def _validate_factory(session_factory: Any) -> sessionmaker[Session]:
    if not isinstance(session_factory, sessionmaker) or isinstance(session_factory, bool):
        raise AuthAdmissionError() from None
    return session_factory


def _validate_peer(peer: Any) -> str:
    if type(peer) is not str or not 1 <= len(peer) <= 45:
        raise AuthAdmissionError() from None
    if not peer or "%" in peer or "/" in peer or "[" in peer or "]" in peer:
        raise AuthAdmissionError() from None
    if any(c.isspace() for c in peer):
        raise AuthAdmissionError() from None
    try:
        peer.encode("ascii")
    except UnicodeError:
        raise AuthAdmissionError() from None
    try:
        ip = ipaddress.ip_address(peer)
    except Exception:
        raise AuthAdmissionError() from None

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ip)


def _validate_username(username: Any) -> str:
    if type(username) is not str or not 3 <= len(username) <= 64:
        raise AuthAdmissionError() from None
    try:
        username.encode("ascii")
    except UnicodeError:
        raise AuthAdmissionError() from None
    if not _USERNAME_PATTERN.fullmatch(username):
        raise AuthAdmissionError() from None
    return username


def _compute_peer_digest(canonical_peer: str) -> str:
    return hashlib.sha256(f"saraswati-auth:peer:v1:{canonical_peer}".encode("ascii")).hexdigest()


def _compute_username_digest(username: str) -> str:
    return hashlib.sha256(f"saraswati-auth:username:v1:{username}".encode("ascii")).hexdigest()


def admit_peer(
    session_factory: sessionmaker[Session],
    *,
    peer: str,
) -> RateLimitDecision:
    """Evaluate rate-limiting admission for a peer TCP IP address.

    Executes in a single dedicated transaction on the supplied session_factory:
    1. Consumes the global rate-limit bucket (limit 60/60s).
    2. If global is denied, commits the incremented counter and returns immediately
       without peer evaluation or cleanup.
    3. If global is allowed, runs bounded expired cleanup (limit 50), then consumes
       the peer rate-limit bucket (limit 10/60s).
    4. Commits both counters normally (even if peer is denied) and returns the decision.

    Unkeyed digests are domain-separated SHA256 hashes and do not provide anonymity
    guarantees for small address spaces. No raw addresses are logged or stored.
    """
    try:
        _validate_factory(session_factory)
        canonical_peer = _validate_peer(peer)
        peer_digest = _compute_peer_digest(canonical_peer)
        decision: RateLimitDecision
        with session_factory.begin() as session:
            repo = AuthRateLimitRepository(session)
            global_decision = repo.consume(
                kind="global",
                subject_digest=GLOBAL_SUBJECT_DIGEST,
                limit=GLOBAL_RATE_LIMIT,
                window_seconds=GLOBAL_RATE_WINDOW_SECONDS,
            )
            if not global_decision.allowed:
                decision = global_decision
            else:
                repo.cleanup_expired(limit=PEER_CLEANUP_LIMIT)
                peer_decision = repo.consume(
                    kind="peer",
                    subject_digest=peer_digest,
                    limit=PEER_RATE_LIMIT,
                    window_seconds=PEER_RATE_WINDOW_SECONDS,
                )
                decision = peer_decision

        return decision
    except Exception:
        raise AuthAdmissionError() from None


def admit_username(
    session_factory: sessionmaker[Session],
    *,
    username: str,
) -> RateLimitDecision:
    """Evaluate rate-limiting admission for a username.

    Executes in a single dedicated transaction on the supplied session_factory:
    1. Consumes the username rate-limit bucket (limit 10/300s).
    2. Commits the transaction normally (whether allowed or denied) and returns the decision.

    Does not re-evaluate global or peer limits, run cleanup, or perform credential lookups.
    Unkeyed digests are domain-separated SHA256 hashes and do not provide anonymity
    guarantees for small name spaces. No raw usernames are logged or stored.
    """
    try:
        _validate_factory(session_factory)
        validated_username = _validate_username(username)
        username_digest = _compute_username_digest(validated_username)
        decision: RateLimitDecision
        with session_factory.begin() as session:
            repo = AuthRateLimitRepository(session)
            decision = repo.consume(
                kind="username",
                subject_digest=username_digest,
                limit=USERNAME_RATE_LIMIT,
                window_seconds=USERNAME_RATE_WINDOW_SECONDS,
            )

        return decision
    except Exception:
        raise AuthAdmissionError() from None
