"""Append-only agent trace rows (plan 05 P2-07; doc 03 §9).

Revision ID: 0004_llm_trace
Revises: 0003_ai_settings
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_llm_trace"
down_revision: str | None = "0003_ai_settings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=True),
        sa.Column("guest_session_id", sa.Text(), nullable=True),
        sa.Column("exception_id", sa.Text(), nullable=True),
        sa.Column("agent", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("prompt_template", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("prompt_hash", sa.String(length=64), nullable=False),
        sa.Column("rendered_prompt", sa.Text(), nullable=False),
        sa.Column("raw_response", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_micro_usd", sa.BigInteger(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("served_by_fallback", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('ok', 'repaired', 'invalid_output', 'failed', 'parked')",
            name="ck_agent_runs_status",
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cost_micro_usd >= 0 "
            "AND retry_count >= 0 AND (latency_ms IS NULL OR latency_ms >= 0)",
            name="ck_agent_runs_non_negative",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_agent_runs_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_agent_runs"),
    )
    op.execute(
        "CREATE INDEX ix_agent_runs_org_exception_created "
        "ON agent_runs (org_id, exception_id, created_at DESC)"
    )
    _create_agent_run_triggers()


def downgrade() -> None:
    _drop_agent_run_triggers()
    op.execute("DROP INDEX ix_agent_runs_org_exception_created")
    op.drop_table("agent_runs")


def _create_agent_run_triggers() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(
            "CREATE TRIGGER agent_runs_no_update BEFORE UPDATE ON agent_runs "
            "BEGIN SELECT RAISE(ABORT, 'agent_runs are append-only'); END"
        )
        op.execute(
            "CREATE TRIGGER agent_runs_no_delete BEFORE DELETE ON agent_runs "
            "BEGIN SELECT RAISE(ABORT, 'agent_runs are append-only'); END"
        )
    elif dialect == "postgresql":
        op.execute(
            "CREATE OR REPLACE FUNCTION taxrecon_agent_runs_append_only() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'agent_runs are append-only'; END; "
            "$$ LANGUAGE plpgsql"
        )
        op.execute(
            "CREATE TRIGGER agent_runs_no_update BEFORE UPDATE OR DELETE ON agent_runs "
            "FOR EACH ROW EXECUTE FUNCTION taxrecon_agent_runs_append_only()"
        )


def _drop_agent_run_triggers() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS agent_runs_no_update")
        op.execute("DROP TRIGGER IF EXISTS agent_runs_no_delete")
    elif dialect == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS agent_runs_no_update ON agent_runs")
        op.execute("DROP FUNCTION IF EXISTS taxrecon_agent_runs_append_only()")
