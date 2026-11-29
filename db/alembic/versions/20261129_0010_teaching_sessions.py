"""Owner-scoped teaching session storage.

Revision ID: 20261129_0010
Revises: 20261123_0009
Create Date: 2026-11-29 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20261129_0010"
down_revision: Union[str, None] = "20261123_0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "teaching_sessions",
        sa.Column(
            "id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("plan_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False
        ),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("state_json", sa.Text(), nullable=False),
        sa.Column(
            "checkpoint_data",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=True,
        ),
        sa.Column(
            "session_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_teaching_sessions"),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_teaching_sessions_owner_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "plan_id"],
            ["lesson_plans.owner_id", "lesson_plans.id"],
            name="fk_teaching_sessions_plan",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "owner_id", "id", name="uq_teaching_sessions_owner_id_id"
        ),
        sa.CheckConstraint(
            "version >= 1 AND version <= 1000000",
            name="ck_teaching_sessions_version_range",
        ),
        sa.CheckConstraint(
            "schema_version = 1", name="ck_teaching_sessions_schema_version"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'completed', 'cancelled', 'failed')",
            name="ck_teaching_sessions_status",
        ),
        sa.CheckConstraint(
            "length(state_json) >= 1 AND length(state_json) <= 262144",
            name="ck_teaching_sessions_state_size",
        ),
        sa.CheckConstraint(
            "checkpoint_data IS NULL OR jsonb_typeof(checkpoint_data) = 'object'",
            name="ck_teaching_sessions_checkpoint_object",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(session_metadata) = 'object'",
            name="ck_teaching_sessions_metadata_object",
        ),
    )
    op.create_index(
        "ix_teaching_sessions_owner_id", "teaching_sessions", ["owner_id"]
    )
    op.create_index(
        "ix_teaching_sessions_owner_plan",
        "teaching_sessions",
        ["owner_id", "plan_id"],
    )
    op.create_index(
        "ix_teaching_sessions_owner_status",
        "teaching_sessions",
        ["owner_id", "status"],
    )
    op.create_index(
        "ix_teaching_sessions_owner_updated_at",
        "teaching_sessions",
        ["owner_id", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_teaching_sessions_owner_updated_at", table_name="teaching_sessions"
    )
    op.drop_index("ix_teaching_sessions_owner_status", table_name="teaching_sessions")
    op.drop_index("ix_teaching_sessions_owner_plan", table_name="teaching_sessions")
    op.drop_index("ix_teaching_sessions_owner_id", table_name="teaching_sessions")
    op.drop_table("teaching_sessions")
