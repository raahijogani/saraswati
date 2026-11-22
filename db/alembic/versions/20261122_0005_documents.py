"""Uploaded document metadata schema foundation

Revision ID: 20261122_0005
Revises: 20261122_0004
Create Date: 2026-11-22 11:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "20261122_0005"
down_revision: Union[str, None] = "20261122_0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("media_type", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256_digest", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_documents_owner_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.UniqueConstraint("owner_id", "id", name="uq_documents_owner_id_id"),
        sa.UniqueConstraint("owner_id", "display_name", name="uq_documents_owner_id_display_name"),
        sa.CheckConstraint(
            "media_type IN ('application/pdf', 'text/plain', 'text/markdown')",
            name="ck_documents_media_type",
        ),
        sa.CheckConstraint(
            "byte_size >= 1 AND byte_size <= 9223372036854775807",
            name="ck_documents_byte_size_range",
        ),
        sa.CheckConstraint(
            "sha256_digest ~ '^[a-f0-9]{64}$'",
            name="ck_documents_sha256_digest_format",
        ),
        sa.CheckConstraint(
            "length(display_name) >= 1 AND length(display_name) <= 255",
            name="ck_documents_display_name_length",
        ),
        sa.CheckConstraint(
            "length(storage_key) >= 1 AND length(storage_key) <= 1024",
            name="ck_documents_storage_key_length",
        ),
        sa.CheckConstraint(
            "display_name !~ '[[:cntrl:]]' "
            "AND display_name !~ '[[:space:]]$' "
            "AND display_name !~ '^[[:space:]]' "
            "AND display_name !~ '^[.]' "
            "AND display_name !~ '[.]$' "
            "AND display_name !~ '[/\\\\:*?\"<>|]'",
            name="ck_documents_display_name_safe",
        ),
        sa.CheckConstraint(
            "storage_key !~ '[[:cntrl:][:space:]]' "
            "AND storage_key !~ '(^|/|\\\\)[.][.]($|/|\\\\)' "
            "AND storage_key !~ '(^[/\\\\])|([/\\\\]$)'",
            name="ck_documents_storage_key_safe",
        ),
    )
    op.create_index("ix_documents_owner_id", "documents", ["owner_id"], unique=False)
    op.create_index("ix_documents_owner_created_at", "documents", ["owner_id", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_documents_owner_created_at", table_name="documents")
    op.drop_index("ix_documents_owner_id", table_name="documents")
    op.drop_table("documents")
