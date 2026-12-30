"""T3 carry-forward search: cross-month timing links (plan 05 §7.4, P1-10).

A still-unmatched line is searched against the other side's snapshots from the
adjacent periods ±1 using the T1/T2 rules; a hit is timing, not a mismatch.
The lookup is only ever asked for the adjacent periods, so a line from three
months ago is never auto-linked.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from taxrecon.engine.matching import MatchThresholds, _t1, _t2_score
from taxrecon.engine.normalise import InvoiceLine

CARRY_WINDOW = 1  # adjacent periods only (plan 05 §7.4)

CarryLookup = Callable[[str, str], list[InvoiceLine]]


def adjacent_periods(period: str, window: int = CARRY_WINDOW) -> list[str]:
    """The periods ±window around ``period``, prior month first."""
    base = int(period[:4]) * 12 + int(period[5:7]) - 1
    periods: list[str] = []
    for delta in (-window, window):
        year, month_index = divmod(base + delta, 12)
        periods.append(f"{year:04d}-{month_index + 1:02d}")
    return periods


@dataclass(frozen=True)
class CarryHit:
    """One accepted timing link for a current-run line."""

    line_id: str
    other_line_id: str
    period: str
    tier: int
    score: float


@dataclass(frozen=True)
class CarryResult:
    hits: dict[str, CarryHit]
    ambiguous: frozenset[str]


def _carry_tier(
    a: InvoiceLine, b: InvoiceLine, thresholds: MatchThresholds
) -> tuple[int, float] | None:
    """T1/T2 rules applied to a (current line, adjacent-period line) pair.

    The same gates as the main candidate loop apply: credit notes only carry
    against credit notes, and amendment rows pair separately (P3).
    """
    if a.doc_type != b.doc_type:
        return None
    if a.amendment_of or b.amendment_of:
        return None
    tier = _t1(a, b, thresholds.amount_tolerance_paise)
    if tier is not None:
        return 1, 95.0
    scored = _t2_score(a, b, thresholds)
    if scored is not None and scored[0] >= thresholds.t2_min_score:
        return 2, scored[0]
    return None


def find_carry_hits(
    open_lines: list[InvoiceLine],
    *,
    other_side: str,
    period: str,
    lookup: CarryLookup,
    thresholds: MatchThresholds,
) -> CarryResult:
    """Search the other side's adjacent-period lines for each open line.

    Assignment is 1:1 and deterministic (input order, prior month first): a
    line with several carry candidates, or an external line claimed by several
    lines, stays ambiguous instead of being auto-linked.
    """
    external: list[tuple[str, InvoiceLine]] = []
    for adjacent in adjacent_periods(period):
        for line in lookup(other_side, adjacent):
            external.append((adjacent, line))

    candidates: dict[str, list[tuple[str, int, float, InvoiceLine]]] = {}
    for line in open_lines:
        for adjacent, ext in external:
            hit = _carry_tier(line, ext, thresholds)
            if hit is not None:
                candidates.setdefault(line.line_id, []).append((adjacent, hit[0], hit[1], ext))

    claims: dict[str, list[str]] = {}
    for line_id, found in candidates.items():
        for _adjacent, _tier, _score, ext in found:
            claims.setdefault(ext.line_id, []).append(line_id)

    hits: dict[str, CarryHit] = {}
    ambiguous: set[str] = set()
    for line_id, found in candidates.items():
        if len(found) > 1:
            ambiguous.add(line_id)
            continue
        adjacent, tier, score, ext = found[0]
        if len(claims.get(ext.line_id, [])) > 1:
            ambiguous.add(line_id)
            continue
        hits[line_id] = CarryHit(
            line_id=line_id, other_line_id=ext.line_id, period=adjacent, tier=tier, score=score
        )
    return CarryResult(hits=hits, ambiguous=frozenset(ambiguous))
