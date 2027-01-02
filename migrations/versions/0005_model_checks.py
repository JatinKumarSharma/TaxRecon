"""Model smoke-test and gate results (plan 05 P3-02/P3-03; doc 03 §3.3, §10).

Revision ID: 0005_model_checks
Revises: 0004_llm_trace
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_model_checks"
down_revision: str | None = "0004_llm_trace"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "model_checks",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=True),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("gold_set_version", sa.Text(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('smoke', 'gate')", name="ck_model_checks_kind"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_model_checks_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_model_checks"),
    )
    op.create_index(
        "ix_model_checks_model_kind",
        "model_checks",
        ["model_id", "kind"],
    )


def downgrade() -> None:
    op.drop_index("ix_model_checks_model_kind", table_name="model_checks")
    op.drop_table("model_checks")
