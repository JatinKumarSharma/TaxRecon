"""Legal deadlines for the decision layer (plan 05 P4-05; §8.2).

Pure functions over explicit dates — never ``datetime.now()`` inside a
calculation, so tests are deterministic. A separate ``today()`` at the API
boundary supplies defaults.

Cutoff rule (Section 16(4), CGST Act, 2017; see decision_params.yaml [1]):
"30th November following the end of the financial year to which such invoice
or debit note pertains" — FY runs 1 April … 31 March, so an invoice dated in
FY 2026-27 expires on 2027-11-30. A claim is expired only when the comparison
date is strictly after the cutoff; 2027-11-30 itself is a valid claim date.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta

from taxrecon.rules.decision_params import load_decision_params

__all__ = [
    "drc01c_response_due",
    "gstr3b_due_date",
    "ims_action_deadline",
    "s16_4_cutoff",
    "s16_4_days_left",
    "s16_4_is_expired",
]


def s16_4_cutoff(invoice_date: date) -> date:
    """Section 16(4): 30 Nov following the FY end of the invoice.

    Accepts any date; the FY of the invoice is determined by its own year
    (1 Apr – 31 Mar). Invoice dated 2026-06-01 -> FY 2026-27 -> 2027-11-30.
    """
    if not isinstance(invoice_date, date):
        raise TypeError(f"invoice_date must be a date, got {type(invoice_date).__name__}")
    fy_end_year = invoice_date.year + 1 if invoice_date.month >= 4 else invoice_date.year
    return date(fy_end_year, 11, 30)


def s16_4_days_left(invoice_date: date, as_of: date) -> int:
    """Days from ``as_of`` to the Section 16(4) cutoff (negative = expired)."""
    if not isinstance(as_of, date):
        raise TypeError(f"as_of must be a date, got {type(as_of).__name__}")
    return (s16_4_cutoff(invoice_date) - as_of).days


def s16_4_is_expired(invoice_date: date, as_of: date) -> bool:
    """True only when ``as_of`` is strictly after the cutoff.

    The cutoff date itself is NOT expired (the claim window includes it).
    """
    return as_of > s16_4_cutoff(invoice_date)


def gstr3b_due_date(period: str) -> date:
    """20th of the month following ``period`` (monthly filers; plan §8.1).

    ``period`` is YYYY-MM. The GSTR-3B due day is the parameter
    ``gstr3b_due_day`` in decision_params.yaml ([4]); QRMP filers have their
    own 22nd/24th state list and are out of scope here (documented).
    """
    if len(period) != 7 or period[4] != "-":
        raise ValueError(f"period must use YYYY-MM format, got {period!r}")
    try:
        year, month = int(period[:4]), int(period[5:7])
    except ValueError as exc:
        raise ValueError(f"period must use YYYY-MM format, got {period!r}") from exc
    if not (1 <= month <= 12):
        raise ValueError(f"period month out of range in {period!r}")

    params = load_decision_params()
    due_day = params.gstr3b_due_day
    following_month = month + 1
    following_year = year + (following_month - 1) // 12
    following_month = (following_month - 1) % 12 + 1
    last_day = calendar.monthrange(following_year, following_month)[1]
    return date(following_year, following_month, min(due_day, last_day))


def ims_action_deadline(period: str, gstr3b_filed_on: date | None = None) -> date:
    """Last date to act in IMS for a period (Section 38 / rule 60(6A)).

    Actions (accept/reject/pending) can be taken until filing of GSTR-3B for
    the month; after that the records are closed. The effective deadline is
    the earlier of the GSTR-3B due date and the actual filing date, when one
    is known.
    """
    due = gstr3b_due_date(period)
    if gstr3b_filed_on is not None and not isinstance(gstr3b_filed_on, date):
        raise TypeError(
            f"gstr3b_filed_on must be a date or None, got {type(gstr3b_filed_on).__name__}"
        )
    if gstr3b_filed_on is not None:
        return min(due, gstr3b_filed_on)
    return due


def drc01c_response_due(intimation_date: date) -> date:
    """Rule 88D: 7 days from the DRC-01C intimation (plan §8.2)."""
    if not isinstance(intimation_date, date):
        raise TypeError(f"intimation_date must be a date, got {type(intimation_date).__name__}")
    params = load_decision_params()
    return intimation_date + timedelta(days=params.drc01c_response_days)
