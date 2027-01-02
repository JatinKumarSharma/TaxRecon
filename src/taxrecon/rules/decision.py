"""Decision layer: deterministic recommended actions (plan 05 P4-05; §8.3).

Pure functions over explicit inputs — never ``datetime.now()`` inside a
calculation (the API boundary supplies ``as_of_date``; the exception flow
anchors it to the reconciled period's month end, deterministic per exception).
The diagnosis label refines the recommendation; the LLM never computes
amounts.

The decision card carries the "not tax advice" line always. Interest exposure
is shown only when an at-risk amount would be claimed (chase / reverse /
claim-anyway); it is zero when the assumed utilisation (the period's GSTR-3B
due date) is still in the future, and computed from it otherwise.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from taxrecon.db.models import ExceptionRow, InvoiceLine, Match, Snapshot
from taxrecon.rules.deadlines import (
    gstr3b_due_date,
    ims_action_deadline,
    s16_4_cutoff,
    s16_4_days_left,
    s16_4_is_expired,
)
from taxrecon.rules.eligibility_s17_5 import match_blocked_category, not_tax_advice
from taxrecon.rules.interest import interest_paise

__all__ = [
    "NOT_TAX_ADVICE",
    "Decision",
    "compute_exception_decision",
    "decide_exception",
]

NOT_TAX_ADVICE = not_tax_advice()


@dataclass(slots=True)
class Decision:
    recommended_action: str
    reason: str
    notes: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    deadlines: dict[str, Any] = field(default_factory=dict)
    interest_exposure_paise: int | None = None

    def notes_payload(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "notes": list(self.notes),
            "citations": list(self.citations),
            "disclaimer": NOT_TAX_ADVICE,
        }

    def to_card(self) -> dict[str, Any]:
        card = self.notes_payload()
        card["recommended_action"] = self.recommended_action
        card["interest_exposure_paise"] = self.interest_exposure_paise
        card["deadlines"] = dict(self.deadlines)
        return card


def _period_month_end(period: str) -> date:
    if len(period) != 7 or period[4] != "-":
        raise ValueError(f"period must use YYYY-MM format, got {period!r}")
    year, month = int(period[:4]), int(period[5:7])
    return date(year, month, calendar.monthrange(year, month)[1])


def _assumed_utilisation(period: str, gstr3b_filed_on: date | None) -> date:
    if gstr3b_filed_on is not None:
        return gstr3b_filed_on
    return gstr3b_due_date(period)


def _interest_from_utilisation(
    principal_paise: int,
    period: str,
    as_of: date,
    gstr3b_filed_on: date | None,
) -> int:
    from_date = _assumed_utilisation(period, gstr3b_filed_on)
    if as_of < from_date:
        return 0
    return interest_paise(principal_paise, from_date, as_of)


def _interest_note(principal_paise: int, period: str, as_of: date) -> str:
    from_date = _assumed_utilisation(period, None)
    exposure = _interest_from_utilisation(principal_paise, period, as_of, None)
    return (
        f"Interest exposure if claimed anyway: ₹{exposure / 100:,.2f} at 18% p.a. from the "
        f"assumed utilisation date ({from_date.isoformat()}) to {as_of.isoformat()} "
        f"(section 50(3), CGST Act; rule 88B)."
    )


def decide_exception(
    *,
    side: str,
    label: str | None,
    label_source: str | None,
    bucket: str,
    amount_paise: int,
    other_amount_paise: int | None,
    item_description: str | None,
    invoice_date: date | None,
    period: str,
    as_of_date: date,
    gstr3b_filed_on: date | None = None,
) -> Decision:
    """The §8.3 recommendation table, applied to one exception.

    Ordering matters: blocked-eligibility outranks the 16(4) cutoff, which
    outranks label-specific recommendations, which outrank the manual-review
    fallback. Never a guessed label — anything unclear lands on
    ``manual_review``.
    """
    notes: list[str] = []
    citations: list[str] = []
    deadlines: dict[str, Any] = {}

    if invoice_date is not None:
        deadlines["s16_4_cutoff"] = s16_4_cutoff(invoice_date).isoformat()
        deadlines["s16_4_days_left"] = s16_4_days_left(invoice_date, as_of_date)
    deadlines["gstr3b_due_date"] = gstr3b_due_date(period).isoformat()
    deadlines["ims_action_deadline"] = ims_action_deadline(period, gstr3b_filed_on).isoformat()
    deadlines["period"] = period
    if invoice_date is None:
        notes.append("invoice_date unavailable; the Section 16(4) cutoff is not computable.")

    def card(
        action: str,
        reason: str,
        extra_notes: list[str],
        extra_citations: list[str],
        *,
        interest_paise_value: int | None = None,
    ) -> Decision:
        all_notes = [*notes, *extra_notes, NOT_TAX_ADVICE]
        all_citations = [*citations, *extra_citations]
        return Decision(
            recommended_action=action,
            reason=reason,
            notes=all_notes,
            citations=all_citations,
            deadlines=deadlines,
            interest_exposure_paise=interest_paise_value,
        )

    # 0. Bucket/ambiguity: a multi-candidate line is never auto-chosen (plan §7.4).
    if bucket == "ambiguous":
        return card(
            "manual_review",
            "Multiple candidate pairs; a human confirms the match.",
            ["Ambiguous lines are never auto-accepted by the engine."],
            [],
        )

    # 1. Section 17(5) blocked: evidence-visible, highest precedence for actions.
    blocked = match_blocked_category(item_description)
    deterministic_blocked = label == "blocked_credit_s17_5" and label_source == "deterministic"
    if blocked is not None:
        notes.append(
            f"Blocked category: {blocked.code} — {blocked.description} ({blocked.citation})."
        )
        return card(
            "do_not_claim",
            "Blocked credit under Section 17(5) CGST Act, 2017.",
            [f"Category: {blocked.code}."] if blocked.note else [],
            [blocked.citation],
        )
    if label == "blocked_credit_s17_5":
        if deterministic_blocked:
            return card(
                "do_not_claim",
                "Blocked credit under Section 17(5) CGST Act, 2017 "
                "(deterministic verdict; verify the category before relying on it).",
                [],
                ["Section 17(5) CGST Act, 2017"],
            )
        return card(
            "manual_review",
            "Agent suggested blocked credit; verify the category and citation before reversing.",
            [],
            ["Section 17(5) CGST Act, 2017"],
        )

    # 2. Section 16(4) expired: the credit cannot be claimed at all.
    if invoice_date is not None and s16_4_is_expired(invoice_date, as_of_date):
        return card(
            "do_not_claim",
            "Time-barred — the Section 16(4) claim window closed.",
            [
                f"invoice_date {invoice_date.isoformat()}; cutoff "
                f"{s16_4_cutoff(invoice_date).isoformat()}."
            ],
            ["Section 16(4) CGST Act, 2017"],
        )

    # 3. Label-specific recommendations (§8.3).
    if label == "timing_late_filing":
        return card(
            "defer",
            "Late filer; expect the line in a later 2B. Chase the supplier and claim then.",
            ["If the supplier's next return misses the line, the 16(4) cutoff still applies."],
            [],
        )
    if label in ("supplier_not_filed", "supplier_gstin_mismatch"):
        exposure = _interest_from_utilisation(amount_paise, period, as_of_date, gstr3b_filed_on)
        return card(
            "chase_supplier",
            "Supplier has not filed (or the GSTIN does not belong to the supplier); "
            "follow up before claiming.",
            [_interest_note(amount_paise, period, as_of_date)],
            [
                "Section 50(3) CGST Act, 2017; rule 88B CGST Rules, 2017",
                "Section 16(2)(c) CGST Act, 2017",
            ],
            interest_paise_value=exposure if exposure else None,
        )
    if label in ("value_or_rate_difference",):
        if other_amount_paise is None:
            return card(
                "manual_review",
                "Value/rate difference without both sides' amounts; confirm manually.",
                [],
                [],
            )
        claimable = min(amount_paise, other_amount_paise)
        difference = abs(amount_paise - other_amount_paise)
        exposure = _interest_from_utilisation(difference, period, as_of_date, gstr3b_filed_on)
        return card(
            "claim",
            "Claim up to the lower (2B) amount; chase the supplier for the difference.",
            [
                f"Claimable: ₹{claimable / 100:,.2f}; difference ₹{difference / 100:,.2f} "
                f"({'register higher' if amount_paise > other_amount_paise else '2B higher'}).",
            ],
            [],
            interest_paise_value=exposure if exposure else None,
        )
    if label in ("duplicate_entry", "amendment_not_paired"):
        return card(
            "manual_review",
            "Duplicate or unpaired amendment; a human confirms before any claim.",
            [],
            [],
        )
    if label == "rcm_entry":
        return card(
            "manual_review",
            "RCM line: ITC is available only if the tax is paid in cash and the supply "
            "is used in the course of business.",
            ["Never claim RCM credit that was not actually paid in cash."],
            ["Section 16(2)(c) CGST Act, 2017; rule 36 CGST Rules, 2017"],
        )
    if label == "one_sided_credit_note" and side == "gstr2b":
        return card(
            "reject_in_ims",
            "Credit/debit note without a counterpart on your side; reject it in IMS "
            "to avoid deemed acceptance.",
            [],
            ["Section 38 CGST Act, 2017; rule 60(6A) CGST Rules, 2017"],
        )
    if side == "gstr2b":
        return card(
            "reject_in_ims",
            "2B-only line with no booking in your register; reject it in IMS to avoid "
            "deemed acceptance.",
            [
                "If this supplier is known and the amount is small, reject or keep pending "
                "in IMS and review at the next reconciliation."
            ],
            ["Section 38 CGST Act, 2017; rule 60(6A) CGST Rules, 2017"],
        )
    if label == "one_sided_credit_note":
        return card(
            "manual_review",
            "One-sided credit note on the register; confirm the counterpart before any claim.",
            [],
            [],
        )

    # 4. Fallback: insufficient evidence, unknown or missing label.
    reason = (
        "Insufficient evidence; verify before claiming."
        if label in (None, "insufficient_evidence")
        else "Unrecognised label; verify before claiming."
    )
    return card("manual_review", reason, [], [])


# --------------------------------------------------------------------------
# DB-backed helper (used by the diagnose paths; pure decide_exception above)
# --------------------------------------------------------------------------


def _period_snapshot_ids(session: Session, org_id: str, period: str) -> list[str]:
    return list(
        session.scalars(
            select(Snapshot.id).where(
                Snapshot.org_id == org_id,
                Snapshot.period == period,
            )
        ).all()
    )


def _own_lines(session: Session, org_id: str, row: ExceptionRow) -> list[InvoiceLine]:
    period = row.last_seen_period
    snapshots = _period_snapshot_ids(session, org_id, period)
    if not snapshots:
        return []
    gstin = (row.supplier_gstin or "").upper().strip()
    key = (row.invoice_key or "").strip()
    lines = list(
        session.scalars(
            select(InvoiceLine).where(
                InvoiceLine.org_id == org_id,
                InvoiceLine.side == row.side,
                InvoiceLine.snapshot_id.in_(snapshots),
            )
        ).all()
    )
    return [
        line
        for line in lines
        if (line.gstin or "").upper().strip() == gstin and (line.invoice_key or "").strip() == key
    ]


def _other_side_amount(session: Session, org_id: str, row: ExceptionRow) -> int | None:
    period = row.last_seen_period
    other_side = "gstr2b" if row.side == "register" else "register"
    snapshots = _period_snapshot_ids(session, org_id, period)
    if not snapshots:
        return None
    gstin = (row.supplier_gstin or "").upper().strip()
    key = (row.invoice_key or "").strip()
    lines = list(
        session.scalars(
            select(InvoiceLine).where(
                InvoiceLine.org_id == org_id,
                InvoiceLine.side == other_side,
                InvoiceLine.snapshot_id.in_(snapshots),
            )
        ).all()
    )
    for line in lines:
        if (line.gstin or "").upper().strip() == gstin and (line.invoice_key or "").strip() == key:
            return int(line.total_paise)
    return None


def _bucket_for_own_lines(session: Session, org_id: str, own_line_ids: list[str]) -> str:
    if not own_line_ids:
        return "open"
    bucket = session.scalar(
        select(Match.bucket)
        .where(
            Match.org_id == org_id,
            (Match.register_line_id.in_(own_line_ids) | Match.gstr2b_line_id.in_(own_line_ids)),
        )
        .limit(1)
    )
    return str(bucket) if bucket else "open"


def compute_exception_decision(
    session: Session,
    row: ExceptionRow,
    *,
    as_of_date: date | None = None,
) -> Decision:
    """Compute the decision for one exception (DB-aware; deterministic)."""
    period = row.last_seen_period
    as_of = as_of_date or _period_month_end(period)
    own = _own_lines(session, row.org_id, row)
    invoice_date: date | None = own[0].invoice_date if own else None
    description: str | None = None
    for line in own:
        raw = line.raw_json if isinstance(line.raw_json, dict) else {}
        value = raw.get("item_description")
        if isinstance(value, str) and value.strip():
            description = value.strip()
            break
    other_amount = _other_side_amount(session, row.org_id, row)
    bucket = _bucket_for_own_lines(session, row.org_id, [str(line.id) for line in own])
    return decide_exception(
        side=row.side,
        label=row.diagnosis_label,
        label_source=row.label_source,
        bucket=bucket,
        amount_paise=int(row.amount_paise),
        other_amount_paise=other_amount,
        item_description=description,
        invoice_date=invoice_date,
        period=period,
        as_of_date=as_of,
        gstr3b_filed_on=None,
    )
