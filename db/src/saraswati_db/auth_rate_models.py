"""SQLAlchemy models for Saraswati authentication rate limit schema."""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from saraswati_db.models import Base


class AuthRateLimitBucket(Base):
    """PostgreSQL-backed shared authentication attempt rate limit bucket."""

    __tablename__ = "auth_rate_limit_buckets"

    kind: Mapped[str] = mapped_column(
        String(16),
        primary_key=True,
        nullable=False,
    )
    subject_digest: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
        nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        server_default=text("1"),
        default=1,
        nullable=False,
    )
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.clock_timestamp(),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    __table_args__ = (
        PrimaryKeyConstraint("kind", "subject_digest", name="pk_auth_rate_limit_buckets"),
        CheckConstraint(
            "kind IN ('global', 'peer', 'username')",
            name="ck_auth_rate_limit_buckets_kind",
        ),
        CheckConstraint(
            "subject_digest ~ '^[0-9a-f]{64}$'",
            name="ck_auth_rate_limit_buckets_subject_digest_format",
        ),
        CheckConstraint(
            "attempt_count >= 1 AND attempt_count <= 10001",
            name="ck_auth_rate_limit_buckets_attempt_count_range",
        ),
        CheckConstraint(
            "expires_at > window_started_at",
            name="ck_auth_rate_limit_buckets_expires_at_after_window_started_at",
        ),
        Index("ix_auth_rate_limit_buckets_expires_at", "expires_at"),
    )

    def __repr__(self) -> str:
        # Even an unflushed, malformed instance must not echo supplied inputs.
        return "<AuthRateLimitBucket>"
