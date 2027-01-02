"""Deterministic diagnosis pre-pass for production exceptions (plan 05 P4-03).

Runs the taxonomy (``engine/taxonomy.py``) over the exception's own lines and
the same-period evidence scope (the snapshots of the exception's
``last_seen_period`` for the org, both sides — the same scope the evidence
pack builder reads). When every own line lands on the same cause, the
exception is diagnosable without a model call: ``label_source='deterministic'``,
confidence 1.0 for a positive-rule verdict, 0.5 for the elimination fallback
(``insufficient_evidence``). Anything else returns ``needs_model`` — the LLM
(P4-04) is the fallback, never a substitute for a provable label:

* no snapshot lines at all in scope (nothing to reason from);
* the exception's own lines cannot be located in the scope;
* own lines disagree on the cause (never guessed).

No LLM imports anywhere in this module, so a pre-passed exception provably
makes no model call. ``prepass_for_exception`` never writes to the database;
P4-04's orchestration decides what to store.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from taxrecon.db.models import ExceptionRow, InvoiceLine, Snapshot
from taxrecon.engine.taxonomy import build_context, diagnose_line

PREPASS_VERSION = "1"

__all__ = [
    "PREPASS_VERSION",
    "PrepassDecision",
    "PrepassError",
    "prepass_for_exception",
]


class PrepassError(Exception):
    """Raised when a pre-pass cannot run (e.g. ``exception_not_found``)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class PrepassDecision:
    """The pre-pass outcome for one exception."""

    status: str  # "diagnosed" | "needs_model"
    cause: str | None  # the taxonomy cause when diagnosed (never a guess)
    confidence: float | None
    rule: str | None  # the rule code that fired (a CAUSES entry, or "elimination")
    reason: str | None  # why needs_model, when needs_model
    labelled_lines: tuple[str, ...]  # the exception's own lines the verdict covers

    @property
    def diagnosed(self) -> bool:
        return self.status == "diagnosed"


def _period_month_end(period: str) -> date:
    year, month = int(period[:4]), int(period[5:7])
    return date(year, month, calendar.monthrange(year, month)[1])


def _db_to_row(line: InvoiceLine) -> dict[str, Any]:
    raw = dict(line.raw_json or {})
    row: dict[str, Any] = {
        "line_id": line.id,
        "gstin": line.gstin or "",
        "invoice_no": line.invoice_no_raw or "",
        "invoice_date": line.invoice_date.isoformat() if line.invoice_date else "",
        "taxable_paise": line.taxable_paise,
        "total_paise": line.total_paise,
        "igst_paise": line.igst_paise,
        "cgst_paise": line.cgst_paise,
        "sgst_paise": line.sgst_paise,
        "cess_paise": line.cess_paise,
        "doc_type": line.doc_type,
        "is_rcm": bool(line.is_rcm),
    }
    if line.amendment_of:
        row["amendment_of"] = line.amendment_of
    description = raw.get("item_description")
    if description:
        row["item_description"] = str(description)
    return row


def prepass_for_exception(
    session: Session, org_id: str, exception_id: str | UUID
) -> PrepassDecision:
    """Diagnose an exception deterministically, or return ``needs_model``."""
    exception = session.scalar(
        select(ExceptionRow).where(
            ExceptionRow.org_id == org_id,
            ExceptionRow.id == str(exception_id),
        )
    )
    if exception is None:
        raise PrepassError(
            "exception_not_found",
            f"exception {exception_id!s} does not exist for this organisation",
        )

    period = exception.last_seen_period
    snapshots = session.scalars(
        select(Snapshot).where(
            Snapshot.org_id == org_id,
            Snapshot.period == period,
        )
    ).all()
    if not snapshots:
        return PrepassDecision(
            status="needs_model",
            cause=None,
            confidence=None,
            rule=None,
            reason="no_snapshots",
            labelled_lines=(),
        )

    snapshot_ids = [snapshot.id for snapshot in snapshots]
    lines = session.scalars(
        select(InvoiceLine).where(
            InvoiceLine.org_id == org_id,
            InvoiceLine.snapshot_id.in_(snapshot_ids),
        )
    ).all()

    register_rows = [_db_to_row(line) for line in lines if line.side == "register"]
    gstr2b_rows = [_db_to_row(line) for line in lines if line.side == "gstr2b"]
    as_of = _period_month_end(period).isoformat()
    ctx = build_context(register_rows, gstr2b_rows, as_of)

    side = exception.side
    own_gstin = (exception.supplier_gstin or "").upper().strip()
    own_key = (exception.invoice_key or "").strip()
    own = [
        line
        for line in (ctx.register if side == "register" else ctx.gstr2b)
        if line.gstin.upper().strip() == own_gstin and line.invoice_key == own_key
    ]
    if not own:
        return PrepassDecision(
            status="needs_model",
            cause=None,
            confidence=None,
            rule=None,
            reason="exception_lines_not_found",
            labelled_lines=(),
        )

    verdicts = [diagnose_line(line, ctx) for line in own]
    causes = {verdict.cause for verdict in verdicts}
    if len(causes) == 1:
        verdict = verdicts[0]
        return PrepassDecision(
            status="diagnosed",
            cause=verdict.cause,
            confidence=verdict.confidence,
            rule=verdict.rule,
            reason=None,
            labelled_lines=tuple(line.line_id for line in own),
        )
    return PrepassDecision(
        status="needs_model",
        cause=None,
        confidence=None,
        rule=None,
        reason="conflicting_causes",
        labelled_lines=tuple(line.line_id for line in own),
    )
