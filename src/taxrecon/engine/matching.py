"""Deterministic match engine, tiers T0-T2 (plan 05 §7.4). T3 is a P3 hook."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml
from rapidfuzz.fuzz import ratio as fuzz_ratio

from taxrecon.engine.normalise import (
    InvoiceLine,
    invoice_key_from_norm,
    normalise_invoice_no,
    parse_date,
)

RULES_DIR = Path(__file__).resolve().parent.parent / "rules"


@dataclass(frozen=True)
class MatchThresholds:
    t2_min_score: float = 0.80
    t2_margin: float = 0.10
    date_window_days: int = 45
    amount_tolerance_paise: int = 100
    tax_head_tolerance_paise: int = 100
    w_token: float = 0.50
    w_amount: float = 0.30
    w_date: float = 0.20


@lru_cache(maxsize=1)
def load_thresholds(path: Path | None = None) -> MatchThresholds:
    data = yaml.safe_load((path or RULES_DIR / "match_thresholds.yaml").read_text(encoding="utf-8"))
    weights = data.pop("weights", {})
    return MatchThresholds(**{**data, **{f"w_{k}": v for k, v in weights.items()}})


BUCKETS = ("matched", "matched_with_diff", "open", "missing", "ambiguous")


@dataclass
class MatchOutcome:
    bucket: str
    tier: int | None = None
    score: float | None = None
    counterpart_line_id: str | None = None
    method: str = ""
    tax_diff: dict[str, int] | None = None
    eligible_paise: int | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class MatchResult:
    outcomes: dict[str, MatchOutcome] = field(default_factory=dict)  # by line_id (both sides)
    summary: dict[str, int] = field(default_factory=dict)


def _token_similarity(a: InvoiceLine, b: InvoiceLine) -> float:
    return fuzz_ratio(a.invoice_key, b.invoice_key) / 100.0


def _amount_score(a: InvoiceLine, b: InvoiceLine, tol: int) -> float:
    diff = abs(a.total_paise - b.total_paise)
    if diff == 0:
        return 1.0
    if diff > tol:
        return 0.0
    return max(0.0, 1.0 - diff / tol)


def _date_days(a: InvoiceLine, b: InvoiceLine) -> int | None:
    try:
        return abs((parse_date(a.invoice_date) - parse_date(b.invoice_date)).days)
    except ValueError:
        return None


def _date_score(a: InvoiceLine, b: InvoiceLine, window: int) -> float:
    days = _date_days(a, b)
    if days is None or days > window:
        return 0.0
    return 1.0 - days / window


def _within(a: int, b: int, tol: int) -> bool:
    return abs(a - b) <= tol


def _tax_head_diff(a: InvoiceLine, b: InvoiceLine, tol: int) -> dict[str, int] | None:
    deltas = {
        "igst": b.igst_paise - a.igst_paise,
        "cgst": b.cgst_paise - a.cgst_paise,
        "sgst": b.sgst_paise - a.sgst_paise,
        "cess": b.cess_paise - a.cess_paise,
    }
    if all(abs(d) <= tol for d in deltas.values()):
        return None
    return deltas


def _eligible(a: InvoiceLine, b: InvoiceLine) -> int:
    return min(a.taxable_paise, b.taxable_paise)


def _t0(a: InvoiceLine, b: InvoiceLine) -> bool:
    return (
        a.invoice_key == b.invoice_key
        and a.gstin.upper() == b.gstin.upper()
        and a.total_paise == b.total_paise
        and a.doc_type == b.doc_type
    )


def _t1(a: InvoiceLine, b: InvoiceLine, tol: int) -> int | None:
    if a.gstin.upper() != b.gstin.upper() or a.doc_type != b.doc_type:
        return None
    if not _within(a.total_paise, b.total_paise, tol):
        return None
    b_variants = set(b.invoice_key_variants)
    for idx, variant in enumerate(a.invoice_key_variants, start=1):
        if variant in b_variants:
            return idx
    return None


def _t2_score(a: InvoiceLine, b: InvoiceLine, t: MatchThresholds) -> tuple[float, str] | None:
    same_gstin = a.gstin.upper() == b.gstin.upper()
    same_pan = not same_gstin and a.pan is not None and a.pan == b.pan
    if not (same_gstin or same_pan):
        return None
    # The date window is inclusive: exactly 45 days apart is still a candidate
    # (score contribution 0), 46 days is not (plan 05 §7.4).
    days = _date_days(a, b)
    date_ok = days is not None and days <= t.date_window_days
    amount_ok = _within(a.total_paise, b.total_paise, t.amount_tolerance_paise) or _within(
        a.taxable_paise, b.taxable_paise, t.amount_tolerance_paise
    )
    if not (date_ok and amount_ok):
        return None
    score = (
        t.w_token * _token_similarity(a, b)
        + t.w_amount * _amount_score(a, b, t.amount_tolerance_paise)
        + t.w_date * _date_score(a, b, t.date_window_days)
    )
    if same_pan:
        score *= 0.5  # GSTIN-typo candidate: penalty, never auto-accept
    return score, ("pan_penalty" if same_pan else "t2_fuzzy")


def _superseded_2b_ids(gstr2b: list[InvoiceLine]) -> set[str]:
    """Ids of 2B lines superseded by a later amendment of the same document.

    An amended record carries ``amendment_of`` (the original document number,
    plan 05 §7.3). Per the gold-set rules an original record amended anywhere
    in the file is superseded — it is neither a pair candidate nor a `missing`
    line — and only the latest amendment of a document is effective. Earlier
    amendments of the same document are superseded in turn.
    """

    def key_of(no_raw: str) -> str:
        return invoice_key_from_norm(normalise_invoice_no(no_raw))

    by_amendment: dict[str, list[InvoiceLine]] = {}
    for line in gstr2b:
        if line.amendment_of:
            by_amendment.setdefault(key_of(line.amendment_of), []).append(line)

    superseded: set[str] = set()
    for original_key, amendments in by_amendment.items():
        amendments.sort(key=lambda ln: (ln.invoice_date, ln.source_row or 0, ln.line_id))
        for line in amendments[:-1]:
            superseded.add(line.line_id)
        for line in gstr2b:
            if line.amendment_of:
                continue
            if invoice_key_from_norm(line.invoice_no_norm) == original_key:
                superseded.add(line.line_id)
    return superseded


def match(
    register: list[InvoiceLine],
    gstr2b: list[InvoiceLine],
    thresholds: MatchThresholds | None = None,
    t3_lookup: Callable[[str, str], list[InvoiceLine]] | None = None,
    period: str | None = None,
) -> MatchResult:
    """Assign exactly one bucket per line (plan 05 §7.4).

    ``t3_lookup(side, period)`` returns the other side's lines from an adjacent
    period; when it and ``period`` are given, still-unmatched lines are linked
    across months as T3 carry-forwards (timing, not mismatch).
    """
    t = thresholds or load_thresholds()
    outcomes: dict[str, MatchOutcome] = {}
    rejected_register = [ln for ln in register if ln.is_rcm]
    active_register = [ln for ln in register if not ln.is_rcm]
    superseded = _superseded_2b_ids(gstr2b)
    active_2b = [ln for ln in gstr2b if ln.line_id not in superseded]

    candidates: list[tuple[str, str, int, float, str]] = []  # (reg_id, 2b_id, tier, score, method)
    for a in active_register:
        for b in active_2b:
            if a.doc_type != b.doc_type:
                continue  # credit notes match only credit notes; invoices not notes
            # Amendment records pair only on exact own-key equality. An amendment
            # never bridges to another record via T1 number-variants or T2 fuzzy:
            # pairing an amendment line with a divergent key is a false match.
            amendment_involved = bool(a.amendment_of or b.amendment_of)
            if amendment_involved and a.invoice_key != b.invoice_key:
                continue
            if _t0(a, b):
                candidates.append((a.line_id, b.line_id, 0, 100.0, "t0_exact"))
                continue
            if (tier := _t1(a, b, t.amount_tolerance_paise)) is not None:
                candidates.append((a.line_id, b.line_id, 1, 95.0, f"t1_variant:{tier}"))
                continue
            t2 = _t2_score(a, b, t)
            if t2 is not None and t2[0] >= t.t2_min_score:
                candidates.append((a.line_id, b.line_id, 2, round(t2[0], 4), t2[1]))

    reg_by_id = {ln.line_id: ln for ln in active_register}
    two_by_id = {ln.line_id: ln for ln in active_2b}
    free_reg = set(reg_by_id)
    free_2b = set(two_by_id)
    ambiguous: set[str] = set()
    pairs: list[tuple[str, str, int, float, str]] = []

    for tier in (0, 1, 2):
        tier_edges = [
            c for c in candidates if c[2] == tier and c[0] in free_reg and c[1] in free_2b
        ]
        if not tier_edges:
            continue
        seeds: set[str] = set()
        if tier == 2:
            by_line: dict[str, list[tuple[str, str, int, float, str]]] = {}
            for c in tier_edges:
                by_line.setdefault(c[0], []).append(c)
                by_line.setdefault(c[1], []).append(c)
            accepted_top: dict[str, str] = {}
            for line, es in by_line.items():
                es.sort(key=lambda c: (-c[3], c[0], c[1]))
                if len(es) == 1 or es[0][3] - es[1][3] >= t.t2_margin:
                    top = es[0]
                    accepted_top[line] = top[1] if line == top[0] else top[0]
                else:
                    seeds.add(line)
            edges = [
                c
                for c in tier_edges
                if accepted_top.get(c[0]) == c[1] and accepted_top.get(c[1]) == c[0]
            ]
        else:
            edges = tier_edges
            deg: dict[str, int] = {}
            for c in tier_edges:
                deg[c[0]] = deg.get(c[0], 0) + 1
                deg[c[1]] = deg.get(c[1], 0) + 1
            seeds |= {n for n, d in deg.items() if d >= 2}

        adj: dict[str, set[str]] = {}
        for c in tier_edges:
            adj.setdefault(c[0], set()).add(c[1])
            adj.setdefault(c[1], set()).add(c[0])
        comp: set[str] = set(seeds)
        frontier = list(seeds)
        while frontier:
            node = frontier.pop()
            for nb in adj.get(node, ()):
                if nb not in comp:
                    comp.add(nb)
                    frontier.append(nb)
        ambiguous |= comp

        for c in sorted(edges, key=lambda c: (c[2], -c[3], c[0], c[1])):
            if c[0] in comp or c[1] in comp:
                continue
            if c[0] in free_reg and c[1] in free_2b:
                pairs.append((c[0], c[1], c[2], c[3], c[4]))
                free_reg.discard(c[0])
                free_2b.discard(c[1])
        free_reg -= comp
        free_2b -= comp

    for reg_id, two_id, tier, score, method in pairs:
        a, b = reg_by_id[reg_id], two_by_id[two_id]
        head_diff = _tax_head_diff(a, b, t.tax_head_tolerance_paise)
        if head_diff is None:
            outcomes[reg_id] = MatchOutcome(
                bucket="matched", tier=tier, score=score, counterpart_line_id=two_id, method=method
            )
            outcomes[two_id] = MatchOutcome(
                bucket="matched", tier=tier, score=score, counterpart_line_id=reg_id, method=method
            )
        else:
            outcomes[reg_id] = MatchOutcome(
                bucket="matched_with_diff",
                tier=tier,
                score=score,
                counterpart_line_id=two_id,
                method=method,
                tax_diff=head_diff,
                eligible_paise=_eligible(a, b),
            )
            outcomes[two_id] = MatchOutcome(
                bucket="matched_with_diff",
                tier=tier,
                score=score,
                counterpart_line_id=reg_id,
                method=method,
                tax_diff={k: -v for k, v in head_diff.items()},
                eligible_paise=_eligible(a, b),
            )
    for line_id in ambiguous:
        outcomes[line_id] = MatchOutcome(bucket="ambiguous", notes=["multiple_candidates"])

    # T3 carry-forward (plan 05 §7.4, P1-10): timing links for still-unmatched
    # lines from the other side's adjacent-period snapshots.
    if t3_lookup is not None and period is not None:
        from taxrecon.engine.carryforward import find_carry_hits

        for open_lines, other_side in (
            ([ln for ln in active_register if ln.line_id not in outcomes], "gstr2b"),
            ([ln for ln in active_2b if ln.line_id not in outcomes], "register"),
        ):
            if not open_lines:
                continue
            carry = find_carry_hits(
                open_lines,
                other_side=other_side,
                period=period,
                lookup=t3_lookup,
                thresholds=t,
            )
            for line_id, hit in carry.hits.items():
                outcomes[line_id] = MatchOutcome(
                    bucket="matched",
                    tier=3,
                    score=hit.score,
                    counterpart_line_id=hit.other_line_id,
                    method=f"t3_carry_from:{hit.period}",
                    notes=[f"carry_from:{hit.period}"],
                )
            for line_id in carry.ambiguous:
                outcomes[line_id] = MatchOutcome(
                    bucket="ambiguous", notes=["multiple_carry_candidates"]
                )

    for ln in active_register:
        if ln.line_id not in outcomes:
            outcomes[ln.line_id] = MatchOutcome(bucket="open", method="no_counterpart")
    for ln in rejected_register:
        outcomes[ln.line_id] = MatchOutcome(bucket="rcm", method="rcm_excluded")
    for ln in gstr2b:
        if ln.line_id in superseded:
            # Amended by a later 2B record of the same document: superseded, not missing.
            outcomes.pop(ln.line_id, None)
            continue
        if ln.line_id not in outcomes:
            outcomes[ln.line_id] = MatchOutcome(bucket="missing", method="no_register_line")

    summary: dict[str, int] = {}
    for o in outcomes.values():
        summary[o.bucket] = summary.get(o.bucket, 0) + 1
    summary["superseded_2b"] = len(superseded)
    return MatchResult(outcomes=outcomes, summary=summary)
