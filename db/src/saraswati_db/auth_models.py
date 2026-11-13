"""SQLAlchemy models for Saraswati authentication schema foundation."""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from saraswati_db.models import Base, User


class AuthCredential(Base):
    """User authentication credential storing username and password hash."""

    __tablename__ = "auth_credentials"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    username: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    password_hash: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    user: Mapped["User"] = relationship("User")

    __table_args__ = (
        CheckConstraint(
            "username ~ '^[a-z0-9][a-z0-9_.-]{2,63}$'",
            name="ck_auth_credentials_username_format",
        ),
        CheckConstraint(
            "length(password_hash) >= 32 AND length(password_hash) <= 512",
            name="ck_auth_credentials_password_hash_length",
        ),
        UniqueConstraint("username", name="uq_auth_credentials_username"),
    )

    def __repr__(self) -> str:
        return (
            f"<AuthCredential(user_id={self.user_id!r}, "
            f"username={self.username!r}, "
            f"created_at={self.created_at!r}, "
            f"updated_at={self.updated_at!r})>"
        )


class AuthSession(Base):
    """Authenticated user session token digest record."""

    __tablename__ = "auth_sessions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_digest: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    user: Mapped["User"] = relationship("User")

    __table_args__ = (
        CheckConstraint(
            "token_digest ~ '^[0-9a-f]{64}$'",
            name="ck_auth_sessions_token_digest_format",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_auth_sessions_expires_at_after_created_at",
        ),
        UniqueConstraint("token_digest", name="uq_auth_sessions_token_digest"),
        Index("ix_auth_sessions_user_id", "user_id"),
        Index("ix_auth_sessions_expires_at", "expires_at"),
    )

    def __repr__(self) -> str:
        return (
            f"<AuthSession(id={self.id!r}, "
            f"user_id={self.user_id!r}, "
            f"expires_at={self.expires_at!r}, "
            f"revoked_at={self.revoked_at!r})>"
        )


class AuthBootstrapState(Base):
    """Singleton state tracking whether initial bootstrap setup is completed."""

    __tablename__ = "auth_bootstrap_state"

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="ck_auth_bootstrap_state_single_row"),
    )

    def __repr__(self) -> str:
        return f"<AuthBootstrapState(id={self.id!r}, completed_at={self.completed_at!r})>"
