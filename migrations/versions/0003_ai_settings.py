"""Organisation provider configurations for AI settings (plan 05 P2-06).

Revision ID: 0003_ai_settings
Revises: 0002_llm_budget
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_ai_settings"
down_revision: str | None = "0002_llm_budget"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "provider_configs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("base_url", sa.Text(), nullable=True),
        sa.Column("api_key_enc", sa.Text(), nullable=True),
        sa.Column("key_hint", sa.Text(), nullable=True),
        sa.Column("is_fallback", sa.Boolean(), nullable=False),
        sa.Column("monthly_cap_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("tier", sa.Text(), nullable=True),
        sa.Column("smoke_status", sa.Text(), nullable=True),
        sa.Column("smoke_result_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "mode IN ('api', 'local', 'engine_only')", name="ck_provider_configs_mode"
        ),
        sa.CheckConstraint(
            "monthly_cap_usd >= 0", name="ck_provider_configs_monthly_cap_non_negative"
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_provider_configs_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_provider_configs"),
        sa.UniqueConstraint("org_id", "provider", "is_fallback", name="uq_provider_config"),
    )
    op.create_index(
        "ix_provider_configs_org_fallback",
        "provider_configs",
        ["org_id", "is_fallback"],
    )


def downgrade() -> None:
    op.drop_index("ix_provider_configs_org_fallback", table_name="provider_configs")
    op.drop_table("provider_configs")
