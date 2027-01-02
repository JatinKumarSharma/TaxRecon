"""Exception store: upsert on run and auto-close (plan 05 P4-01; doc 02 §6.3, §7.5).

After a run completes, every exception-bucket line (``open``, ``missing``,
``ambiguous``) is upserted into ``exceptions`` keyed by
``(org_id, supplier_gstin, invoice_key)`` among non-closed rows. The
``first_seen_period`` is kept; ``last_seen_period`` and ``amount_paise``
track the latest sighting; an ``exception_events`` row records the change.
Lines without a supplier GSTIN or an invoice key cannot be keyed stably and
are counted under ``skipped_no_key`` in the run summary (they stay visible in
the run's matches and exports).

Auto-close: when a later run's matcher accepts a pair (``matched`` or
``matched_with_diff``, any tier) on lines whose ``(supplier_gstin,
invoice_key)`` matches an open exception **of the same side**, the exception
is closed automatically — ``closed_reason='matched_later_2b'`` for register-side
exceptions (a late 2B arrived; the line matched through T0–T3) and
``'matched_later_register'`` for 2B-side exceptions (the buyer booked the
line). The exception is re-labelled ``timing_late_filing`` with
``label_source='deterministic'`` for the record, and a ``closed`` event is
written. Exceptions older than the 16(4) cutoff are flagged by the decision
layer (P4-05), never closed here.

Rows are merged by side: if the same key appears unmatched on both sides in
one run, a single exception row is kept (the plan keys on supplier+key); a
register-side row keeps its side and amount, only ``last_seen_period`` moves.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from taxrecon.db.models import (
    ExceptionEvent,
    ExceptionRow,
    InvoiceLine,
    Match,
    ReconRun,
    utcnow,
)

EXCEPTION_BUCKETS = ("open", "missing", "ambiguous")
ACCEPTED_BUCKETS = ("matched", "matched_with_diff")
CLOSE_TIMING_LABEL = "timing_late_filing"
CLOSE_REASON_2B = "matched_later_2b"
CLOSE_REASON_REGISTER = "matched_later_register"


def _line_key(line: Any) -> tuple[str, str] | None:
    gstin = str(getattr(line, "gstin", "") or "").strip()
    key = str(getattr(line, "invoice_key", "") or "").strip()
    if not gstin or not key:
        return None
    return gstin, key


def record_event(
    session: Session,
    org_id: str,
    exception_id: str,
    event: str,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    actor_type: str = "system",
    actor_id: str | None = "recon_run",
) -> None:
    session.add(
        ExceptionEvent(
            id=str(uuid.uuid4()),
            org_id=org_id,
            exception_id=exception_id,
            event=event,
            before_json=before,
            after_json=after,
            actor_type=actor_type,
            actor_id=actor_id,
        )
    )


def _snapshot(row: ExceptionRow) -> dict[str, Any]:
    return {
        "status": row.status,
        "side": row.side,
        "last_seen_period": row.last_seen_period,
        "amount_paise": row.amount_paise,
        "last_run_id": row.last_run_id,
        "diagnosis_label": row.diagnosis_label,
        "diagnosis_status": row.diagnosis_status,
        "label_source": row.label_source,
        "closed_reason": row.closed_reason,
        "recommended_action": row.recommended_action,
        "interest_exposure_paise": row.interest_exposure_paise,
    }


def _open_row_for(session: Session, org_id: str, gstin: str, key: str) -> ExceptionRow | None:
    return session.scalar(
        select(ExceptionRow).where(
            ExceptionRow.org_id == org_id,
            ExceptionRow.supplier_gstin == gstin,
            ExceptionRow.invoice_key == key,
            ExceptionRow.status != "closed",
        )
    )


def _upsert_open_line(
    session: Session,
    run: ReconRun,
    line: Any,
    gstin: str,
    key: str,
    *,
    actor_id: str,
) -> tuple[str, bool]:
    """Upsert one exception-bucket line; return (outcome, changed)."""
    side = str(line.side)
    amount = int(line.total_paise)
    existing = _open_row_for(session, run.org_id, gstin, key)
    if existing is not None:
        before = _snapshot(existing)
        new_last_seen = max(existing.last_seen_period, run.period)
        changed = new_last_seen != existing.last_seen_period or (
            existing.side == side and existing.amount_paise != amount
        )
        existing.last_seen_period = new_last_seen
        if existing.side == side:
            existing.amount_paise = amount
        existing.last_run_id = run.id
        if changed:
            record_event(
                session,
                run.org_id,
                existing.id,
                "updated",
                before=before,
                after=_snapshot(existing),
                actor_id=actor_id,
            )
        return "updated", changed
    created = ExceptionRow(
        id=str(uuid.uuid4()),
        org_id=run.org_id,
        supplier_gstin=gstin,
        invoice_key=key,
        side=side,
        amount_paise=amount,
        first_seen_period=run.period,
        last_seen_period=run.period,
        last_run_id=run.id,
        status="open",
        diagnosis_status="not_requested",
    )
    session.add(created)
    # Flush so the event row's FK target exists before it is inserted
    # (there is no ORM relationship for SQLAlchemy to order the inserts).
    session.flush()
    record_event(
        session,
        run.org_id,
        created.id,
        "opened",
        after=_snapshot(created),
        actor_id=actor_id,
    )
    return "created", True


def apply_exception_store(
    session: Session,
    run: ReconRun,
    engine_by_id: dict[str, Any],
    outcomes: Any,
    *,
    actor_id: str = "recon_run",
) -> dict[str, int]:
    """Upsert this run's exception lines, then auto-close from its matches."""
    # Sessions run with autoflush=False; the matches this run just wrote are
    # pending, so flush before the auto-close query reads them.
    session.flush()
    created = updated = closed = skipped_no_key = 0
    for line_id, outcome in outcomes.items():
        if outcome.bucket not in EXCEPTION_BUCKETS:
            continue
        line = engine_by_id.get(line_id)
        if line is None:
            continue
        key_pair = _line_key(line)
        if key_pair is None:
            skipped_no_key += 1
            continue
        gstin, key = key_pair
        result, changed = _upsert_open_line(session, run, line, gstin, key, actor_id=actor_id)
        if result == "created":
            created += 1
        elif changed:
            updated += 1

    closed = _auto_close_from_run(session, run, actor_id=actor_id)
    return {
        "created": created,
        "updated": updated,
        "closed": closed,
        "skipped_no_key": skipped_no_key,
    }


