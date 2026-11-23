"""Document extraction jobs and immutable chunks schema foundation

Revision ID: 20261122_0006
Revises: 20261122_0005
Create Date: 2026-11-22 12:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "20261122_0006"
down_revision: Union[str, None] = "20261122_0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "document_extraction_jobs",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default=sa.text("'queued'"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("3"), nullable=False),
        sa.Column("total_chunks", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text(), none_as_null=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_document_extraction_jobs_owner_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_extraction_jobs_document_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_extraction_jobs"),
        sa.UniqueConstraint("owner_id", "id", name="uq_document_extraction_jobs_owner_id_id"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_document_extraction_jobs_status",
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND attempts <= max_attempts",
            name="ck_document_extraction_jobs_attempts_range",
        ),
        sa.CheckConstraint(
            "max_attempts >= 1 AND max_attempts <= 100",
            name="ck_document_extraction_jobs_max_attempts_range",
        ),
        sa.CheckConstraint(
            "total_chunks >= 0 AND total_chunks <= 100000",
            name="ck_document_extraction_jobs_total_chunks_range",
        ),
        sa.CheckConstraint(
            "started_at IS NULL OR started_at >= requested_at",
            name="ck_document_extraction_jobs_started_at_after_requested_at",
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR completed_at >= requested_at",
            name="ck_document_extraction_jobs_completed_at_after_requested_at",
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at",
            name="ck_document_extraction_jobs_completed_at_after_started_at",
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR error_code ~ '^[a-z0-9_.-]{1,64}$'",
            name="ck_document_extraction_jobs_error_code_format",
        ),
        sa.CheckConstraint(
            "metadata IS NULL OR jsonb_typeof(metadata) IN ('object', 'null')",
            name="ck_document_extraction_jobs_metadata_object",
        ),
    )
    op.create_index(
        "ix_document_extraction_jobs_owner_id",
        "document_extraction_jobs",
        ["owner_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_extraction_jobs_document_id",
        "document_extraction_jobs",
        ["document_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_extraction_jobs_owner_doc",
        "document_extraction_jobs",
        ["owner_id", "document_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_extraction_jobs_owner_status",
        "document_extraction_jobs",
        ["owner_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_document_extraction_jobs_owner_created_at",
        "document_extraction_jobs",
        ["owner_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_document_extraction_jobs_owner_requested_at",
        "document_extraction_jobs",
        ["owner_id", "requested_at"],
        unique=False,
    )

    op.create_table(
        "document_chunks",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("section", sa.String(length=500), nullable=True),
        sa.Column("start_char", sa.Integer(), nullable=True),
        sa.Column("end_char", sa.Integer(), nullable=True),
        sa.Column("citation_id", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_document_chunks_owner_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_chunks_document_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["document_extraction_jobs.id"],
            name="fk_document_chunks_job_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_chunks"),
        sa.UniqueConstraint("owner_id", "id", name="uq_document_chunks_owner_id_id"),
        sa.UniqueConstraint("job_id", "sequence_number", name="uq_document_chunks_job_sequence"),
        sa.UniqueConstraint("job_id", "citation_id", name="uq_document_chunks_job_citation_id"),
        sa.CheckConstraint(
            "sequence_number >= 0 AND sequence_number <= 1000000",
            name="ck_document_chunks_sequence_range",
        ),
        sa.CheckConstraint(
            "length(text) >= 1 AND length(text) <= 65536",
            name="ck_document_chunks_text_length",
        ),
        sa.CheckConstraint(
            "text !~ '^[[:space:]]*$'",
            name="ck_document_chunks_text_non_empty",
        ),
        sa.CheckConstraint(
            "page_number IS NULL OR (page_number >= 1 AND page_number <= 100000)",
            name="ck_document_chunks_page_number",
        ),
        sa.CheckConstraint(
            "section IS NULL OR (length(section) >= 1 AND length(section) <= 500)",
            name="ck_document_chunks_section_length",
        ),
        sa.CheckConstraint(
            "(start_char IS NULL AND end_char IS NULL) OR (start_char >= 0 AND end_char >= start_char)",
            name="ck_document_chunks_char_locators",
        ),
        sa.CheckConstraint(
            "length(citation_id) >= 1 AND length(citation_id) <= 255 AND citation_id !~ '[[:cntrl:][:space:]]'",
            name="ck_document_chunks_citation_id_format",
        ),
    )
    op.create_index("ix_document_chunks_owner_id", "document_chunks", ["owner_id"], unique=False)
    op.create_index("ix_document_chunks_document_id", "document_chunks", ["document_id"], unique=False)
    op.create_index("ix_document_chunks_job_id", "document_chunks", ["job_id"], unique=False)
    op.create_index("ix_document_chunks_job_seq", "document_chunks", ["job_id", "sequence_number"], unique=False)
    op.create_index("ix_document_chunks_job_citation", "document_chunks", ["job_id", "citation_id"], unique=False)
    op.create_index("ix_document_chunks_owner_doc", "document_chunks", ["owner_id", "document_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_document_chunks_owner_doc", table_name="document_chunks")
    op.drop_index("ix_document_chunks_job_citation", table_name="document_chunks")
    op.drop_index("ix_document_chunks_job_seq", table_name="document_chunks")
    op.drop_index("ix_document_chunks_job_id", table_name="document_chunks")
    op.drop_index("ix_document_chunks_document_id", table_name="document_chunks")
    op.drop_index("ix_document_chunks_owner_id", table_name="document_chunks")
    op.drop_table("document_chunks")

    op.drop_index("ix_document_extraction_jobs_owner_requested_at", table_name="document_extraction_jobs")
    op.drop_index("ix_document_extraction_jobs_owner_created_at", table_name="document_extraction_jobs")
    op.drop_index("ix_document_extraction_jobs_owner_status", table_name="document_extraction_jobs")
    op.drop_index("ix_document_extraction_jobs_owner_doc", table_name="document_extraction_jobs")
    op.drop_index("ix_document_extraction_jobs_document_id", table_name="document_extraction_jobs")
    op.drop_index("ix_document_extraction_jobs_owner_id", table_name="document_extraction_jobs")
    op.drop_table("document_extraction_jobs")
