"""PostgreSQL-backed shared authentication rate-limit persistence repository.

Integration contract DOCSTRING ONLY (not implementation here):
future HTTP uses short dedicated transactions to consume global then peer
before username, preventing attacker-created row growth before a shared global gate.
Attempt transactions must commit independently of failed credential transactions.
No raw subject material stored; caller hashes it. No public HTTP endpoint for this
repository. Fixed windows intentionally permit boundary bursts; no false sliding-window
claims. Clock sampled before statement/lock wait, not a promise of zero-latency
wall-time enforcement.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Literal

from sqlalchemy import case, delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from saraswati_db.auth_rate_models import AuthRateLimitBucket

AuthRateKind = Literal["global", "peer", "username"]

__all__ = [
    "AuthRateKind",
    "AuthRateLimitError",
    "AuthRateStateError",
    "RateLimitDecision",
    "AuthRateLimitRepository",
]

_ALLOWED_KINDS: frozenset[str] = frozenset({"global", "peer", "username"})
_HEX_CHARS: frozenset[str] = frozenset("0123456789abcdef")


class AuthRateLimitError(ValueError):
    """Constant invalid-input message 'Invalid authentication rate-limit request'."""

    def __init__(self, message: str = "Invalid authentication rate-limit request") -> None:
        super().__init__("Invalid authentication rate-limit request")


class AuthRateStateError(RuntimeError):
    """Constant unexpected-state message 'Invalid authentication rate-limit state'."""

    def __init__(self, message: str = "Invalid authentication rate-limit state") -> None:
        super().__init__("Invalid authentication rate-limit state")


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Detached, immutable rate limit decision returned to callers."""

    allowed: bool
    retry_after_seconds: int


def _validate_kind(kind: Any) -> AuthRateKind:
    if type(kind) is not str or kind not in _ALLOWED_KINDS:
        raise AuthRateLimitError() from None
    return kind  # type: ignore[return-value]


def _validate_subject_digest(subject_digest: Any) -> str:
    if (
        type(subject_digest) is not str
        or len(subject_digest) != 64
        or any(c not in _HEX_CHARS for c in subject_digest)
    ):
        raise AuthRateLimitError() from None
    return subject_digest


def _validate_consume_bounds(limit: Any, window_seconds: Any) -> tuple[int, int]:
    if (
        type(limit) is not int
        or isinstance(limit, bool)
        or limit < 1
        or limit > 10000
    ):
        raise AuthRateLimitError() from None
    if (
        type(window_seconds) is not int
        or isinstance(window_seconds, bool)
        or window_seconds < 1
        or window_seconds > 3600
    ):
        raise AuthRateLimitError() from None
    return limit, window_seconds


def _validate_cleanup_limit(limit: Any) -> int:
    if (
        type(limit) is not int
        or isinstance(limit, bool)
        or limit < 1
        or limit > 500
    ):
        raise AuthRateLimitError() from None
    return limit


def _utc_state_datetime(value: Any) -> datetime:
    """Reject malformed database timestamps without echoing adapter diagnostics."""
    try:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError
        return value.astimezone(timezone.utc)
    except Exception:
        raise AuthRateStateError() from None