def _auto_close_from_run(
    session: Session,
    run: ReconRun,
    *,
    actor_id: str = "recon_run",
) -> int:
    accepted = session.scalars(
        select(Match).where(
            Match.run_id == run.id,
            Match.bucket.in_(ACCEPTED_BUCKETS),
        )
    ).all()
    line_ids = [
        line_id
        for row in accepted
        for line_id in (row.register_line_id, row.gstr2b_line_id)
        if line_id
    ]
    keys_by_side: dict[str, set[tuple[str, str]]] = {"register": set(), "gstr2b": set()}
    if line_ids:
        lines = session.scalars(select(InvoiceLine).where(InvoiceLine.id.in_(line_ids))).all()
        for line in lines:
            gstin = (line.gstin or "").strip()
            key = (line.invoice_key or "").strip()
            if gstin and key and line.side in keys_by_side:
                keys_by_side[line.side].add((gstin, key))

    closed = 0
    for side, keys in keys_by_side.items():
        if not keys:
            continue
        rows = session.scalars(
            select(ExceptionRow).where(
                ExceptionRow.org_id == run.org_id,
                ExceptionRow.side == side,
                ExceptionRow.status != "closed",
                ExceptionRow.supplier_gstin.in_({gstin for gstin, _ in keys}),
                ExceptionRow.invoice_key.in_({key for _, key in keys}),
            )
        ).all()
        for row in rows:
            if (row.supplier_gstin, row.invoice_key) not in keys:
                continue
            before = _snapshot(row)
            row.status = "closed"
            row.diagnosis_status = "diagnosed"
            row.diagnosis_label = CLOSE_TIMING_LABEL
            row.label_source = "deterministic"
            row.diagnosis_confidence = 1.0
            row.closed_reason = CLOSE_REASON_2B if side == "register" else CLOSE_REASON_REGISTER
            row.closed_at = utcnow()
            record_event(
                session,
                run.org_id,
                row.id,
                "closed",
                before=before,
                after=_snapshot(row),
                actor_id=actor_id,
            )
            closed += 1
    return closed


__all__ = [
    "ACCEPTED_BUCKETS",
    "CLOSE_REASON_2B",
    "CLOSE_REASON_REGISTER",
    "CLOSE_TIMING_LABEL",
    "EXCEPTION_BUCKETS",
    "apply_exception_store",
    "record_event",
]
