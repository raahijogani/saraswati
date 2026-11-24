"""Planning job state and checkpoint schema foundation

Revision ID: 20261123_0009
Revises: 20261123_0008
Create Date: 2026-11-23 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "20261123_0009"
down_revision: Union[str, None] = "20261123_0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "planning_job_states",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("status", sa.String(length=32), server_default=sa.text("'queued'"), nullable=False),
        sa.Column(
            "current_stage",
            sa.String(length=32),
            server_default=sa.text("'target_resolution'"),
            nullable=False,
        ),
        sa.Column("topic", sa.String(length=512), nullable=False),
        sa.Column("target_concept_id", sa.UUID(), nullable=True),
        sa.Column("target_concept_key", sa.String(length=128), nullable=True),
        sa.Column("target_concept_title", sa.String(length=256), nullable=True),
        sa.Column("stop_reason", sa.String(length=64), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=256), nullable=True),
        sa.Column(
            "progress",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "checkpoint_data",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=True,
        ),
        sa.Column("serialized_state", sa.Text(), nullable=True),
        sa.Column(
            "planning_metadata",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_planning_job_states"),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_planning_job_states_owner_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "job_id"],
            ["agent_jobs.owner_id", "agent_jobs.id"],
            name="fk_planning_job_states_job",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("owner_id", "id", name="uq_planning_job_states_owner_id_id"),
        sa.UniqueConstraint("owner_id", "job_id", name="uq_planning_job_states_owner_job"),
        sa.UniqueConstraint("job_id", name="uq_planning_job_states_job_id"),
        sa.CheckConstraint(
            "version >= 1 AND version <= 1000000",
            name="ck_planning_job_states_version_range",
        ),
        sa.CheckConstraint(
            "schema_version = 1",
            name="ck_planning_job_states_schema_version",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'paused', 'completed', 'failed', 'cancelled')",
            name="ck_planning_job_states_status",
        ),
        sa.CheckConstraint(
            "current_stage IN ('target_resolution', 'frontier_expansion', 'knowledge_boundary', 'pruning', 'finalization')",
            name="ck_planning_job_states_stage",
        ),
        sa.CheckConstraint(
            "length(topic) >= 1 AND length(topic) <= 512",
            name="ck_planning_job_states_topic_length",
        ),
        sa.CheckConstraint(
            "target_concept_title IS NULL OR (length(target_concept_title) >= 1 AND length(target_concept_title) <= 256)",
            name="ck_planning_job_states_title_length",
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR error_code ~ '^[a-z0-9_.-]{1,64}$'",
            name="ck_planning_job_states_error_code",
        ),
        sa.CheckConstraint(
            "error_message IS NULL OR length(error_message) <= 256",
            name="ck_planning_job_states_error_msg",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(progress) = 'object'",
            name="ck_planning_job_states_progress_object",
        ),
        sa.CheckConstraint(
            "checkpoint_data IS NULL OR jsonb_typeof(checkpoint_data) IN ('object', 'null')",
            name="ck_planning_job_states_checkpoint_object",
        ),
        sa.CheckConstraint(
            "planning_metadata IS NULL OR jsonb_typeof(planning_metadata) IN ('object', 'null')",
            name="ck_planning_job_states_metadata_object",
        ),
        sa.CheckConstraint(
            "serialized_state IS NULL OR length(serialized_state) <= 65536",
            name="ck_planning_job_states_serialized_length",
        ),
    )
    op.create_index("ix_planning_job_states_owner_id", "planning_job_states", ["owner_id"], unique=False)
    op.create_index("ix_planning_job_states_owner_job", "planning_job_states", ["owner_id", "job_id"], unique=False)
    op.create_index("ix_planning_job_states_owner_status", "planning_job_states", ["owner_id", "status"], unique=False)
    op.create_index("ix_planning_job_states_owner_created_at", "planning_job_states", ["owner_id", "created_at"], unique=False)
    op.create_index("ix_planning_job_states_owner_updated_at", "planning_job_states", ["owner_id", "updated_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_planning_job_states_owner_updated_at", table_name="planning_job_states")
    op.drop_index("ix_planning_job_states_owner_created_at", table_name="planning_job_states")
    op.drop_index("ix_planning_job_states_owner_status", table_name="planning_job_states")
    op.drop_index("ix_planning_job_states_owner_job", table_name="planning_job_states")
    op.drop_index("ix_planning_job_states_owner_id", table_name="planning_job_states")
    op.drop_table("planning_job_states")
