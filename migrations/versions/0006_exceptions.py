"""Exception store: exceptions + exception_events (plan 05 P4-01; doc 02 §6.3, §7.5).

Revision ID: 0006_exceptions
Revises: 0005_model_checks
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_exceptions"
down_revision: str | None = "0005_model_checks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "exceptions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=False),
        sa.Column("supplier_gstin", sa.Text(), nullable=False),
        sa.Column("invoice_key", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("first_seen_period", sa.String(length=7), nullable=False),
        sa.Column("last_seen_period", sa.String(length=7), nullable=False),
        sa.Column("last_run_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="open"),
        sa.Column("diagnosis_status", sa.Text(), nullable=False, server_default="not_requested"),
        sa.Column("diagnosis_label", sa.Text(), nullable=True),
        sa.Column("diagnosis_confidence", sa.Float(), nullable=True),
        sa.Column("label_source", sa.Text(), nullable=True),
        sa.Column("evidence_ids_json", sa.JSON(), nullable=True),
        sa.Column("recommended_action", sa.Text(), nullable=True),
        sa.Column("decision_notes_json", sa.JSON(), nullable=True),
        sa.Column("interest_exposure_paise", sa.BigInteger(), nullable=True),
        sa.Column("deadlines_json", sa.JSON(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("side IN ('register', 'gstr2b')", name="ck_exceptions_side"),
        sa.CheckConstraint(
            "status IN ('open', 'diagnosed', 'actioned', 'closed')",
            name="ck_exceptions_status",
        ),
        sa.CheckConstraint(
            "diagnosis_status IN ('not_requested', 'queued', 'diagnosed', 'failed')",
            name="ck_exceptions_diagnosis_status",
        ),
        sa.CheckConstraint(
            "label_source IS NULL OR label_source IN ('deterministic', 'agent', 'human')",
            name="ck_exceptions_label_source",
        ),
        sa.CheckConstraint(
            "recommended_action IS NULL OR recommended_action IN "
            "('claim', 'defer', 'chase', 'reject_or_reverse')",
            name="ck_exceptions_recommended_action",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_exceptions_org_id_orgs"),
        sa.ForeignKeyConstraint(
            ["last_run_id"],
            ["recon_runs.id"],
            name="fk_exceptions_last_run_id_recon_runs",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_exceptions"),
    )
    op.create_index(
        "uq_exceptions_org_supplier_key_open",
        "exceptions",
        ["org_id", "supplier_gstin", "invoice_key"],
        unique=True,
        sqlite_where=sa.text("status <> 'closed'"),
        postgresql_where=sa.text("status <> 'closed'"),
    )
    op.create_index("ix_exceptions_org_status", "exceptions", ["org_id", "status"])
    op.create_index(
        "ix_exceptions_org_diagnosis_label", "exceptions", ["org_id", "diagnosis_label"]
    )
    op.create_table(
        "exception_events",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=False),
        sa.Column("exception_id", sa.Text(), nullable=False),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("before_json", sa.JSON(), nullable=True),
        sa.Column("after_json", sa.JSON(), nullable=True),
        sa.Column("actor_type", sa.Text(), nullable=False, server_default="system"),
        sa.Column("actor_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event IN ('opened', 'updated', 'diagnosed', 'overridden', 'actioned', 'closed')",
            name="ck_exception_events_event",
        ),
        sa.CheckConstraint(
            "actor_type IN ('system', 'user', 'agent')",
            name="ck_exception_events_actor_type",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_exception_events_org_id_orgs"),
        sa.ForeignKeyConstraint(
            ["exception_id"],
            ["exceptions.id"],
            name="fk_exception_events_exception_id_exceptions",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_exception_events"),
    )
    op.create_index(
        "ix_exception_events_org_exception_created",
        "exception_events",
        ["org_id", "exception_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_exception_events_org_exception_created", table_name="exception_events")
    op.drop_table("exception_events")
    op.drop_index("ix_exceptions_org_diagnosis_label", table_name="exceptions")
    op.drop_index("ix_exceptions_org_status", table_name="exceptions")
    op.drop_index("uq_exceptions_org_supplier_key_open", table_name="exceptions")
    op.drop_table("exceptions")
