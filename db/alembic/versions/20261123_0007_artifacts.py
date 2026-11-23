"""Artifacts metadata and provenance schema foundation

Revision ID: 20261123_0007
Revises: 20261122_0006
Create Date: 2026-11-23 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "20261123_0007"
down_revision: Union[str, None] = "20261122_0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "artifacts",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("artifact_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("concept_id", sa.UUID(), nullable=True),
        sa.Column("session_id", sa.UUID(), nullable=True),
        sa.Column("lesson_plan_id", sa.UUID(), nullable=True),
        sa.Column("artifact_kind", sa.String(length=32), nullable=False),
        sa.Column("media_type", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256_digest", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column("source_type", sa.String(length=32), server_default=sa.text("'generated'"), nullable=False),
        sa.Column(
            "source_citation_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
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
            name="fk_artifacts_owner_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_artifacts_concept",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "lesson_plan_id"],
            ["lesson_plans.owner_id", "lesson_plans.id"],
            name="fk_artifacts_lesson_plan",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_artifacts"),
        sa.UniqueConstraint("owner_id", "id", name="uq_artifacts_owner_id_id"),
        sa.UniqueConstraint("owner_id", "artifact_id", "version", name="uq_artifacts_owner_artifact_version"),
        sa.CheckConstraint(
            "version >= 1 AND version <= 1000000",
            name="ck_artifacts_version_range",
        ),
        sa.CheckConstraint(
            "artifact_kind IN ('document', 'diagram', 'demonstration', 'visualization', 'exercise', 'notes', 'interactive_demonstration', 'animated_visualization', 'code')",
            name="ck_artifacts_artifact_kind",
        ),
        sa.CheckConstraint(
            "media_type IN ('application/pdf', 'text/plain', 'text/markdown', 'text/html', 'application/json', 'image/svg+xml', 'image/png', 'image/jpeg', 'image/webp')",
            name="ck_artifacts_media_type",
        ),
        sa.CheckConstraint(
            "byte_size >= 1 AND byte_size <= 9223372036854775807",
            name="ck_artifacts_byte_size_range",
        ),
        sa.CheckConstraint(
            "sha256_digest ~ '^[a-f0-9]{64}$'",
            name="ck_artifacts_sha256_digest_format",
        ),
        sa.CheckConstraint(
            "length(storage_key) >= 1 AND length(storage_key) <= 1024",
            name="ck_artifacts_storage_key_length",
        ),
        sa.CheckConstraint(
            "storage_key !~ '[[:cntrl:][:space:]]' "
            "AND storage_key !~ '(^|/|\\\\)[.][.]($|/|\\\\)' "
            "AND storage_key !~ '(^[/\\\\])|([/\\\\]$)'",
            name="ck_artifacts_storage_key_safe",
        ),
        sa.CheckConstraint(
            "source_type IN ('generated', 'uploaded')",
            name="ck_artifacts_source_type",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(source_citation_ids) = 'array'",
            name="ck_artifacts_source_citation_ids_array",
        ),
        sa.CheckConstraint(
            "metadata IS NULL OR jsonb_typeof(metadata) IN ('object', 'null')",
            name="ck_artifacts_metadata_object",
        ),
    )
    op.create_index("ix_artifacts_owner_id", "artifacts", ["owner_id"], unique=False)
    op.create_index("ix_artifacts_owner_artifact_id", "artifacts", ["owner_id", "artifact_id"], unique=False)
    op.create_index("ix_artifacts_owner_artifact_version", "artifacts", ["owner_id", "artifact_id", "version"], unique=False)
    op.create_index("ix_artifacts_owner_concept_id", "artifacts", ["owner_id", "concept_id"], unique=False)
    op.create_index("ix_artifacts_owner_session_id", "artifacts", ["owner_id", "session_id"], unique=False)
    op.create_index("ix_artifacts_owner_created_at", "artifacts", ["owner_id", "created_at"], unique=False)
    op.create_index("ix_artifacts_owner_kind", "artifacts", ["owner_id", "artifact_kind"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_artifacts_owner_kind", table_name="artifacts")
    op.drop_index("ix_artifacts_owner_created_at", table_name="artifacts")
    op.drop_index("ix_artifacts_owner_session_id", table_name="artifacts")
    op.drop_index("ix_artifacts_owner_concept_id", table_name="artifacts")
    op.drop_index("ix_artifacts_owner_artifact_version", table_name="artifacts")
    op.drop_index("ix_artifacts_owner_artifact_id", table_name="artifacts")
    op.drop_index("ix_artifacts_owner_id", table_name="artifacts")
    op.drop_table("artifacts")
