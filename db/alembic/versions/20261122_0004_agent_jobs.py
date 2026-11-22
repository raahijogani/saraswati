"""Agent jobs schema foundation

Revision ID: 20261122_0004
Revises: 20261113_0003
Create Date: 2026-11-22 10:50:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "20261122_0004"
down_revision: Union[str, None] = "20261113_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "agent_jobs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), server_default=sa.text("'queued'"), nullable=False),
        sa.Column("max_turns", sa.Integer(), nullable=False),
        sa.Column("max_requested_output_tokens", sa.Integer(), nullable=False),
        sa.Column("turns_reserved", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("requested_output_tokens_reserved", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("result_metadata", postgresql.JSONB(astext_type=sa.Text(), none_as_null=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_agent_jobs_owner_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_jobs"),
        sa.UniqueConstraint("owner_id", "id", name="uq_agent_jobs_owner_id_id"),
        sa.CheckConstraint(
            "role IN ('planner', 'prober', 'teacher', 'assessor')",
            name="ck_agent_jobs_role",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_agent_jobs_status",
        ),
        sa.CheckConstraint(
            "max_turns >= 1 AND max_turns <= 10000",
            name="ck_agent_jobs_max_turns_range",
        ),
        sa.CheckConstraint(
            "max_requested_output_tokens >= 1 AND max_requested_output_tokens <= 10000000",
            name="ck_agent_jobs_max_requested_output_tokens_range",
        ),
        sa.CheckConstraint(
            "turns_reserved >= 0 AND turns_reserved <= max_turns",
            name="ck_agent_jobs_turns_reserved_range",
        ),
        sa.CheckConstraint(
            "requested_output_tokens_reserved >= turns_reserved AND requested_output_tokens_reserved <= max_requested_output_tokens",
            name="ck_agent_jobs_requested_output_tokens_reserved_range",
        ),
        sa.CheckConstraint(
            "finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at",
            name="ck_agent_jobs_finished_at_after_started_at",
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR error_code ~ '^[a-z0-9_.-]{1,64}$'",
            name="ck_agent_jobs_error_code_format",
        ),
        sa.CheckConstraint(
            "result_metadata IS NULL OR jsonb_typeof(result_metadata) IN ('object', 'null')",
            name="ck_agent_jobs_result_metadata_object",
        ),
    )
    op.create_index("ix_agent_jobs_owner_id", "agent_jobs", ["owner_id"], unique=False)
    op.create_index("ix_agent_jobs_owner_status", "agent_jobs", ["owner_id", "status"], unique=False)
    op.create_index("ix_agent_jobs_owner_created_at", "agent_jobs", ["owner_id", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_agent_jobs_owner_created_at", table_name="agent_jobs")
    op.drop_index("ix_agent_jobs_owner_status", table_name="agent_jobs")
    op.drop_index("ix_agent_jobs_owner_id", table_name="agent_jobs")
    op.drop_table("agent_jobs")
