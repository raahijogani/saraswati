"""Auth rate limits schema

Revision ID: 20261113_0003
Revises: 20261113_0002
Create Date: 2026-11-13 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "20261113_0003"
down_revision: Union[str, None] = "20261113_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "auth_rate_limit_buckets",
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("subject_digest", sa.String(length=64), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), server_default=sa.text("clock_timestamp()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("kind", "subject_digest", name="pk_auth_rate_limit_buckets"),
        sa.CheckConstraint(
            "kind IN ('global', 'peer', 'username')",
            name="ck_auth_rate_limit_buckets_kind",
        ),
        sa.CheckConstraint(
            "subject_digest ~ '^[0-9a-f]{64}$'",
            name="ck_auth_rate_limit_buckets_subject_digest_format",
        ),
        sa.CheckConstraint(
            "attempt_count >= 1 AND attempt_count <= 10001",
            name="ck_auth_rate_limit_buckets_attempt_count_range",
        ),
        sa.CheckConstraint(
            "expires_at > window_started_at",
            name="ck_auth_rate_limit_buckets_expires_at_after_window_started_at",
        ),
    )
    op.create_index(
        "ix_auth_rate_limit_buckets_expires_at",
        "auth_rate_limit_buckets",
        ["expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_auth_rate_limit_buckets_expires_at", table_name="auth_rate_limit_buckets")
    op.drop_table("auth_rate_limit_buckets")
