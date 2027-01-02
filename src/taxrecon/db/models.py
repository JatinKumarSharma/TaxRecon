"""SQLAlchemy models for the P1-01 foundation schema (plan 05 §5)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    desc,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Org(Base):
    __tablename__ = "orgs"
    __table_args__ = (
        CheckConstraint("kind IN ('demo', 'customer')", name="kind"),
        Index(
            "uq_orgs_single_demo",
            "kind",
            unique=True,
            sqlite_where=text("kind = 'demo'"),
            postgresql_where=text("kind = 'demo'"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False, default="customer")
    last_activity_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class Snapshot(Base):
    __tablename__ = "snapshots"
    __table_args__ = (
        CheckConstraint("kind IN ('register', 'gstr2b', 'ims', 'gstr1', 'gstr3b')", name="kind"),
        CheckConstraint("storage IN ('fs', 'db')", name="storage"),
        CheckConstraint("status IN ('parsed', 'failed')", name="status"),
        UniqueConstraint("org_id", "kind", "period", "sha256", name="uq_snapshot_content"),
        Index("ix_snapshots_org_uploaded", "org_id", "uploaded_at"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    period: Mapped[str] = mapped_column(String(7), nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    storage: Mapped[str] = mapped_column(Text, nullable=False)
    storage_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_bytes: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    stored_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    row_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="parsed")
    report_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    uploaded_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (
        CheckConstraint("side IN ('register', 'gstr2b')", name="side"),
        CheckConstraint(
            "doc_type IN ('invoice', 'credit_note', 'debit_note', 'amendment')",
            name="doc_type",
        ),
        Index("ix_invoice_lines_org_snapshot", "org_id", "snapshot_id"),
        Index("ix_invoice_lines_org_gstin_key", "org_id", "gstin", "invoice_key"),
        Index("ix_invoice_lines_org_date", "org_id", "invoice_date"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("snapshots.id"), nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    source_row_no: Mapped[int] = mapped_column(Integer, nullable=False)
    gstin: Mapped[str | None] = mapped_column(Text, nullable=True)
    gstin_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    invoice_no_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    invoice_no_norm: Mapped[str | None] = mapped_column(Text, nullable=True)
    invoice_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    doc_type: Mapped[str] = mapped_column(Text, nullable=False, default="invoice")
    amendment_of: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_rcm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    taxable_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    igst_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cgst_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    sgst_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cess_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    raw_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ReconRun(Base):
    __tablename__ = "recon_runs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="status"),
        Index(
            "ix_recon_runs_org_period_created",
            "org_id",
            "period",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    period: Mapped[str] = mapped_column(String(7), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="queued")
    engine_version: Mapped[str] = mapped_column(Text, nullable=False)
    rules_version: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    summary_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Match(Base):
    __tablename__ = "matches"
    __table_args__ = (
        CheckConstraint(
            "bucket IN ('matched', 'matched_with_diff', 'open', 'missing', 'ambiguous')",
            name="bucket",
        ),
        CheckConstraint(
            "tier IS NULL OR tier IN ('T0', 'T1', 'T2', 'T3')",
            name="tier",
        ),
        UniqueConstraint(
            "org_id",
            "run_id",
            "register_line_id",
            "gstr2b_line_id",
            name="uq_match_line_pair",
        ),
        Index("ix_matches_org_run_bucket", "org_id", "run_id", "bucket"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    run_id: Mapped[str] = mapped_column(ForeignKey("recon_runs.id"), nullable=False)
    register_line_id: Mapped[str | None] = mapped_column(
        ForeignKey("invoice_lines.id"), nullable=True
    )
    gstr2b_line_id: Mapped[str | None] = mapped_column(
        ForeignKey("invoice_lines.id"), nullable=True
    )
    bucket: Mapped[str] = mapped_column(Text, nullable=False)
    tier: Mapped[str | None] = mapped_column(Text, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    method_notes_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    tax_diff_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="status"),
        UniqueConstraint("org_id", "run_key", name="uq_job_run_key"),
        Index("ix_jobs_status_run_after", "status", "run_after"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id"), nullable=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    run_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    instance_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AppMeta(Base):
    __tablename__ = "app_meta"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")


class UsageLedger(Base):
    """Every model call's tokens and cost (plan 05 A5, P2-05).

    ``cost_micro_usd`` is an exact integer micro-USD amount for BYOK calls and
    zero for platform-key calls (which are counted in requests and tokens).
    """

    __tablename__ = "usage_ledger"
    __table_args__ = (
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cost_micro_usd >= 0",
            name="non_negative",
        ),
        Index("ix_usage_ledger_actor_occurred", "actor_key", "occurred_at"),
        Index("ix_usage_ledger_occurred", "occurred_at"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id"), nullable=True)
    guest_session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_key: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    agent_run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_micro_usd: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class PlatformQuota(Base):
    """Per-UTC-day platform-key counters with pending reservations (P2-05).

    Reservations are stored in ``pending_json`` as
    ``{"id", "actor_key", "reserved_at", "calls", "tokens"}`` entries so a
    reservation that dies before settlement expires after 10 minutes and is
    released on the next read, and so per-actor limits count in-flight calls.
    """

    __tablename__ = "platform_quota"
    __table_args__ = (
        CheckConstraint(
            "calls_reserved >= 0 AND calls_used >= 0 AND tokens_reserved >= 0 AND tokens_used >= 0",
            name="non_negative",
        ),
    )

    quota_date: Mapped[date] = mapped_column(Date, primary_key=True)
    calls_reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_reserved: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    tokens_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    pending_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ProviderConfig(Base):
    """An organisation's active and fallback model configuration (P2-06).

    ``is_fallback`` distinguishes the optional second provider from the active
    one; ``api_key_enc`` holds the AES-GCM token from :mod:`taxrecon.llm.crypto`
    and is never returned by the API. ``provider`` is null in ``engine_only``
    mode; ``monthly_cap_usd`` is stored with six decimal places (``0`` = no cap).
    """

    __tablename__ = "provider_configs"
    __table_args__ = (
        CheckConstraint("mode IN ('api', 'local', 'engine_only')", name="mode"),
        CheckConstraint("monthly_cap_usd >= 0", name="monthly_cap_non_negative"),
        UniqueConstraint("org_id", "provider", "is_fallback", name="uq_provider_config"),
        Index("ix_provider_configs_org_fallback", "org_id", "is_fallback"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False, default="engine_only")
    provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    monthly_cap_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=Decimal("0")
    )
    tier: Mapped[str | None] = mapped_column(Text, nullable=True)
    smoke_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    smoke_result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class AgentRun(Base):
    """Append-only trace of one agent model call (plan 05 §5, P2-07).

    ``org_id`` and ``guest_session_id`` are nullable so platform-key guest
    calls and maintainer gate runs can be traced. ``exception_id`` stays a
    plain nullable column (the ``exceptions`` table exists since P4-01); adding
    a foreign key is deferred to the org-deletion (purge) design in P7 to keep
    the append-only triggers and delete semantics simple. ``prompt_hash`` is
    the SHA-256 of ``rendered_prompt`` exactly as stored and sent;
    ``prompt_template``/``prompt_version`` name the versioned file.
    Rows are append-only: migration triggers reject UPDATE and DELETE.
    """

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ok', 'repaired', 'invalid_output', 'failed', 'parked')",
            name="status",
        ),
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cost_micro_usd >= 0 "
            "AND retry_count >= 0 AND (latency_ms IS NULL OR latency_ms >= 0)",
            name="non_negative",
        ),
        Index(
            "ix_agent_runs_org_exception_created",
            "org_id",
            "exception_id",
            desc("created_at"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id"), nullable=True)
    guest_session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    exception_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_template: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    rendered_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    raw_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_micro_usd: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    served_by_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ModelCheck(Base):
    """One smoke-test or gate result for a model (plan 05 §5, P3-02/P3-03).

    ``org_id`` is nullable because maintainer gate runs have no organisation.
    ``result_json`` carries the full per-case report (cases, counts, gold-set
    hash, prompt version); it is stored, never sent anywhere off-site.
    """

    __tablename__ = "model_checks"
    __table_args__ = (
        CheckConstraint("kind IN ('smoke', 'gate')", name="kind"),
        Index("ix_model_checks_model_kind", "model_id", "kind"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id"), nullable=True)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    gold_set_version: Mapped[str] = mapped_column(Text, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


EXCEPTION_SIDES = ("register", "gstr2b")
EXCEPTION_STATUSES = ("open", "diagnosed", "actioned", "closed")
EXCEPTION_DIAGNOSIS_STATUSES = ("not_requested", "queued", "diagnosed", "failed")
EXCEPTION_LABEL_SOURCES = ("deterministic", "agent", "human")
EXCEPTION_RECOMMENDED_ACTIONS = ("claim", "defer", "chase", "reject_or_reverse")
EXCEPTION_EVENT_TYPES = ("opened", "updated", "diagnosed", "overridden", "actioned", "closed")
EXCEPTION_EVENT_ACTOR_TYPES = ("system", "user", "agent")


class ExceptionRow(Base):
    """One cross-month exception per (org, supplier GSTIN, invoice key).

    Plan 05 §5 / doc 02 §6.3: keyed among non-closed rows by a partial unique
    index, so a new exception opens after the previous one is closed. ``side``
    records which document side opened the exception (register lines open,
    2B lines under missing); it is kept stable on later sightings of the same
    key and drives which later match closes the exception (a later 2B match
    closes a register-side exception — ``matched_later_2b``). ``amount_paise``
    tracks the register/2B line total from the last run that saw the exception.
    Diagnosis/decision fields land with P4-03…P4-05.
    """

    __tablename__ = "exceptions"
    __table_args__ = (
        CheckConstraint("side IN ('register', 'gstr2b')", name="side"),
        CheckConstraint("status IN ('open', 'diagnosed', 'actioned', 'closed')", name="status"),
        CheckConstraint(
            "diagnosis_status IN ('not_requested', 'queued', 'diagnosed', 'failed')",
            name="diagnosis_status",
        ),
        CheckConstraint(
            "label_source IS NULL OR label_source IN ('deterministic', 'agent', 'human')",
            name="label_source",
        ),
        CheckConstraint(
            "recommended_action IS NULL OR recommended_action IN "
            "('claim', 'defer', 'chase', 'reject_or_reverse', "
            "'manual_review', 'chase_supplier', 'do_not_claim', 'reverse_claim', 'reject_in_ims')",
            name="recommended_action",
        ),
        Index(
            "uq_exceptions_org_supplier_key_open",
            "org_id",
            "supplier_gstin",
            "invoice_key",
            unique=True,
            sqlite_where=text("status <> 'closed'"),
            postgresql_where=text("status <> 'closed'"),
        ),
        Index("ix_exceptions_org_status", "org_id", "status"),
        Index("ix_exceptions_org_diagnosis_label", "org_id", "diagnosis_label"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    supplier_gstin: Mapped[str] = mapped_column(Text, nullable=False)
    invoice_key: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    first_seen_period: Mapped[str] = mapped_column(String(7), nullable=False)
    last_seen_period: Mapped[str] = mapped_column(String(7), nullable=False)
    last_run_id: Mapped[str | None] = mapped_column(ForeignKey("recon_runs.id"), nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="open")
    diagnosis_status: Mapped[str] = mapped_column(Text, nullable=False, default="not_requested")
    diagnosis_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    diagnosis_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    label_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_ids_json: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    recommended_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_notes_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    interest_exposure_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    deadlines_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class ExceptionEvent(Base):
    """Timeline entry for one exception (plan 05 §5, P4-01).

    Written insert-only by the service layer (never UPDATE/DELETE in code
    paths): opened/updated/diagnosed/overridden/actioned/closed/failed with a
    JSON before/after diff of the fields that changed.
    """

    __tablename__ = "exception_events"
    __table_args__ = (
        CheckConstraint(
            "event IN ('opened', 'updated', 'diagnosed', 'overridden', "
            "'actioned', 'closed', 'failed')",
            name="event",
        ),
        CheckConstraint(
            "actor_type IN ('system', 'user', 'agent')",
            name="actor_type",
        ),
        Index(
            "ix_exception_events_org_exception_created",
            "org_id",
            "exception_id",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    exception_id: Mapped[str] = mapped_column(
        ForeignKey("exceptions.id", ondelete="CASCADE"), nullable=False
    )
    event: Mapped[str] = mapped_column(Text, nullable=False)
    before_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    actor_type: Mapped[str] = mapped_column(Text, nullable=False, default="system")
    actor_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
