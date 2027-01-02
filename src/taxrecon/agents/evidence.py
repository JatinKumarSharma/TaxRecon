"""Evidence pack builder for the diagnosis agent (P4-02, doc 02 §6.4).

The diagnosis agent receives an evidence pack, never raw files: the
exception-bucket line itself, this period's counterparts (the rows the
matcher compared), adjacent-period same-key rows (the T3 carry-forward
context) and any remaining same-supplier context for the period. Every row
renders as one element with a stable evidence id ``EV-<sha256(side:line_id)``[:8]>`
and the model must cite those ids; the deterministic citation validator
(``gate``/``agents.smoke``) strips any id that is not in the supplied pack.

Budgets (doc 03 §9, P4-02): at most :data:`EV_ELEMENT_BUDGET` elements and an
estimated :data:`EV_TOKEN_BUDGET` tokens (same ~4-chars-per-token basis as the
P2-08 prompt reservation, ``estimate_prompt_tokens``). The exception's own
line and this period's counterparts are always kept first; the trim drops
context rows in rank order (adjacent-period, then remaining same-supplier)
and reports ``truncated`` when anything was dropped.

Ids are deterministic for the same rows (the id depends only on
``(side, line_id)``), so re-rendering an unchanged exception reproduces the
same pack byte for byte. The ``as_of_date`` element is deterministic per
exception period (it is anchored to the period being reconciled, the
last_seen_period's month end), not to the wall clock.
"""

from __future__ import annotations

import calendar
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from taxrecon.db.models import ExceptionRow, InvoiceLine, Snapshot
from taxrecon.engine.gstin import is_valid

EV_ELEMENT_BUDGET = 40
EV_TOKEN_BUDGET = 6000
CHARS_PER_TOKEN = 4  # same basis as llm.budget.estimate_prompt_tokens

__all__ = [
    "CHARS_PER_TOKEN",
    "EV_ELEMENT_BUDGET",
    "EV_TOKEN_BUDGET",
    "EvidenceError",
    "EvidencePack",
    "as_of_line",
    "build_evidence_pack",
    "estimate_tokens",
    "ev_id",
    "line_to_mapping",
    "money",
    "render_evidence_line",
]


