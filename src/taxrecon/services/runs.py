"""Recon run service and DB job worker (plan 05 §7.4, P1-07).

A run over one period: resolve the latest register + GSTR-2B snapshots (by
upload time), parse their stored bytes into canonical ``invoice_lines`` rows
(enforcing ``LIMIT_LINES_PER_UPLOAD``), run the deterministic matcher (with a
DB-backed T3 carry-forward lookup) and persist ``matches`` plus a summary.

Execution is a DB job (``jobs`` kind ``recon_run``): claimed with a lease,
executed under a per-org Postgres advisory lock, retried with backoff on
transient errors, and re-queued at boot when a lease went stale.
"""

from __future__ import annotations

import base64
import hashlib
import uuid
from datetime import date as date_type
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from taxrecon import __version__
from taxrecon.api.errors import IngestError, RunInProgressError, TaxReconError
from taxrecon.db.engine import advisory_xact_lock, session_scope
from taxrecon.db.models import InvoiceLine as InvoiceLineORM
from taxrecon.db.models import Job, Match, ReconRun, Snapshot, utcnow
from taxrecon.engine.carryforward import CarryLookup
from taxrecon.engine.gstin import pan as gstin_pan
from taxrecon.engine.gstin import state_code as gstin_state
from taxrecon.engine.matching import RULES_DIR, match
from taxrecon.engine.normalise import (
    InvoiceLine as EngineLine,
)
from taxrecon.engine.normalise import (
    key_variants,
    mark_duplicates,
    period_of,
)
from taxrecon.engine.parsers import ParsedFile, parse_gstr2b, parse_register
from taxrecon.engine.report import (
    ExportContext,
    ExportLine,
    render_buckets_csv,
    render_buckets_xlsx,
    render_exceptions_csv,
    render_exceptions_xlsx,
)
from taxrecon.services.exceptions import apply_exception_store
from taxrecon.services.snapshots import PERIOD_RE, SnapshotStore

MAX_JOB_ATTEMPTS = 3
DEFAULT_LEASE_SECONDS = 300
DEFAULT_BACKOFF_SECONDS = 60
KINDS = ("register", "gstr2b")


def _rules_version() -> str:
    """Version tag for the match rules: hash of match_thresholds.yaml."""
    digest = hashlib.sha256((RULES_DIR / "match_thresholds.yaml").read_bytes()).hexdigest()
    return digest[:12]


def _engine_to_orm(
    line: EngineLine, *, db_id: str, org_id: str, snapshot_id: str
) -> InvoiceLineORM:
    return InvoiceLineORM(
        id=db_id,
        org_id=org_id,
        snapshot_id=snapshot_id,
        side=line.side,
        source_row_no=line.source_row,
        gstin=line.gstin or None,
        gstin_valid=line.gstin_valid,
        invoice_no_raw=line.invoice_no,
        invoice_no_norm=line.invoice_no_norm,
        invoice_key=line.invoice_key,
        invoice_date=date_type.fromisoformat(line.invoice_date),
        doc_type=line.doc_type,
        amendment_of=line.amendment_of,
        is_rcm=line.is_rcm,
        is_duplicate=line.is_duplicate,
        taxable_paise=line.taxable_paise,
        igst_paise=line.igst_paise,
        cgst_paise=line.cgst_paise,
        sgst_paise=line.sgst_paise,
        cess_paise=line.cess_paise,
        total_paise=line.total_paise,
        raw_json=dict(line.raw) if line.raw else None,
    )


def _orm_to_engine(row: InvoiceLineORM) -> EngineLine:
    """Rebuild an engine line from a persisted row (line_id = the DB id)."""
    raw = dict(row.raw_json or {})
    invoice_date = row.invoice_date.isoformat() if row.invoice_date else ""
    line = EngineLine(
        side=row.side,
        line_id=row.id,
        gstin=row.gstin or "",
        invoice_no=row.invoice_no_raw or "",
        invoice_date=invoice_date,
        taxable_paise=row.taxable_paise,
        total_paise=row.total_paise,
        igst_paise=row.igst_paise,
        cgst_paise=row.cgst_paise,
        sgst_paise=row.sgst_paise,
        cess_paise=row.cess_paise,
        doc_type=row.doc_type,
        is_rcm=row.is_rcm,
        amendment_of=row.amendment_of,
        is_duplicate=row.is_duplicate,
        source_row=row.source_row_no,
        party_name=str(raw.get("party_name", "")),
        raw=raw,
    )
    line.invoice_no_norm = row.invoice_no_norm or ""
    line.invoice_key = row.invoice_key or ""
    line.invoice_key_variants = key_variants(line.invoice_key)
    line.gstin_valid = row.gstin_valid
    line.pan = gstin_pan(line.gstin) if row.gstin else None
    line.state = gstin_state(line.gstin) if row.gstin else None
    line.period = period_of(invoice_date)
    return line


