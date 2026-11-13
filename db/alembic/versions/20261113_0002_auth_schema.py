"""Auth schema foundation

Revision ID: 20261113_0002
Revises: 20261112_0001
Create Date: 2026-11-13 15:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "20261113_0002"
down_revision: Union[str, None] = "20261112_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create auth_credentials table
    op.create_table(
        "auth_credentials",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("password_hash", sa.String(length=512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "username ~ '^[a-z0-9][a-z0-9_.-]{2,63}$'",
            name="ck_auth_credentials_username_format",
        ),
        sa.CheckConstraint(
            "length(password_hash) >= 32 AND length(password_hash) <= 512",
            name="ck_auth_credentials_password_hash_length",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_auth_credentials_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", name="pk_auth_credentials"),
        sa.UniqueConstraint("username", name="uq_auth_credentials_username"),
    )

    # 2. Create auth_sessions table
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "token_digest ~ '^[0-9a-f]{64}$'",
            name="ck_auth_sessions_token_digest_format",
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name="ck_auth_sessions_expires_at_after_created_at",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_auth_sessions_user_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_auth_sessions"),
        sa.UniqueConstraint("token_digest", name="uq_auth_sessions_token_digest"),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"], unique=False)
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"], unique=False)

    # 3. Create auth_bootstrap_state table
    op.create_table(
        "auth_bootstrap_state",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_auth_bootstrap_state_single_row"),
        sa.PrimaryKeyConstraint("id", name="pk_auth_bootstrap_state"),
    )

    # 4. Seed ONE bootstrap row: id=1, completed_at=NULL
    op.execute("INSERT INTO auth_bootstrap_state (id, completed_at) VALUES (1, NULL);")


def downgrade() -> None:
    # Drop new tables in reverse dependency order
    op.drop_table("auth_sessions")
    op.drop_table("auth_credentials")
    op.drop_table("auth_bootstrap_state")
