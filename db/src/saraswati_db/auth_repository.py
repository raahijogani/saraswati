"""Authentication repository providing bounded persistence primitives.

Enforces:
- Caller owns transaction lifecycle (commit, rollback, close). The repository
  may flush to detect constraint violations, but never commits, rolls back, or closes.
- Pure detached frozen dataclass returns with zero ORM leakage.
- Sensitive credential protection: password hashes never escape into public objects
  or representation strings; session token digests are never exposed in snapshots.
- Strict input validation before any SQL execution with constant, sanitized error messages.
- Single-account bootstrap primitive guarded by PostgreSQL row-level locks and
  singleton lifecycle tracking.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.models import User


# =============================================================================
# Errors
# =============================================================================

class AuthRepositoryError(ValueError):
    """Base exception for authentication repository errors."""
    pass


class AuthBootstrapClosedError(AuthRepositoryError):
    """Raised when bootstrap is attempted but bootstrap is already closed."""
    pass


class AuthStateError(AuthRepositoryError):
    """Raised when authentication state is invalid or inconsistent."""
    pass


# =============================================================================
# Snapshots / Return Data Classes
# =============================================================================

@dataclass(frozen=True)
class AuthPrincipal:
    """Authenticated principal identity projection."""
    user_id: UUID
    username: str


@dataclass(frozen=True)
class CredentialSnapshot:
    """Internal credential record for password verification.

    Never exposed to public or HTTP responses. password_hash is omitted from repr.
    """
    user_id: UUID
    username: str
    password_hash: str = field(repr=False)


@dataclass(frozen=True)
class SessionSnapshot:
    """Detached session record snapshot.

    Never exposes token_digest.
    """
    id: UUID
    user_id: UUID
    created_at: datetime
    expires_at: datetime
    revoked_at: Optional[datetime] = None


# =============================================================================
# Input Validation Helpers
# =============================================================================

_USERNAME_REGEX = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,63}$")
_TOKEN_DIGEST_REGEX = re.compile(r"^[0-9a-f]{64}$")


def _validate_username(value: Any) -> str:
    if type(value) is not str or not _USERNAME_REGEX.fullmatch(value):
        raise AuthRepositoryError("Invalid username format")
    return value


def _validate_password_hash(value: Any) -> str:
    if type(value) is not str or not (32 <= len(value) <= 512):
        raise AuthRepositoryError("Invalid password hash format")
    return value


def _validate_token_digest(value: Any) -> str:
    if type(value) is not str or not _TOKEN_DIGEST_REGEX.fullmatch(value):
        raise AuthRepositoryError("Invalid token digest format")
    return value


def _validate_user_id(value: Any) -> UUID:
    if type(value) is not UUID:
        raise AuthRepositoryError("Invalid user ID")
    return value


def _validate_expires_at(value: Any) -> datetime:
    if type(value) is bool or not isinstance(value, datetime):
        raise AuthRepositoryError("Invalid expiration datetime")
    try:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timezone required")
        dt_utc = value.astimezone(timezone.utc)
    except Exception:
        raise AuthRepositoryError("Invalid expiration datetime or timezone") from None
    return dt_utc


# =============================================================================
# Repository
# =============================================================================

class AuthRepository:
    """Repository managing authentication persistence primitives."""

    def __init__(self, session: Session) -> None:
        if session is None or not (isinstance(session, Session) or hasattr(session, "execute")):
            raise AuthRepositoryError("Session must be an active SQLAlchemy Session")
        self.session = session

    def is_bootstrap_available(self) -> bool:
        """Check whether initial operator bootstrap is available.

        Nonlocking/advisory check. Must re-verify under row lock during mutation.
        Fails closed with AuthStateError if the bootstrap singleton row is missing.
        Returns True only if completed_at is None and no AuthCredential rows exist.
        """
        stmt = (
            select(AuthBootstrapState)
            .where(AuthBootstrapState.id == 1)
            .execution_options(populate_existing=True)
        )
        state = self.session.execute(
            stmt, execution_options={"populate_existing": True}
        ).scalar_one_or_none()
        if state is None:
            raise AuthStateError("Bootstrap state row is missing")

        if state.completed_at is not None:
            return False

        has_credentials = self.session.scalar(
            select(select(AuthCredential.user_id).exists())
        )
        if has_credentials:
            return False

        return True

    def bootstrap_account(self, username: str, password_hash: str) -> AuthPrincipal:
        """Create the initial operator account under singleton row lock.

        Validates inputs, acquires the singleton row lock with populate_existing=True,
        verifies eligibility, creates User and AuthCredential rows, sets completed_at,
        and flushes within caller transaction.
        """
        val_username = _validate_username(username)
        val_password_hash = _validate_password_hash(password_hash)

        stmt = (
            select(AuthBootstrapState)
            .where(AuthBootstrapState.id == 1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        state = self.session.execute(
            stmt, execution_options={"populate_existing": True}
        ).scalar_one_or_none()

        if state is None:
            raise AuthStateError("Bootstrap state row is missing")

        if state.completed_at is not None:
            raise AuthBootstrapClosedError("Bootstrap is closed")

        has_credentials = self.session.scalar(
            select(select(AuthCredential.user_id).exists())
        )
        if has_credentials:
            raise AuthStateError(
                "Bootstrap state is inconsistent: credentials exist while bootstrap is open"
            )

        user = User(id=uuid.uuid4())
        self.session.add(user)

        cred = AuthCredential(
            user_id=user.id,
            username=val_username,
            password_hash=val_password_hash,
        )
        self.session.add(cred)

        now_utc = self.session.scalar(select(func.clock_timestamp()))
        state.completed_at = now_utc

        self.session.flush()

        return AuthPrincipal(user_id=user.id, username=val_username)

    def get_credential(self, username: str) -> Optional[CredentialSnapshot]:
        """Look up credential snapshot by canonical username.

        Returns None if not found. Password hash is only returned inside the
        internal CredentialSnapshot.
        """
        val_username = _validate_username(username)

        stmt = select(AuthCredential).where(AuthCredential.username == val_username)
        cred = self.session.scalar(stmt)
        if cred is None:
            return None

        return CredentialSnapshot(
            user_id=cred.user_id,
            username=cred.username,
            password_hash=cred.password_hash,
        )

    def create_session(
        self,
        user_id: UUID,
        token_digest: str,
        expires_at: datetime,
    ) -> SessionSnapshot:
        """Create a new authenticated session for a user.

        Requires corresponding AuthCredential to exist. Validates that expires_at
        is strictly after the current database wall-clock time.
        Flushes and returns a detached SessionSnapshot without token_digest.
        """
        val_user_id = _validate_user_id(user_id)
        val_digest = _validate_token_digest(token_digest)
        val_expires_at = _validate_expires_at(expires_at)

        cred_exists = self.session.scalar(
            select(
                select(AuthCredential.user_id)
                .where(AuthCredential.user_id == val_user_id)
                .exists()
            )
        )
        if not cred_exists:
            raise AuthRepositoryError("User credential required")

        db_now = self.session.scalar(select(func.clock_timestamp()))
        if db_now is None or val_expires_at <= db_now:
            raise AuthRepositoryError("Session expiration must be in the future")

        session_obj = AuthSession(
            id=uuid.uuid4(),
            user_id=val_user_id,
            token_digest=val_digest,
            expires_at=val_expires_at,
        )
        self.session.add(session_obj)
        self.session.flush()

        return SessionSnapshot(
            id=session_obj.id,
            user_id=session_obj.user_id,
            created_at=session_obj.created_at,
            expires_at=session_obj.expires_at,
            revoked_at=session_obj.revoked_at,
        )

    def resolve_session(self, token_digest: str) -> Optional[AuthPrincipal]:
        """Resolve a session token digest to its authenticated principal.

        Validates token digest, uses explicit column projection joining AuthSession
        to AuthCredential, and verifies unrevoked and not expired against PostgreSQL
        wall-clock (clock_timestamp).
        Never returns password hash or user profile payloads.
        """
        val_digest = _validate_token_digest(token_digest)

        stmt = (
            select(AuthCredential.user_id, AuthCredential.username)
            .join(AuthSession, AuthSession.user_id == AuthCredential.user_id)
            .where(
                AuthSession.token_digest == val_digest,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > func.clock_timestamp(),
            )
        )
        row = self.session.execute(stmt).first()
        if row is None:
            return None

        return AuthPrincipal(user_id=row.user_id, username=row.username)

    def revoke_session(self, token_digest: str) -> bool:
        """Revoke a session by token digest.

        Sets revoked_at to server wall-clock time if currently unrevoked.
        Returns True if newly revoked, False if missing or already revoked.
        Preserves original revocation timestamp if already revoked.
        """
        val_digest = _validate_token_digest(token_digest)

        stmt = (
            update(AuthSession)
            .where(
                AuthSession.token_digest == val_digest,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=func.clock_timestamp())
        )
        result = self.session.execute(stmt)
        self.session.flush()
        return result.rowcount > 0