class EvidenceError(Exception):
    """Raised when a pack cannot be built (e.g. ``exception_not_found``)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class EvidencePack:
    """The rendered pack plus its deterministic id list and budget usage."""

    table: str
    evidence_ids: list[str]
    elements: int
    token_estimate: int
    truncated: bool
    as_of_date: date


def ev_id(side: str, line_id: str) -> str:
    digest = hashlib.sha256(f"{side}:{line_id}".encode()).hexdigest()
    return f"EV-{digest[:8]}"


def money(paise: object) -> str:
    if isinstance(paise, bool):
        value = int(paise)
    elif isinstance(paise, int):
        value = paise
    elif isinstance(paise, float) or (
        isinstance(paise, str) and paise.strip().lstrip("-").isdigit()
    ):
        value = int(paise)
    else:
        value = 0
    return f"₹{value / 100:,.2f}"


def estimate_tokens(text: str) -> int:
    """Roughly four characters per token (same basis as the P2-08 reservation)."""
    return max(1, (len(text) + 3) // 4)


def render_evidence_line(
    side: str, line: Mapping[str, Any], *, marker: bool = False
) -> tuple[str, list[str]]:
    doc = str(line.get("doc_type", "invoice"))
    gstin = str(line.get("gstin", ""))
    check = "ok" if is_valid(gstin) else "fail"
    ev = ev_id(side, str(line.get("line_id", "")))
    parts = [f"{ev} [{side}]"]
    parts.append(f"doc={doc}")
    parts.append(f"gstin={gstin}")
    parts.append(f"check={check}")
    if line.get("invoice_no"):
        parts.append(f"invoice_no={line['invoice_no']}")
    if line.get("invoice_date"):
        parts.append(f"date={line['invoice_date']}")
    if line.get("amendment_of"):
        parts.append(f"amendment_of={line['amendment_of']}")
    if line.get("is_rcm"):
        parts.append("is_rcm=true")
    if line.get("is_duplicate"):
        parts.append("duplicate=true")
    if line.get("taxable_paise") is not None:
        parts.append(f"taxable={money(line.get('taxable_paise'))}")
    for head in ("igst_paise", "cgst_paise", "sgst_paise", "cess_paise"):
        if line.get(head) is not None:
            parts.append(f"{head.replace('_paise', '')}={money(line.get(head))}")
    if line.get("total_paise") is not None:
        parts.append(f"total={money(line.get('total_paise'))}")
    if line.get("item_description"):
        parts.append(f"item_description={line['item_description']}")
    rendered = " | ".join(parts)
    if marker:
        rendered += " <- EXCEPTION"
    return rendered, [ev]


def as_of_line(as_of_date: date | str) -> tuple[str, list[str]]:
    """The as-of pseudo-element anchoring expiry/timing checks.

    The id depends on the date value, so identical periods reproduce the same
    id and two different periods never share one.
    """
    value = as_of_date.isoformat() if isinstance(as_of_date, date) else str(as_of_date)
    ev = f"EV-{hashlib.sha256(f'as_of:{value}'.encode()).hexdigest()[:8]}"
    return f"{ev} [case] as_of_date={value}", [ev]


def line_to_mapping(line: InvoiceLine) -> dict[str, Any]:
    """DB row -> the mapping shape the renderer (and the gold loader) use."""
    mapping: dict[str, Any] = {
        "line_id": line.id,
        "doc_type": line.doc_type,
        "gstin": line.gstin or "",
        "invoice_no": line.invoice_no_raw or "",
        "invoice_date": line.invoice_date.isoformat() if line.invoice_date else "",
        "taxable_paise": line.taxable_paise,
        "igst_paise": line.igst_paise,
        "cgst_paise": line.cgst_paise,
        "sgst_paise": line.sgst_paise,
        "cess_paise": line.cess_paise,
        "total_paise": line.total_paise,
        "is_rcm": bool(line.is_rcm),
    }
    if line.amendment_of:
        mapping["amendment_of"] = line.amendment_of
    if line.is_duplicate:
        mapping["is_duplicate"] = True
    raw = line.raw_json if isinstance(line.raw_json, dict) else {}
    description = raw.get("item_description")
    if description:
        mapping["item_description"] = str(description)
    return mapping


def _period_month_end(period: str) -> date:
    year, month = int(period[:4]), int(period[5:7])
    return date(year, month, calendar.monthrange(year, month)[1])


def _adjacent_period(period: str, delta: int) -> str:
    year, month = int(period[:4]), int(period[5:7])
    index = year * 12 + month - 1 + delta
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _line_rank(
    line: InvoiceLine,
    *,
    exception_side: str,
    period: str,
    gstin: str,
    key: str,
    period_by_snapshot: dict[str, str],
) -> int:
    """Rank of a line for the trim (lower = kept longer; 0-1 are pinned)."""
    line_period = period_by_snapshot[line.snapshot_id]
    line_gstin = (line.gstin or "").upper()
    if line_gstin != gstin.upper():
        return 4  # a different supplier: never useful evidence, kept last
    if line_period == period and line.side == exception_side and (line.invoice_key or "") == key:
        return 0  # the exception's own line(s)
    if line_period == period and line.side != exception_side:
        return 1  # this period's counterparts (the rows the matcher compared)
    if line_period != period and (line.invoice_key or "") == key:
        return 2  # adjacent-period same-key rows (the T3 carry-forward candidates)
    if line_period == period:
        return 3  # remaining same-supplier context for the period
    return 4  # adjacent-period same-supplier rows without the key: noise


def _sort_key(item: tuple[int, InvoiceLine]) -> tuple[Any, ...]:
    rank, line = item
    return (
        rank,
        line.side,
        line.invoice_date or date.min,
        line.source_row_no,
        line.id,
    )


def build_evidence_pack(
    session: Session,
    org_id: str,
    exception_id: str,
    *,
    element_budget: int = EV_ELEMENT_BUDGET,
    token_budget: int = EV_TOKEN_BUDGET,
) -> EvidencePack:
    """Render the evidence pack for one exception.

    Raises :class:`EvidenceError` with code ``exception_not_found`` when the
    exception does not exist in the org.
    """
    exception = session.scalar(
        select(ExceptionRow).where(
            ExceptionRow.org_id == org_id,
            ExceptionRow.id == exception_id,
        )
    )
    if exception is None:
        raise EvidenceError(
            "exception_not_found",
            f"exception {exception_id!r} does not exist for this organisation",
        )

    period = exception.last_seen_period
    gstin = (exception.supplier_gstin or "").strip()
    key = (exception.invoice_key or "").strip()
    as_of = _period_month_end(period)

    periods = [_adjacent_period(period, -1), period, _adjacent_period(period, +1)]
    snapshots = session.scalars(
        select(Snapshot).where(
            Snapshot.org_id == org_id,
            Snapshot.period.in_(periods),
        )
    ).all()
    period_by_snapshot = {snapshot.id: snapshot.period for snapshot in snapshots}
    if not period_by_snapshot:
        # No snapshots in scope at all: the pack carries only the exception
        # record and the as-of element; nothing to silently fabricate.
        as_of_rendered, as_of_ids = as_of_line(as_of)
        table = as_of_rendered
        return EvidencePack(
            table=table,
            evidence_ids=list(as_of_ids),
            elements=len(as_of_ids),
            token_estimate=estimate_tokens(table),
            truncated=False,
            as_of_date=as_of,
        )

    lines = session.scalars(
        select(InvoiceLine).where(
            InvoiceLine.org_id == org_id,
            InvoiceLine.snapshot_id.in_(period_by_snapshot),
        )
    ).all()

    ranked = [
        (
            _line_rank(
                line,
                exception_side=exception.side,
                period=period,
                gstin=gstin,
                key=key,
                period_by_snapshot=period_by_snapshot,
            ),
            line,
        )
        for line in lines
    ]
    ranked = [item for item in ranked if item[0] < 4]
    ranked.sort(key=_sort_key)

    rendered_lines: list[str] = []
    evidence_ids: list[str] = []
    dropped = 0
    pinned = [item for item in ranked if item[0] == 0]
    rest = [item for item in ranked if item[0] > 0]
    # Rank 0 (the exception's own line) is always rendered; however large the
    # period set is. Everything else fits the budgets, in rank order, so this
    # period's counterparts (rank 1) are kept before any context.
    for _, line in pinned:
        rendered, ids = render_evidence_line(line.side, line_to_mapping(line), marker=True)
        rendered_lines.append(rendered)
        evidence_ids.extend(ids)

    for _, line in rest:
        if len(evidence_ids) + 1 >= element_budget:
            dropped += 1
            continue  # reserve the last element slot for the as_of row
        candidate, ids = render_evidence_line(line.side, line_to_mapping(line))
        candidate_table = "\n".join([*rendered_lines, candidate])
        if estimate_tokens(candidate_table) > token_budget:
            dropped += 1
            continue
        rendered_lines.append(candidate)
        evidence_ids.extend(ids)

    as_of_rendered, as_of_ids = as_of_line(as_of)
    if len(evidence_ids) + len(as_of_ids) <= element_budget:
        rendered_lines.append(as_of_rendered)
        evidence_ids.extend(as_of_ids)

    table = "\n".join(rendered_lines)
    return EvidencePack(
        table=table,
        evidence_ids=evidence_ids,
        elements=len(evidence_ids),
        token_estimate=estimate_tokens(table),
        truncated=dropped > 0,
        as_of_date=as_of,
    )
