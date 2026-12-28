"""Deterministic match engine, tiers T0-T2 (plan 05 §7.4). T3 is a P3 hook."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml
from rapidfuzz.fuzz import ratio as fuzz_ratio

from taxrecon.engine.normalise import InvoiceLine, parse_date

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


def _date_score(a: InvoiceLine, b: InvoiceLine, window: int) -> float:
    try:
        days = abs((parse_date(a.invoice_date) - parse_date(b.invoice_date)).days)
    except ValueError:
        return 0.0
    if days > window:
        return 0.0
    return max(0.0, 1.0 - days / window)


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
    av, bv = set(a.invoice_key_variants[1:]), set(b.invoice_key_variants[1:])
    shared = av & bv
    if not shared or not _within(a.total_paise, b.total_paise, tol):
        return None
    shared_sorted = sorted(shared)
    for idx, v in enumerate(a.invoice_key_variants[1:], start=2):
        if v in shared:
            return idx
    return 2


def _t2_score(a: InvoiceLine, b: InvoiceLine, t: MatchThresholds) -> tuple[float, str] | None:
    same_gstin = a.gstin.upper() == b.gstin.upper()
    same_pan = not same_gstin and a.pan is not None and a.pan == b.pan
    if not (same_gstin or same_pan):
        return None
    date_ok = _date_score(a, b, t.date_window_days) > 0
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


def match(
    register: list[InvoiceLine],
    gstr2b: list[InvoiceLine],
    thresholds: MatchThresholds | None = None,
    t3_lookup: object | None = None,
) -> MatchResult:
    """Assign exactly one bucket per line (plan 05 §7.4)."""
    t = thresholds or load_thresholds()
    outcomes: dict[str, MatchOutcome] = {}
    rejected_register = [ln for ln in register if ln.is_rcm]
    active_register = [ln for ln in register if not ln.is_rcm]

    candidates: list[tuple[str, str, int, float, str]] = []  # (reg_id, 2b_id, tier, score, method)
    for a in active_register:
        for b in gstr2b:
            if a.doc_type != b.doc_type:
                continue  # credit notes match only credit notes; invoices not notes
            if a.amendment_of or b.amendment_of:
                continue  # amendments pair separately (P3)
            if _t0(a, b):
                candidates.append((a.line_id, b.line_id, 0, 100.0, "t0_exact"))
                continue
            if (tier := _t1(a, b, t.amount_tolerance_paise)) is not None:
                candidates.append((a.line_id, b.line_id, 1, 95.0, f"t1_variant:{tier}"))
                continue
            t2 = _t2_score(a, b, t)
            if t2 is not None and t2[0] >= t.t2_min_score:
                candidates.append((a.line_id, b.line_id, 2, round(t2[0], 4), t2[1]))

    candidates.sort(key=lambda c: (c[2], -c[3], c[0], c[1]))

    accepted_by_reg: dict[str, list] = {}
    accepted_by_2b: dict[str, list] = {}
    for c in candidates:
        if len(accepted_by_reg.get(c[0], [])) < 2:
            accepted_by_reg.setdefault(c[0], []).append(c)
        if len(accepted_by_2b.get(c[1], [])) < 2:
            accepted_by_2b.setdefault(c[1], []).append(c)

    ambiguous_2b = {two_id for two_id, accepts in accepted_by_2b.items() if len(accepts) >= 2}

    used_2b: set[str] = set()
    for reg_id, accepts in accepted_by_reg.items():
        if len(accepts) >= 2:
            outcomes[reg_id] = MatchOutcome(bucket="ambiguous", notes=["multiple_candidates"])
            for c in accepts:
                if c[1] not in used_2b:
                    outcomes[c[1]] = MatchOutcome(bucket="ambiguous", notes=["multiple_candidates"])
                    used_2b.add(c[1])
            continue
        tier, score, method = accepts[0][2], accepts[0][3], accepts[0][4]
        two_id = accepts[0][1]
        if two_id in used_2b or two_id in ambiguous_2b:
            continue
        a = next(x for x in active_register if x.line_id == reg_id)
        b = next(x for x in gstr2b if x.line_id == two_id)
        used_2b.add(two_id)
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

    for ln in active_register:
        if ln.line_id not in outcomes:
            outcomes[ln.line_id] = MatchOutcome(bucket="open", method="no_counterpart")
    for ln in rejected_register:
        outcomes[ln.line_id] = MatchOutcome(bucket="rcm", method="rcm_excluded")
    for ln in gstr2b:
        if ln.line_id not in outcomes:
            outcomes[ln.line_id] = MatchOutcome(bucket="missing", method="no_register_line")

    summary: dict[str, int] = {}
    for o in outcomes.values():
        summary[o.bucket] = summary.get(o.bucket, 0) + 1
    return MatchResult(outcomes=outcomes, summary=summary)