class AuthRateLimitRepository:
    """PostgreSQL-backed shared authentication attempt rate-limit repository.

    Integration contract DOCSTRING ONLY (not implementation here):
    future HTTP uses short dedicated transactions to consume global then peer
    before username, preventing attacker-created row growth before a shared global gate.
    Attempt transactions must commit independently of failed credential transactions.
    No raw subject material stored; caller hashes it. No public HTTP endpoint for this
    repository. Fixed windows intentionally permit boundary bursts; no false sliding-window
    claims. Clock sampled before statement/lock wait, not a promise of zero-latency
    wall-time enforcement.
    """

    def __init__(self, session: Session) -> None:
        if session is None or not isinstance(session, Session):
            raise AuthRateLimitError() from None
        self._session = session

    def consume(
        self,
        *,
        kind: AuthRateKind,
        subject_digest: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        """Atomically record an attempt and return whether it is allowed.

        Follows exact algorithm:
        1. Pre-SQL input validation. Reads PostgreSQL clock_timestamp() as one
           authoritative DB wall clock, normalized to UTC.
        2. PostgreSQL Core INSERT ... ON CONFLICT DO UPDATE ... RETURNING.
        3. If missing or expired: count resets to 1, window starts now, expires at now + window.
        4. If active: count increments to LEAST(count + 1, limit + 1), window/expiry unchanged.
        5. Returns RateLimitDecision with allowed status and ceil(retry_after_seconds).
        """
        validated_kind = _validate_kind(kind)
        validated_digest = _validate_subject_digest(subject_digest)
        validated_limit, validated_window = _validate_consume_bounds(limit, window_seconds)

        with self._session.no_autoflush:
            now_raw = self._session.execute(
                select(func.clock_timestamp()),
                execution_options={"autoflush": False},
            ).scalar_one_or_none()

            now = _utc_state_datetime(now_raw)
            try:
                new_expires_at = now + timedelta(seconds=validated_window)
            except Exception:
                raise AuthRateStateError() from None

            table = AuthRateLimitBucket.__table__

            stmt = pg_insert(table).values(
                kind=validated_kind,
                subject_digest=validated_digest,
                attempt_count=1,
                window_started_at=now,
                expires_at=new_expires_at,
            )

            is_expired = table.c.expires_at <= now

            stmt = stmt.on_conflict_do_update(
                index_elements=[table.c.kind, table.c.subject_digest],
                set_={
                    "attempt_count": case(
                        (is_expired, 1),
                        else_=func.least(table.c.attempt_count + 1, validated_limit + 1),
                    ),
                    "window_started_at": case(
                        (is_expired, now),
                        else_=table.c.window_started_at,
                    ),
                    "expires_at": case(
                        (is_expired, new_expires_at),
                        else_=table.c.expires_at,
                    ),
                },
            ).returning(table.c.attempt_count, table.c.expires_at)

            result = self._session.execute(
                stmt,
                execution_options={"autoflush": False},
            )
            row = result.one_or_none()

            if row is None:
                raise AuthRateStateError() from None

            returned_count, returned_expiry = row[0], row[1]

            if (
                returned_count is None
                or type(returned_count) is not int
                or isinstance(returned_count, bool)
                or returned_count < 1
                or returned_count > 10001
            ):
                raise AuthRateStateError() from None

            returned_expiry_utc = _utc_state_datetime(returned_expiry)

            allowed = returned_count <= validated_limit
            if allowed:
                retry_after_seconds = 0
            else:
                delta_seconds = (returned_expiry_utc - now).total_seconds()
                retry_after_seconds = max(1, math.ceil(delta_seconds))

            return RateLimitDecision(
                allowed=allowed,
                retry_after_seconds=retry_after_seconds,
            )

    def cleanup_expired(self, *, limit: int = 100) -> int:
        """Clean up expired rate limit buckets using bounded batching.

        Uses CTE subquery selecting expired rows with ORDER BY and FOR UPDATE SKIP LOCKED,
        and deletes only those rows. Returns count of deleted rows.
        """
        validated_limit = _validate_cleanup_limit(limit)

        with self._session.no_autoflush:
            table = AuthRateLimitBucket.__table__

            subquery = (
                select(table.c.kind, table.c.subject_digest)
                .where(table.c.expires_at <= func.clock_timestamp())
                .order_by(
                    table.c.expires_at.asc(),
                    table.c.kind.asc(),
                    table.c.subject_digest.asc(),
                )
                .limit(validated_limit)
                .with_for_update(skip_locked=True)
            ).cte("expired_keys")

            delete_stmt = (
                delete(table)
                .where(
                    tuple_(table.c.kind, table.c.subject_digest).in_(
                        select(subquery.c.kind, subquery.c.subject_digest)
                    )
                )
                .returning(table.c.kind, table.c.subject_digest)
            )

            result = self._session.execute(
                delete_stmt,
                execution_options={"autoflush": False},
            )
            deleted_keys = result.all()
            return len(deleted_keys)
