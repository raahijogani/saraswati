"""Agent shared states and messages schema foundation

Revision ID: 20261123_0008
Revises: 20261123_0007
Create Date: 2026-11-23 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "20261123_0008"
down_revision: Union[str, None] = "20261123_0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. agent_shared_states
    op.create_table(
        "agent_shared_states",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("concept_id", sa.UUID(), nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("state_key", sa.String(length=64), server_default=sa.text("'default'"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("observation_type", sa.String(length=32), server_default=sa.text("'observation'"), nullable=False),
        sa.Column("summary", sa.String(length=1024), nullable=False),
        sa.Column(
            "state_reference",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=True,
        ),
        sa.Column(
            "history",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_agent_shared_states_owner_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_agent_shared_states_concept",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "job_id"],
            ["agent_jobs.owner_id", "agent_jobs.id"],
            name="fk_agent_shared_states_job",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_shared_states"),
        sa.UniqueConstraint("owner_id", "id", name="uq_agent_shared_states_owner_id_id"),
        sa.UniqueConstraint("owner_id", "concept_id", "state_key", name="uq_agent_shared_states_owner_concept_key"),
        sa.CheckConstraint(
            "version >= 1 AND version <= 1000000",
            name="ck_agent_shared_states_version_range",
        ),
        sa.CheckConstraint(
            "observation_type IN ('observation', 'misconception', 'prerequisite_gap', 'mastery_signal', 'reasoning_summary', 'recommendation')",
            name="ck_agent_shared_states_observation_type",
        ),
        sa.CheckConstraint(
            "length(summary) >= 1 AND length(summary) <= 1024",
            name="ck_agent_shared_states_summary_length",
        ),
        sa.CheckConstraint(
            "length(state_key) >= 1 AND length(state_key) <= 64 AND state_key ~ '^[a-z0-9_.-]+$'",
            name="ck_agent_shared_states_state_key_format",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(state_reference) = 'object'",
            name="ck_agent_shared_states_state_reference_object",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(history) = 'array'",
            name="ck_agent_shared_states_history_array",
        ),
        sa.CheckConstraint(
            "metadata IS NULL OR jsonb_typeof(metadata) IN ('object', 'null')",
            name="ck_agent_shared_states_metadata_object",
        ),
    )
    op.create_index("ix_agent_shared_states_owner_id", "agent_shared_states", ["owner_id"], unique=False)
    op.create_index("ix_agent_shared_states_owner_concept", "agent_shared_states", ["owner_id", "concept_id"], unique=False)
    op.create_index("ix_agent_shared_states_owner_job", "agent_shared_states", ["owner_id", "job_id"], unique=False)
    op.create_index("ix_agent_shared_states_owner_updated_at", "agent_shared_states", ["owner_id", "updated_at"], unique=False)

    # 2. agent_messages
    op.create_table(
        "agent_messages",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("sender_job_id", sa.UUID(), nullable=False),
        sa.Column("sender_role", sa.String(length=32), nullable=False),
        sa.Column("recipient_role", sa.String(length=32), nullable=True),
        sa.Column("recipient_job_id", sa.UUID(), nullable=True),
        sa.Column("concept_id", sa.UUID(), nullable=True),
        sa.Column("state_id", sa.UUID(), nullable=True),
        sa.Column("message_type", sa.String(length=32), server_default=sa.text("'observation'"), nullable=False),
        sa.Column("status", sa.String(length=32), server_default=sa.text("'unread'"), nullable=False),
        sa.Column("summary", sa.String(length=1024), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_agent_messages_owner_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "sender_job_id"],
            ["agent_jobs.owner_id", "agent_jobs.id"],
            name="fk_agent_messages_sender_job",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "recipient_job_id"],
            ["agent_jobs.owner_id", "agent_jobs.id"],
            name="fk_agent_messages_recipient_job",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_agent_messages_concept",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "state_id"],
            ["agent_shared_states.owner_id", "agent_shared_states.id"],
            name="fk_agent_messages_state",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_messages"),
        sa.UniqueConstraint("owner_id", "id", name="uq_agent_messages_owner_id_id"),
        sa.CheckConstraint(
            "sender_role IN ('planner', 'prober', 'teacher', 'assessor')",
            name="ck_agent_messages_sender_role",
        ),
        sa.CheckConstraint(
            "recipient_role IS NULL OR recipient_role IN ('planner', 'prober', 'teacher', 'assessor', 'all')",
            name="ck_agent_messages_recipient_role",
        ),
        sa.CheckConstraint(
            "recipient_role IS NOT NULL OR recipient_job_id IS NOT NULL",
            name="ck_agent_messages_has_recipient",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'unread', 'read', 'acknowledged', 'archived')",
            name="ck_agent_messages_status",
        ),
        sa.CheckConstraint(
            "message_type IN ('observation', 'query', 'response', 'handoff', 'coordination')",
            name="ck_agent_messages_message_type",
        ),
        sa.CheckConstraint(
            "length(summary) >= 1 AND length(summary) <= 1024",
            name="ck_agent_messages_summary_length",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object'",
            name="ck_agent_messages_payload_object",
        ),
        sa.CheckConstraint(
            "metadata IS NULL OR jsonb_typeof(metadata) IN ('object', 'null')",
            name="ck_agent_messages_metadata_object",
        ),
    )
    op.create_index("ix_agent_messages_owner_id", "agent_messages", ["owner_id"], unique=False)
    op.create_index("ix_agent_messages_owner_recipient_role", "agent_messages", ["owner_id", "recipient_role"], unique=False)
    op.create_index("ix_agent_messages_owner_recipient_job", "agent_messages", ["owner_id", "recipient_job_id"], unique=False)
    op.create_index("ix_agent_messages_owner_sender_job", "agent_messages", ["owner_id", "sender_job_id"], unique=False)
    op.create_index("ix_agent_messages_owner_status", "agent_messages", ["owner_id", "status"], unique=False)
    op.create_index("ix_agent_messages_owner_concept_id", "agent_messages", ["owner_id", "concept_id"], unique=False)
    op.create_index("ix_agent_messages_owner_created_at", "agent_messages", ["owner_id", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_agent_messages_owner_created_at", table_name="agent_messages")
    op.drop_index("ix_agent_messages_owner_concept_id", table_name="agent_messages")
    op.drop_index("ix_agent_messages_owner_status", table_name="agent_messages")
    op.drop_index("ix_agent_messages_owner_sender_job", table_name="agent_messages")
    op.drop_index("ix_agent_messages_owner_recipient_job", table_name="agent_messages")
    op.drop_index("ix_agent_messages_owner_recipient_role", table_name="agent_messages")
    op.drop_index("ix_agent_messages_owner_id", table_name="agent_messages")
    op.drop_table("agent_messages")

    op.drop_index("ix_agent_shared_states_owner_updated_at", table_name="agent_shared_states")
    op.drop_index("ix_agent_shared_states_owner_job", table_name="agent_shared_states")
    op.drop_index("ix_agent_shared_states_owner_concept", table_name="agent_shared_states")
    op.drop_index("ix_agent_shared_states_owner_id", table_name="agent_shared_states")
    op.drop_table("agent_shared_states")
