"""Foundation tables for reconciliation, snapshots, runs, matches and jobs.

Revision ID: 0001_foundation
Revises:
Create Date: 2026-12-29
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_foundation"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orgs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('demo', 'customer')", name="ck_orgs_kind"),
        sa.PrimaryKeyConstraint("id", name="pk_orgs"),
        sa.UniqueConstraint("slug", name="uq_orgs_slug"),
    )
    op.create_index(
        "uq_orgs_single_demo",
        "orgs",
        ["kind"],
        unique=True,
        sqlite_where=sa.text("kind = 'demo'"),
        postgresql_where=sa.text("kind = 'demo'"),
    )

    op.create_table(
        "snapshots",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("period", sa.String(length=7), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("storage", sa.Text(), nullable=False),
        sa.Column("storage_path", sa.Text(), nullable=True),
        sa.Column("raw_bytes", sa.LargeBinary(), nullable=True),
        sa.Column("stored_bytes", sa.BigInteger(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("report_json", sa.JSON(), nullable=True),
        sa.Column("uploaded_by", sa.Text(), nullable=True),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('register', 'gstr2b', 'ims', 'gstr1', 'gstr3b')",
            name="ck_snapshots_kind",
        ),
        sa.CheckConstraint("storage IN ('fs', 'db')", name="ck_snapshots_storage"),
        sa.CheckConstraint("status IN ('parsed', 'failed')", name="ck_snapshots_status"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_snapshots_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_snapshots"),
        sa.UniqueConstraint("org_id", "kind", "period", "sha256", name="uq_snapshot_content"),
    )
    op.create_index("ix_snapshots_org_uploaded", "snapshots", ["org_id", "uploaded_at"])

    op.create_table(
        "invoice_lines",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=False),
        sa.Column("snapshot_id", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("source_row_no", sa.Integer(), nullable=False),
        sa.Column("gstin", sa.Text(), nullable=True),
        sa.Column("gstin_valid", sa.Boolean(), nullable=False),
        sa.Column("invoice_no_raw", sa.Text(), nullable=True),
        sa.Column("invoice_no_norm", sa.Text(), nullable=True),
        sa.Column("invoice_key", sa.Text(), nullable=True),
        sa.Column("invoice_date", sa.Date(), nullable=True),
        sa.Column("doc_type", sa.Text(), nullable=False),
        sa.Column("amendment_of", sa.Text(), nullable=True),
        sa.Column("is_rcm", sa.Boolean(), nullable=False),
        sa.Column("is_duplicate", sa.Boolean(), nullable=False),
        sa.Column("taxable_paise", sa.BigInteger(), nullable=False),
        sa.Column("igst_paise", sa.BigInteger(), nullable=False),
        sa.Column("cgst_paise", sa.BigInteger(), nullable=False),
        sa.Column("sgst_paise", sa.BigInteger(), nullable=False),
        sa.Column("cess_paise", sa.BigInteger(), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("raw_json", sa.JSON(), nullable=True),
        sa.CheckConstraint("side IN ('register', 'gstr2b')", name="ck_invoice_lines_side"),
        sa.CheckConstraint(
            "doc_type IN ('invoice', 'credit_note', 'debit_note', 'amendment')",
            name="ck_invoice_lines_doc_type",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_invoice_lines_org_id_orgs"),
        sa.ForeignKeyConstraint(
            ["snapshot_id"], ["snapshots.id"], name="fk_invoice_lines_snapshot_id_snapshots"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_invoice_lines"),
    )
    op.create_index(
        "ix_invoice_lines_org_snapshot",
        "invoice_lines",
        ["org_id", "snapshot_id"],
    )
    op.create_index(
        "ix_invoice_lines_org_gstin_key",
        "invoice_lines",
        ["org_id", "gstin", "invoice_key"],
    )
    op.create_index("ix_invoice_lines_org_date", "invoice_lines", ["org_id", "invoice_date"])

    op.create_table(
        "recon_runs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=False),
        sa.Column("period", sa.String(length=7), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("engine_version", sa.Text(), nullable=False),
        sa.Column("rules_version", sa.Text(), nullable=False),
        sa.Column("snapshot_ids_json", sa.JSON(), nullable=False),
        sa.Column("summary_json", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed')",
            name="ck_recon_runs_status",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_recon_runs_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_recon_runs"),
    )
    op.create_index(
        "ix_recon_runs_org_period_created",
        "recon_runs",
        ["org_id", "period", "created_at"],
    )

    op.create_table(
        "matches",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("register_line_id", sa.Text(), nullable=True),
        sa.Column("gstr2b_line_id", sa.Text(), nullable=True),
        sa.Column("bucket", sa.Text(), nullable=False),
        sa.Column("tier", sa.Text(), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("method_notes_json", sa.JSON(), nullable=True),
        sa.Column("tax_diff_json", sa.JSON(), nullable=True),
        sa.CheckConstraint(
            "bucket IN ('matched', 'matched_with_diff', 'open', 'missing', 'ambiguous')",
            name="ck_matches_bucket",
        ),
        sa.CheckConstraint(
            "tier IS NULL OR tier IN ('T0', 'T1', 'T2', 'T3')",
            name="ck_matches_tier",
        ),
        sa.ForeignKeyConstraint(
            ["gstr2b_line_id"], ["invoice_lines.id"], name="fk_matches_gstr2b_line_id_invoice_lines"
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_matches_org_id_orgs"),
        sa.ForeignKeyConstraint(
            ["register_line_id"],
            ["invoice_lines.id"],
            name="fk_matches_register_line_id_invoice_lines",
        ),
        sa.ForeignKeyConstraint(["run_id"], ["recon_runs.id"], name="fk_matches_run_id_recon_runs"),
        sa.PrimaryKeyConstraint("id", name="pk_matches"),
        sa.UniqueConstraint(
            "org_id",
            "run_id",
            "register_line_id",
            "gstr2b_line_id",
            name="uq_match_line_pair",
        ),
    )
    op.create_index("ix_matches_org_run_bucket", "matches", ["org_id", "run_id", "bucket"])

    op.create_table(
        "jobs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("org_id", sa.Text(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("run_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("instance_id", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')",
            name="ck_jobs_status",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_jobs_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_jobs"),
        sa.UniqueConstraint("org_id", "run_key", name="uq_job_run_key"),
    )
    op.create_index(
        "ix_jobs_status_run_after",
        "jobs",
        ["status", "run_after"],
    )

    op.create_table(
        "app_meta",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key", name="pk_app_meta"),
    )

    _create_snapshot_triggers()


def downgrade() -> None:
    _drop_snapshot_triggers()
    op.drop_table("app_meta")
    op.drop_index("ix_jobs_status_run_after", table_name="jobs")
    op.drop_table("jobs")
    op.drop_index("ix_matches_org_run_bucket", table_name="matches")
    op.drop_table("matches")
    op.drop_index("ix_recon_runs_org_period_created", table_name="recon_runs")
    op.drop_table("recon_runs")
    op.drop_index("ix_invoice_lines_org_date", table_name="invoice_lines")
    op.drop_index("ix_invoice_lines_org_gstin_key", table_name="invoice_lines")
    op.drop_index("ix_invoice_lines_org_snapshot", table_name="invoice_lines")
    op.drop_table("invoice_lines")
    op.drop_index("ix_snapshots_org_uploaded", table_name="snapshots")
    op.drop_table("snapshots")
    op.drop_index("uq_orgs_single_demo", table_name="orgs")
    op.drop_table("orgs")


def _create_snapshot_triggers() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(
            "CREATE TRIGGER snapshots_no_update BEFORE UPDATE ON snapshots "
            "BEGIN SELECT RAISE(ABORT, 'snapshots are append-only'); END"
        )
        op.execute(
            "CREATE TRIGGER snapshots_no_delete BEFORE DELETE ON snapshots "
            "BEGIN SELECT RAISE(ABORT, 'snapshots are append-only'); END"
        )
    elif dialect == "postgresql":
        op.execute(
            "CREATE OR REPLACE FUNCTION taxrecon_append_only() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'snapshots are append-only'; END; "
            "$$ LANGUAGE plpgsql"
        )
        op.execute(
            "CREATE TRIGGER snapshots_no_update BEFORE UPDATE OR DELETE ON snapshots "
            "FOR EACH ROW EXECUTE FUNCTION taxrecon_append_only()"
        )


def _drop_snapshot_triggers() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS snapshots_no_update")
        op.execute("DROP TRIGGER IF EXISTS snapshots_no_delete")
    elif dialect == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS snapshots_no_update ON snapshots")
        op.execute("DROP FUNCTION IF EXISTS taxrecon_append_only()")
