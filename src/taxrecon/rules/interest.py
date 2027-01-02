"""Section 50(3) interest for the decision layer (plan 05 P4-05; §8.1, §8.2).

Section 50(3) CGST Act, 2017 (substituted w.e.f. 01-07-2017, s.116 Finance
Act, 2022) + Notification No. 13/2017-CT dated 28.06.2017 (as amended) +
rule 88B(3) CGST Rules + Circular No. 192/12/2023-GST dated 27.07.2023 — see
the verification checklist in ``decision_params.yaml``.

Interest is payable only on ITC that was wrongly availed **and utilised** —
from the date of utilisation until the date of reversal/payment. For a claim
that has not (yet) been reversed, the model dates the utilisation to the
period's GSTR-3B due date (the assumed utilisation point; the actual filing
date, if known, is supplied by the caller).

``interest_paise`` is an exact integer, half-up rounded, never float:

    interest = round(principal_paise x rate% x days / (100 x 365))
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from taxrecon.rules.decision_params import load_decision_params

__all__ = ["interest_between", "interest_paise"]


def interest_paise(
    principal_paise: int,
    from_date: date,
    to_date: date,
    *,
    rate_pct: Decimal | None = None,
) -> int:
    """Exact integer interest (paise) from ``from_date`` to ``to_date``.

    Pure function of its arguments — never reads the wall clock. A negative
    range (``to_date`` before ``from_date``) is an error: the caller decides
    whether utilisation has happened yet; no interest accrues before it.
    """
    if not isinstance(principal_paise, int) or isinstance(principal_paise, bool):
        raise TypeError(f"principal_paise must be an integer, got {type(principal_paise).__name__}")
    if principal_paise < 0:
        raise ValueError("principal_paise cannot be negative")
    if not isinstance(from_date, date) or not isinstance(to_date, date):
        raise TypeError("from_date and to_date must be dates")
    if to_date < from_date:
        raise ValueError(
            f"to_date ({to_date}) precedes from_date ({from_date}); "
            "interest runs from utilisation, not before it"
        )
    params = load_decision_params()
    rate = rate_pct if rate_pct is not None else params.s50_3_interest_rate_pct
    if Decimal(str(rate)) < 0:
        raise ValueError("rate_pct cannot be negative")
    days = (to_date - from_date).days
    denominator = Decimal(params.interest_day_count_denominator)
    numerator = Decimal(principal_paise) * Decimal(str(rate)) * Decimal(days)
    return int(
        (numerator / (Decimal(100) * denominator)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )


def interest_between(
    principal_paise: int,
    from_date: date,
    to_date: date,
    *,
    rate_pct: Decimal | None = None,
) -> dict[str, object]:
    """Interest plus the components the decision card reports."""
    params = load_decision_params()
    effective_rate = rate_pct if rate_pct is not None else params.s50_3_interest_rate_pct
    return {
        "interest_paise": interest_paise(
            principal_paise, from_date, to_date, rate_pct=effective_rate
        ),
        "principal_paise": principal_paise,
        "rate_pct": str(effective_rate),
        "days": (to_date - from_date).days,
        "day_count": f"actual/{params.interest_day_count_denominator}",
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
    }
