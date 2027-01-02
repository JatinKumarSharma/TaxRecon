"""Usage ledger and platform daily quota counters (plan 05 P2-05).

Revision ID: 0002_llm_budget
Revises: 0001_foundation
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_llm_budget"
down_revision: str | None = "0001_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "usage_ledger",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=True),
        sa.Column("guest_session_id", sa.Text(), nullable=True),
        sa.Column("actor_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("agent_run_id", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_micro_usd", sa.BigInteger(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cost_micro_usd >= 0",
            name="ck_usage_ledger_non_negative",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_usage_ledger_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_usage_ledger"),
    )
    op.create_index(
        "ix_usage_ledger_actor_occurred",
        "usage_ledger",
        ["actor_key", "occurred_at"],
    )
    op.create_index("ix_usage_ledger_occurred", "usage_ledger", ["occurred_at"])

    op.create_table(
        "platform_quota",
        sa.Column("quota_date", sa.Date(), nullable=False),
        sa.Column("calls_reserved", sa.Integer(), nullable=False),
        sa.Column("calls_used", sa.Integer(), nullable=False),
        sa.Column("tokens_reserved", sa.BigInteger(), nullable=False),
        sa.Column("tokens_used", sa.BigInteger(), nullable=False),
        sa.Column("pending_json", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "calls_reserved >= 0 AND calls_used >= 0 AND tokens_reserved >= 0 AND tokens_used >= 0",
            name="ck_platform_quota_non_negative",
        ),
        sa.PrimaryKeyConstraint("quota_date", name="pk_platform_quota"),
    )


def downgrade() -> None:
    op.drop_table("platform_quota")
    op.drop_index("ix_usage_ledger_occurred", table_name="usage_ledger")
    op.drop_index("ix_usage_ledger_actor_occurred", table_name="usage_ledger")
    op.drop_table("usage_ledger")