class RunService:
    """Enqueue and execute reconciliation runs over stored snapshots."""

    def __init__(self, store: SnapshotStore, settings: Any | None = None) -> None:
        self._store = store
        self._session_factory = store.session_factory
        self._settings = settings or store.settings

    @property
    def store(self) -> SnapshotStore:
        return self._store

    # -- enqueue ---------------------------------------------------------------

    def create_run(self, org_id: str, period: str, created_by: str | None = None) -> dict[str, Any]:
        period_value = (period or "").strip()
        if not PERIOD_RE.fullmatch(period_value):
            raise IngestError(
                "Period must use YYYY-MM format (for example 2026-10)",
                details={"period": period},
            )
        with session_scope(self._session_factory) as session:
            in_progress = session.scalar(
                select(func.count())
                .select_from(ReconRun)
                .where(ReconRun.org_id == org_id, ReconRun.status.in_(("queued", "running")))
            )
            if in_progress:
                raise RunInProgressError(
                    "A recon run is already queued or running for this organisation",
                    details={"org_id": org_id},
                )
            snapshot_ids: list[str] = []
            for kind in KINDS:
                snapshot = session.scalar(
                    select(Snapshot)
                    .where(
                        Snapshot.org_id == org_id,
                        Snapshot.kind == kind,
                        Snapshot.period == period_value,
                    )
                    .order_by(Snapshot.uploaded_at.desc(), Snapshot.id.desc())
                    .limit(1)
                )
                if snapshot is None:
                    raise IngestError(
                        f"No {kind} snapshot for period {period_value}; upload one first",
                        details={"period": period_value, "kind": kind},
                    )
                snapshot_ids.append(snapshot.id)
            run_id = str(uuid.uuid4())
            session.add(
                ReconRun(
                    id=run_id,
                    org_id=org_id,
                    period=period_value,
                    status="queued",
                    engine_version=__version__,
                    rules_version=_rules_version(),
                    snapshot_ids_json=snapshot_ids,
                    created_by=created_by,
                )
            )
            session.add(
                Job(
                    id=str(uuid.uuid4()),
                    org_id=org_id,
                    kind="recon_run",
                    payload_json={"run_id": run_id},
                    run_key=f"recon-run:{run_id}",
                    status="queued",
                )
            )
            return {"run_id": run_id, "period": period_value, "status": "queued"}

    # -- worker ------------------------------------------------------------------

    def claim_next_job(
        self, instance_id: str, lease_seconds: int = DEFAULT_LEASE_SECONDS
    ) -> dict[str, Any] | None:
        now = utcnow()
        with session_scope(self._session_factory) as session:
            query = (
                select(Job)
                .where(Job.status == "queued", Job.run_after <= now)
                .order_by(Job.run_after, Job.created_at)
                .limit(1)
            )
            if session.get_bind().dialect.name == "postgresql":
                query = query.with_for_update(skip_locked=True)
            job = session.scalar(query)
            if job is None:
                return None
            job.status = "running"
            job.lease_expires_at = now + timedelta(seconds=lease_seconds)
            job.heartbeat_at = now
            job.instance_id = instance_id
            job.attempts = job.attempts + 1
            return {
                "id": job.id,
                "org_id": job.org_id,
                "kind": job.kind,
                "payload": dict(job.payload_json or {}),
                "attempts": job.attempts,
            }

    def requeue_stale_jobs(self, now: datetime | None = None) -> int:
        """Re-queue jobs whose lease expired (boot recovery; plan 05 §5 jobs)."""
        now = now or utcnow()
        with session_scope(self._session_factory) as session:
            stale = session.scalars(
                select(Job).where(
                    Job.status == "running",
                    Job.lease_expires_at.is_not(None),
                    Job.lease_expires_at < now,
                )
            ).all()
            for job in stale:
                job.status = "queued"
                job.lease_expires_at = None
                job.instance_id = None
                run_id = (job.payload_json or {}).get("run_id")
                if run_id:
                    run = session.get(ReconRun, str(run_id))
                    if run is not None and run.status == "running":
                        run.status = "queued"
            return len(stale)

    def run_pending_jobs(
        self,
        instance_id: str,
        *,
        max_jobs: int = 10,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        backoff_seconds: int = DEFAULT_BACKOFF_SECONDS,
    ) -> int:
        executed = 0
        while executed < max_jobs:
            if not self.run_one_job(
                instance_id, lease_seconds=lease_seconds, backoff_seconds=backoff_seconds
            ):
                break
            executed += 1
        return executed

    def run_one_job(
        self,
        instance_id: str,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        backoff_seconds: int = DEFAULT_BACKOFF_SECONDS,
    ) -> bool:
        job = self.claim_next_job(instance_id, lease_seconds)
        if job is None:
            return False
        try:
            outcome = self._execute_run_job(job)
        except IngestError as exc:
            # Permanent data problem (also marked on the run inside the rolled
            # back transaction): fail the job without a retry.
            self._finish_job(job, "failed", exc.message)
            self._fail_run(str(job["payload"].get("run_id")), exc.message)
            return True
        except Exception as exc:  # transient worker error: retry with backoff
            if job["attempts"] >= MAX_JOB_ATTEMPTS:
                message = f"run failed after {job['attempts']} attempts: {exc}"
                self._finish_job(job, "failed", message)
                self._fail_run(str(job["payload"].get("run_id")), message)
            else:
                self._requeue_job(job, backoff_seconds, str(exc))
            return True
        if outcome == "done":
            self._finish_job(job, "done", None)
        else:
            self._finish_job(job, "failed", outcome.removeprefix("failed:"))
        return True

    # -- execution -----------------------------------------------------------------

    def _execute_run_job(self, job: dict[str, Any]) -> str:
        run_id = str(job["payload"].get("run_id"))
        with session_scope(self._session_factory) as session:
            run = session.get(ReconRun, run_id)
            if run is None:
                raise ValueError(f"recon run {run_id} does not exist")
            if run.status not in ("queued", "running"):
                return "done"  # already finished: stale-lease requeue is idempotent
            connection = session.connection()
            if connection.dialect.name == "postgresql":
                # Per-org lock: one run executes per org at a time (plan 05 §3).
                advisory_xact_lock(connection, f"org:{run.org_id}:recon-run")
            run.status = "running"
            if run.started_at is None:
                run.started_at = utcnow()
            session.flush()
            try:
                summary = self._run_pipeline(session, run)
            except IngestError as exc:
                run.status = "failed"
                run.error = exc.message
                run.finished_at = utcnow()
                return f"failed:{exc.message}"
            run.status = "completed"
            run.summary_json = summary
            run.finished_at = utcnow()
            return "done"

    def _run_pipeline(self, session: Session, run: ReconRun) -> dict[str, Any]:
        lines_by_side: dict[str, list[EngineLine]] = {"register": [], "gstr2b": []}
        max_rows = self._settings.lines_per_upload_limit
        for snapshot_id in run.snapshot_ids_json:
            snapshot = session.get(Snapshot, snapshot_id)
            if snapshot is None:
                raise IngestError(
                    f"Snapshot {snapshot_id} referenced by the run does not exist",
                    details={"snapshot_id": snapshot_id},
                )
            existing = session.scalars(
                select(InvoiceLineORM).where(InvoiceLineORM.snapshot_id == snapshot_id)
            ).all()
            if existing:
                # Derived lines already exist for this immutable snapshot:
                # reuse them so earlier runs' match references stay valid.
                lines_by_side[snapshot.kind].extend(_orm_to_engine(row) for row in existing)
                continue
            content = self._store.load_content(snapshot)
            parsed = self._parse_snapshot(snapshot, content, max_rows)
            for parsed_line in parsed.lines:
                db_id = str(uuid.uuid4())
                session.add(
                    _engine_to_orm(
                        parsed_line, db_id=db_id, org_id=run.org_id, snapshot_id=snapshot_id
                    )
                )
                parsed_line.line_id = db_id  # matches reference the DB id
                lines_by_side[snapshot.kind].append(parsed_line)

        mark_duplicates(lines_by_side["register"])
        mark_duplicates(lines_by_side["gstr2b"])
        result = match(
            lines_by_side["register"],
            lines_by_side["gstr2b"],
            period=run.period,
            t3_lookup=self._t3_lookup(session, run.org_id),
        )

        session.execute(delete(Match).where(Match.org_id == run.org_id, Match.run_id == run.id))
        engine_by_id = {line.line_id: line for side in lines_by_side.values() for line in side}
        emitted_pairs: set[tuple[str, str]] = set()
        for line_id, outcome in result.outcomes.items():
            if outcome.bucket == "rcm":
                # RCM rows are excluded from matching; flagged on invoice_lines.
                continue
            line = engine_by_id[line_id]
            counterpart = outcome.counterpart_line_id
            if counterpart is not None:
                pair = (line_id, counterpart) if line.side == "register" else (counterpart, line_id)
                if pair in emitted_pairs:
                    continue
                emitted_pairs.add(pair)
                reg_id, two_id = pair
            elif line.side == "register":
                reg_id, two_id = line_id, None
            else:
                reg_id, two_id = None, line_id
            session.add(
                Match(
                    id=str(uuid.uuid4()),
                    org_id=run.org_id,
                    run_id=run.id,
                    register_line_id=reg_id,
                    gstr2b_line_id=two_id,
                    bucket=outcome.bucket,
                    tier=f"T{outcome.tier}" if outcome.tier is not None else None,
                    score=outcome.score,
                    method_notes_json={
                        "method": outcome.method,
                        "notes": list(outcome.notes),
                    },
                    tax_diff_json=dict(outcome.tax_diff) if outcome.tax_diff else None,
                )
            )

        exception_summary = apply_exception_store(
            session, run, engine_by_id, result.outcomes, actor_id="recon_run"
        )

        bucket_counts: dict[str, int] = {}
        tier_counts: dict[str, int] = {}
        for outcome in result.outcomes.values():
            bucket_counts[outcome.bucket] = bucket_counts.get(outcome.bucket, 0) + 1
            if outcome.tier is not None:
                tier_counts[f"T{outcome.tier}"] = tier_counts.get(f"T{outcome.tier}", 0) + 1
        return {
            "bucket_counts": dict(sorted(bucket_counts.items())),
            "tier_counts": dict(sorted(tier_counts.items())),
            "lines": {
                "register": len(lines_by_side["register"]),
                "gstr2b": len(lines_by_side["gstr2b"]),
            },
            "exceptions": exception_summary,
        }

    def _parse_snapshot(self, snapshot: Snapshot, content: bytes, max_rows: int) -> ParsedFile:
        if snapshot.kind == "register":
            return parse_register(content, snapshot.filename, snapshot.period, max_rows)
        if snapshot.kind == "gstr2b":
            return parse_gstr2b(content, snapshot.filename, snapshot.period, max_rows)
        raise IngestError(
            f"Snapshot kind {snapshot.kind!r} is not part of the recon pipeline",
            details={"kind": snapshot.kind},
        )

    def _t3_lookup(self, session: Session, org_id: str) -> CarryLookup:
        def lookup(side: str, adjacent_period: str) -> list[EngineLine]:
            rows = session.scalars(
                select(InvoiceLineORM)
                .join(Snapshot, InvoiceLineORM.snapshot_id == Snapshot.id)
                .where(
                    InvoiceLineORM.org_id == org_id,
                    Snapshot.kind == side,
                    Snapshot.period == adjacent_period,
                )
            ).all()
            return [_orm_to_engine(row) for row in rows]

        return lookup

    # -- job/bookkeeping helpers -------------------------------------------------

    def _finish_job(self, job: dict[str, Any], status: str, error: str | None) -> None:
        with session_scope(self._session_factory) as session:
            row = session.get(Job, job["id"])
            if row is None:
                return
            row.status = status
            row.error = error
            row.lease_expires_at = None
            if status in ("done", "failed"):
                row.finished_at = utcnow()

    def _requeue_job(self, job: dict[str, Any], backoff_seconds: int, error: str) -> None:
        with session_scope(self._session_factory) as session:
            row = session.get(Job, job["id"])
            if row is None:
                return
            row.status = "queued"
            row.error = error
            row.lease_expires_at = None
            row.instance_id = None
            row.run_after = utcnow() + timedelta(seconds=backoff_seconds)

    def _fail_run(self, run_id: str, error: str) -> None:
        with session_scope(self._session_factory) as session:
            run = session.get(ReconRun, run_id)
            if run is None or run.status == "completed":
                return
            run.status = "failed"
            run.error = error
            run.finished_at = utcnow()

    # -- exports ---------------------------------------------------------------

    def get_export(
        self, org_id: str, run_id: str, *, kind: str, fmt: str
    ) -> tuple[bytes, str, str] | None:
        """Build the requested export bytes for a run (P1-08).

        Returns ``(content, filename, media_type)`` or ``None`` when the run
        does not exist for the org. ``kind``/``fmt`` are validated by the router.
        """
        with session_scope(self._session_factory) as session:
            run = session.get(ReconRun, run_id)
            if run is None or run.org_id != org_id:
                return None
            if run.status in ("queued", "running"):
                raise RunInProgressError(
                    "The run is not completed yet; exports are available once it finishes",
                    details={"run_id": run_id, "status": run.status},
                )

            matches = session.scalars(
                select(Match).where(Match.org_id == org_id, Match.run_id == run_id)
            ).all()
            match_by_reg: dict[str, Match] = {}
            match_by_2b: dict[str, Match] = {}
            for row in matches:
                if row.register_line_id:
                    match_by_reg[row.register_line_id] = row
                if row.gstr2b_line_id:
                    match_by_2b[row.gstr2b_line_id] = row

            referenced_ids = set(match_by_reg) | set(match_by_2b)
            rcm_rows = session.scalars(
                select(InvoiceLineORM).where(
                    InvoiceLineORM.org_id == org_id,
                    InvoiceLineORM.snapshot_id.in_(list(run.snapshot_ids_json or [])),
                    InvoiceLineORM.is_rcm.is_(True),
                )
            ).all()
            ids = referenced_ids | {row.id for row in rcm_rows}
            lines_by_id: dict[str, InvoiceLineORM] = {}
            if ids:
                lines_by_id = {
                    row.id: row
                    for row in session.scalars(
                        select(InvoiceLineORM).where(InvoiceLineORM.id.in_(ids))
                    ).all()
                }

            export_rows = [
                _export_line(line, match_by_reg.get(line.id) or match_by_2b.get(line.id))
                for line in lines_by_id.values()
            ]
            context = ExportContext(
                period=run.period,
                engine_version=run.engine_version,
                rules_version=run.rules_version,
                summary=dict(run.summary_json or {}),
            )

        if kind == "buckets":
            if fmt == "xlsx":
                return (
                    render_buckets_xlsx(export_rows, context),
                    f"taxrecon-{run.period}-buckets.xlsx",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            return (
                render_buckets_csv(export_rows),
                f"taxrecon-{run.period}-buckets.csv",
                "text/csv",
            )
        if kind == "exceptions":
            if fmt == "xlsx":
                return (
                    render_exceptions_xlsx(export_rows, context),
                    f"taxrecon-{run.period}-exceptions.xlsx",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            return (
                render_exceptions_csv(export_rows, run.period),
                f"taxrecon-{run.period}-exceptions.csv",
                "text/csv",
            )
        raise TaxReconError(
            f"Unknown export kind {kind!r}",
            details={"kind": kind, "allowed": ["buckets", "exceptions"]},
        )

    # -- reads ---------------------------------------------------------------------

    def get_run(self, org_id: str, run_id: str) -> dict[str, Any] | None:
        with session_scope(self._session_factory) as session:
            run = session.get(ReconRun, run_id)
            if run is None or run.org_id != org_id:
                return None
            return self._run_dict(run)

    def get_run_results(
        self,
        org_id: str,
        run_id: str,
        *,
        bucket: str | None = None,
        tier: str | None = None,
        limit: int = 50,
        cursor: int = 0,
    ) -> dict[str, Any] | None:
        with session_scope(self._session_factory) as session:
            run = session.get(ReconRun, run_id)
            if run is None or run.org_id != org_id:
                return None
            query = (
                select(Match)
                .where(Match.org_id == org_id, Match.run_id == run_id)
                .order_by(Match.id)
            )
            if bucket:
                query = query.where(Match.bucket == bucket)
            if tier:
                query = query.where(Match.tier == tier)
            rows = session.scalars(query.offset(max(cursor, 0)).limit(max(limit, 1))).all()
            line_rows: dict[str, InvoiceLineORM] = {}
            for row in rows:
                for line_id in (row.register_line_id, row.gstr2b_line_id):
                    if line_id and line_id not in line_rows:
                        found = session.get(InvoiceLineORM, line_id)
                        if found is not None:
                            line_rows[line_id] = found
            results = [
                {
                    "bucket": row.bucket,
                    "tier": row.tier,
                    "score": row.score,
                    "method_notes": row.method_notes_json,
                    "tax_diff": row.tax_diff_json,
                    "register": _line_dict(line_rows.get(row.register_line_id))
                    if row.register_line_id
                    else None,
                    "gstr2b": _line_dict(line_rows.get(row.gstr2b_line_id))
                    if row.gstr2b_line_id
                    else None,
                }
                for row in rows
            ]
            next_cursor = cursor + len(results)
            encoded = (
                base64.urlsafe_b64encode(str(next_cursor).encode()).decode()
                if len(results) == max(limit, 1)
                else None
            )
            return {"results": results, "next_cursor": encoded}

    @staticmethod
    def _run_dict(run: ReconRun) -> dict[str, Any]:
        return {
            "run_id": run.id,
            "org_id": run.org_id,
            "period": run.period,
            "status": run.status,
            "engine_version": run.engine_version,
            "rules_version": run.rules_version,
            "snapshot_ids": list(run.snapshot_ids_json or []),
            "summary": run.summary_json,
            "error": run.error,
            "created_at": run.created_at.isoformat(),
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        }


def _line_dict(row: InvoiceLineORM | None) -> dict[str, Any] | None:
    if row is None:
        return None
    raw = dict(row.raw_json or {})
    return {
        "line_id": row.id,
        "side": row.side,
        "gstin": row.gstin,
        "invoice_no": row.invoice_no_raw,
        "invoice_date": row.invoice_date.isoformat() if row.invoice_date else None,
        "taxable_paise": row.taxable_paise,
        "total_paise": row.total_paise,
        "doc_type": row.doc_type,
        "party_name": str(raw.get("party_name", "")) or None,
        "is_rcm": row.is_rcm,
        "is_duplicate": row.is_duplicate,
    }


def _export_line(line: InvoiceLineORM, match_row: Match | None) -> ExportLine:
    """Flatten a line + its match row (if any) into an export record."""
    raw = dict(line.raw_json or {})
    invoice_date = line.invoice_date.isoformat() if line.invoice_date else ""
    if match_row is not None:
        method_notes = dict(match_row.method_notes_json or {})
        notes = tuple(str(n) for n in method_notes.get("notes", []) or [])
        tax_diff: dict[str, int] | None = None
        if match_row.tax_diff_json:
            diff = {str(k): int(v) for k, v in dict(match_row.tax_diff_json).items()}
            if line.side == "gstr2b":  # stored deltas are register-perspective
                diff = {head: -delta for head, delta in diff.items()}
            tax_diff = diff
        return ExportLine(
            line_id=line.id,
            side=line.side,
            gstin=line.gstin or "",
            party_name=str(raw.get("party_name", "")),
            invoice_no=line.invoice_no_raw or "",
            invoice_date=invoice_date,
            taxable_paise=line.taxable_paise,
            igst_paise=line.igst_paise,
            cgst_paise=line.cgst_paise,
            sgst_paise=line.sgst_paise,
            cess_paise=line.cess_paise,
            total_paise=line.total_paise,
            doc_type=line.doc_type,
            is_rcm=line.is_rcm,
            is_duplicate=line.is_duplicate,
            bucket=match_row.bucket,
            tier=match_row.tier or "",
            score=match_row.score,
            counterpart_id=(
                match_row.gstr2b_line_id if line.side == "register" else match_row.register_line_id
            ),
            method=str(method_notes.get("method", "")),
            notes=notes,
            tax_diff=tax_diff,
        )
    return ExportLine(
        line_id=line.id,
        side=line.side,
        gstin=line.gstin or "",
        party_name=str(raw.get("party_name", "")),
        invoice_no=line.invoice_no_raw or "",
        invoice_date=invoice_date,
        taxable_paise=line.taxable_paise,
        igst_paise=line.igst_paise,
        cgst_paise=line.cgst_paise,
        sgst_paise=line.sgst_paise,
        cess_paise=line.cess_paise,
        total_paise=line.total_paise,
        doc_type=line.doc_type,
        is_rcm=line.is_rcm,
        is_duplicate=line.is_duplicate,
        bucket="rcm",
        tier="",
        score=None,
        counterpart_id=None,
        method="rcm_excluded",
        notes=(),
        tax_diff=None,
    )
