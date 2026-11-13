"""Initial schema foundation

Revision ID: 20261112_0001
Revises:
Create Date: 2026-11-12 19:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "20261112_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Create edge_type enum
    edge_type_enum = postgresql.ENUM(
        "prerequisite_of",
        "implies",
        "derived_from",
        "generalizes",
        "analogous_to",
        "applied_in",
        name="edge_type",
        create_type=False,
    )
    edge_type_enum.create(op.get_bind(), checkfirst=True)

    # 2. Create users table
    op.create_table(
        "users",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
    )

    # 3. Create concepts table
    op.create_table(
        "concepts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name="fk_concepts_owner_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_concepts"),
        sa.UniqueConstraint("owner_id", "id", name="uq_concepts_owner_id_id"),
    )
    op.create_index("ix_concepts_owner_id", "concepts", ["owner_id"], unique=False)

    # 4. Create concept_edges table
    op.create_table(
        "concept_edges",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("source_concept_id", sa.UUID(), nullable=False),
        sa.Column("target_concept_id", sa.UUID(), nullable=False),
        sa.Column(
            "edge_type",
            postgresql.ENUM(
                "prerequisite_of",
                "implies",
                "derived_from",
                "generalizes",
                "analogous_to",
                "applied_in",
                name="edge_type",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source_concept_id != target_concept_id", name="ck_concept_edges_no_self_loop"),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name="fk_concept_edges_owner_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["owner_id", "source_concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_concept_edges_source_concept",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "target_concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_concept_edges_target_concept",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_concept_edges"),
        sa.UniqueConstraint("owner_id", "source_concept_id", "target_concept_id", "edge_type", name="uq_concept_edges_unique_directed"),
    )
    op.create_index("ix_concept_edges_owner_id", "concept_edges", ["owner_id"], unique=False)
    op.create_index("ix_concept_edges_traversal_source", "concept_edges", ["owner_id", "source_concept_id"], unique=False)
    op.create_index("ix_concept_edges_traversal_target", "concept_edges", ["owner_id", "target_concept_id"], unique=False)

    # 5. Create lesson_plans table
    op.create_table(
        "lesson_plans",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("target_concept_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name="fk_lesson_plans_owner_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["owner_id", "target_concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_lesson_plans_target_concept",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_lesson_plans"),
        sa.UniqueConstraint("owner_id", "id", name="uq_lesson_plans_owner_id_id"),
    )
    op.create_index("ix_lesson_plans_owner_id", "lesson_plans", ["owner_id"], unique=False)
    op.create_index("ix_lesson_plans_owner_target", "lesson_plans", ["owner_id", "target_concept_id"], unique=False)

    # 6. Create lesson_plan_memberships table
    op.create_table(
        "lesson_plan_memberships",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("plan_id", sa.UUID(), nullable=False),
        sa.Column("concept_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name="fk_lesson_plan_memberships_owner_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["owner_id", "plan_id"],
            ["lesson_plans.owner_id", "lesson_plans.id"],
            name="fk_lesson_plan_memberships_plan",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_lesson_plan_memberships_concept",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_lesson_plan_memberships"),
        sa.UniqueConstraint("plan_id", "concept_id", name="uq_lesson_plan_memberships_plan_concept"),
    )
    op.create_index("ix_lesson_plan_memberships_owner_id", "lesson_plan_memberships", ["owner_id"], unique=False)
    op.create_index("ix_lesson_plan_memberships_plan_id", "lesson_plan_memberships", ["plan_id"], unique=False)
    op.create_index("ix_lesson_plan_memberships_concept_id", "lesson_plan_memberships", ["concept_id"], unique=False)

    # 7. Create learner_states table
    op.create_table(
        "learner_states",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("concept_id", sa.UUID(), nullable=False),
        sa.Column("dimensions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("history", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name="fk_learner_states_owner_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["owner_id", "concept_id"],
            ["concepts.owner_id", "concepts.id"],
            name="fk_learner_states_concept",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_learner_states"),
        sa.UniqueConstraint("owner_id", "concept_id", name="uq_learner_states_owner_concept"),
        sa.CheckConstraint(
            "jsonb_typeof(dimensions) = 'object' AND "
            "(dimensions -> 'recognition') IS NOT NULL AND "
            "(dimensions -> 'conceptual_intuition') IS NOT NULL AND "
            "(dimensions -> 'formal_derivation') IS NOT NULL AND "
            "(dimensions -> 'problem_solving') IS NOT NULL AND "
            "(dimensions -> 'retention') IS NOT NULL",
            name="ck_learner_states_dimensions_keys",
        ),
    )
    op.create_index("ix_learner_states_owner_id", "learner_states", ["owner_id"], unique=False)
    op.create_index("ix_learner_states_concept_id", "learner_states", ["concept_id"], unique=False)


def downgrade() -> None:
    op.drop_table("learner_states")
    op.drop_table("lesson_plan_memberships")
    op.drop_table("lesson_plans")
    op.drop_table("concept_edges")
    op.drop_table("concepts")
    op.drop_table("users")
    op.execute("DROP TYPE IF EXISTS edge_type CASCADE;")
