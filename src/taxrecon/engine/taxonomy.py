"""Diagnosis taxonomy: evidence → cause (plan 05 P4-03; LABELLING.md rules 15–24).

Deterministic rules only. Every rule fires on positive evidence visible in the
lines supplied; when no rule fires the verdict is ``insufficient_evidence``
(elimination, LABELLING rule 11) with confidence 0.5 — the correct answer
whenever the evidence given does not establish a cause, never a guess. Multi-cause
precedence is fixed (LABELLING rule 11):

    duplicate → invalid_gstin → rcm → sec_17_5_blocked → sec_16_4_expired
    → pos_or_branch_mismatch → tax_head_mismatch → value_or_rate_variance
    → credit_note_unpaired → timing_not_filed → insufficient_evidence

The pre-pass (``rules/diagnosis_prepass.py``) applies these rules to a real
exception's lines; the gold-set eval (``evals/run_diagnosis_prepass.py``) runs
them per labelled fixture line. Anything the rules cannot prove is
``insufficient_evidence`` at line level; at exception level an incomplete
context (no snapshot lines to reason from, or the exception's own lines cannot
be located) yields ``needs_model`` — the LLM (P4-04) is the fallback, never a
substitute for a provable label.

No wall-clock lookups, no I/O, no LLM anywhere in this module. Dates come in
explicitly (``as_of_date``); a missing ``as_of_date`` simply disables the
``sec_16_4_expired`` rule, it never defaults to "today".
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from taxrecon.engine.gstin import is_valid as gstin_is_valid
from taxrecon.engine.gstin import pan as gstin_pan
from taxrecon.engine.gstin import state_code
from taxrecon.engine.normalise import InvoiceLine, build_line, mark_duplicates

CAUSES: tuple[str, ...] = (
    "duplicate",
    "invalid_gstin",
    "rcm",
    "sec_17_5_blocked",
    "sec_16_4_expired",
    "pos_or_branch_mismatch",
    "tax_head_mismatch",
    "value_or_rate_variance",
    "credit_note_unpaired",
    "timing_not_filed",
    "insufficient_evidence",
)

#: LABELLING rule 11, in order. ``insufficient_evidence`` is the elimination.
CAUSE_PRECEDENCE: tuple[str, ...] = CAUSES[:-1]

CONFIDENCE_POSITIVE = 1.0
CONFIDENCE_ELIMINATION = 0.5
INSUFFICIENT = "insufficient_evidence"

#: Per LABELLING rule 21 / plan 05 §7.4: per-head differences of ₹1 or less are
#: inside the match tolerance; only larger per-head differences count.
HEAD_TOLERANCE_PAISE = 100
TOTAL_TOLERANCE_PAISE = 100

#: Blocked-category keywords (LABELLING rule 18). Keyword matching only: the
#: statutory exceptions inside Section 17(5) are not modelled (documented
#: limitation, lands with the P4 eligibility layer). A line without an
#: ``item_description`` is never ``sec_17_5_blocked``.
BLOCKED_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "motor_vehicle",
        (
            "motor vehicle",
            "motor car",
            "renting of motor",
            "rent a cab",
            "rent-a-cab",
            "suv",
        ),
    ),
    (
        "food_and_beverages",
        (
            "food and beverage",
            "food & beverage",
            "f&b",
            "beverage",
            "catering",
            "catered",
        ),
    ),
    (
        "club_membership",
        (
            "club membership",
            "club fee",
            "gym membership",
        ),
    ),
    (
        "works_contract_immovable",
        (
            "works contract",
            "works-contract",
        ),
    ),
    (
        "free_samples",
        (
            "free sample",
            "free samples",
        ),
    ),
    (
        "goods_lost_stolen",
        (
            "goods lost",
            "goods stolen",
            "lost in transit",
            "stolen",
        ),
    ),
    (
        "personal_consumption",
        (
            "personal consumption",
            "personal expense",
            "personal items",
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class EvidenceContext:
    """The lines the rules reason over (both sides, one period).

    Built by :func:`build_context` from raw row mappings, or directly from
    engine lines (already duplicate-flagged) when a caller has them. The
    context owns its lines — nothing here mutates caller state.
    """

    register: tuple[InvoiceLine, ...]
    gstr2b: tuple[InvoiceLine, ...]
    as_of_date: date | None = None

    def opposite(self, side: str) -> tuple[InvoiceLine, ...]:
        return self.gstr2b if side == "register" else self.register

    def same_side(self, side: str) -> tuple[InvoiceLine, ...]:
        return self.register if side == "register" else self.gstr2b


@dataclass(frozen=True, slots=True)
class Verdict:
    """One line's deterministic diagnosis."""

    cause: str
    rule: str  # the rule code that fired (a CAUSES entry, or "elimination")
    confidence: float


def s16_4_cutoff(invoice_date: date | str) -> date:
    """30 November following the FY end of the invoice (plan 05 §8.1, LABELLING rule 19).

    FY runs 1 Apr – 31 Mar. The first 30 November after the FY end is 30 Nov of
    the calendar year the FY ends in; exactly at the cutoff is not expired.
    """
    parsed = date.fromisoformat(invoice_date) if isinstance(invoice_date, str) else invoice_date
    fy_end_year = parsed.year if parsed.month < 4 else parsed.year + 1
    return date(fy_end_year, 11, 30)


def head_mode(line: InvoiceLine) -> str:
    """Inter-state (IGST-only) vs intra-state (CGST+SGST/UTGST) shape of a line."""
    if line.igst_paise > 0 and line.cgst_paise == 0 and line.sgst_paise == 0:
        return "igst"
    if (line.cgst_paise > 0 or line.sgst_paise > 0) and line.igst_paise == 0:
        return "intra"
    return "mixed"


def build_context(
    register_rows: Sequence[Mapping[str, Any]],
    gstr2b_rows: Sequence[Mapping[str, Any]],
    as_of_date: str | None = None,
) -> EvidenceContext:
    """Row mappings (gold fixtures, or DB-derived rows) → a flagged context.

    Duplicate flags are (re)computed here for both sides so the result is
    identical for identical input rows regardless of caller.
    """
    lines: list[InvoiceLine] = []
    for side, rows in (("register", register_rows), ("gstr2b", gstr2b_rows)):
        for row in rows:
            raw: dict[str, object] = {}
            description = row.get("item_description")
            if description is not None and str(description).strip():
                raw["item_description"] = str(description)
            amendment = row.get("amendment_of")
            lines.append(
                build_line(
                    side=side,
                    line_id=str(row["line_id"]),
                    gstin=str(row["gstin"]),
                    invoice_no=str(row["invoice_no"]),
                    invoice_date=str(row["invoice_date"]),
                    taxable_paise=int(row["taxable_paise"]),
                    total_paise=int(row["total_paise"]),
                    igst_paise=int(row.get("igst_paise", 0)),
                    cgst_paise=int(row.get("cgst_paise", 0)),
                    sgst_paise=int(row.get("sgst_paise", 0)),
                    cess_paise=int(row.get("cess_paise", 0)),
                    doc_type=str(row.get("doc_type", "invoice")),
                    is_rcm=bool(row.get("is_rcm", False)),
                    amendment_of=str(amendment) if amendment is not None else None,
                    raw=raw,
                )
            )
    mark_duplicates(lines)
    as_of: date | None = date.fromisoformat(as_of_date) if as_of_date else None
    return EvidenceContext(
        register=tuple(line for line in lines if line.side == "register"),
        gstr2b=tuple(line for line in lines if line.side == "gstr2b"),
        as_of_date=as_of,
    )


def _same_key_opposite(line: InvoiceLine, ctx: EvidenceContext) -> list[InvoiceLine]:
    return [
        other
        for other in ctx.opposite(line.side)
        if other.invoice_key and other.invoice_key == line.invoice_key
    ]


def _head_difference(a: InvoiceLine, b: InvoiceLine) -> bool:
    return any(
        abs(a_value - b_value) > HEAD_TOLERANCE_PAISE
        for a_value, b_value in (
            (a.igst_paise, b.igst_paise),
            (a.cgst_paise, b.cgst_paise),
            (a.sgst_paise, b.sgst_paise),
            (a.cess_paise, b.cess_paise),
        )
    )


def _rule_duplicate(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    # LABELLING rule 15: all-but-first within ± ₹1 of ANY earlier line in the
    # (side, gstin, key) group — exactly what mark_duplicates flags.
    return bool(line.is_duplicate)


def _rule_invalid_gstin(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    return not gstin_is_valid(line.gstin)


def _rule_rcm(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    return bool(line.is_rcm)


def _rule_sec_17_5_blocked(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    description = line.raw.get("item_description")
    if not description:
        return False
    text = str(description).lower()
    return any(
        keyword in text for _category, keywords in BLOCKED_CATEGORY_KEYWORDS for keyword in keywords
    )


def _rule_sec_16_4_expired(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    if ctx.as_of_date is None or not line.invoice_date:
        return False
    try:
        cutoff = s16_4_cutoff(line.invoice_date)
    except ValueError:
        return False
    return ctx.as_of_date > cutoff


def _rule_pos_or_branch_mismatch(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    line_pan = gstin_pan(line.gstin)
    line_state = state_code(line.gstin)
    if not line_pan or not line_state:
        return False
    for other in _same_key_opposite(line, ctx):
        other_pan = gstin_pan(other.gstin)
        other_state = state_code(other.gstin)
        if not other_pan or not other_state:
            continue
        if other_pan != line_pan or other_state == line_state:
            continue
        if abs(other.total_paise - line.total_paise) > TOTAL_TOLERANCE_PAISE:
            continue
        if {head_mode(line), head_mode(other)} == {"igst", "intra"}:
            return True
    return False


def _rule_tax_head_mismatch(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    for other in _same_key_opposite(line, ctx):
        if other.gstin.upper() != line.gstin.upper():
            continue
        if abs(other.total_paise - line.total_paise) > TOTAL_TOLERANCE_PAISE:
            continue
        if _head_difference(line, other):
            return True
    return False


def _rule_value_or_rate_variance(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    for other in _same_key_opposite(line, ctx):
        if other.gstin.upper() != line.gstin.upper():
            continue
        if abs(other.total_paise - line.total_paise) > TOTAL_TOLERANCE_PAISE:
            return True
        if abs(other.taxable_paise - line.taxable_paise) > TOTAL_TOLERANCE_PAISE:
            return True
    return False


def _rule_credit_note_unpaired(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    if line.doc_type not in ("credit_note", "debit_note"):
        return False
    line_gstin = line.gstin.upper()
    if not line_gstin:
        return False
    for other in ctx.opposite(line.side):
        if other.doc_type in ("credit_note", "debit_note") and other.gstin.upper() == line_gstin:
            return False
    return True


def _rule_timing_not_filed(line: InvoiceLine, ctx: EvidenceContext) -> bool:
    # Register-only invoice and the supplier wholly absent from this period's
    # 2B. Presence is judged at the PAN level: a filing under the same PAN for
    # a different state GSTIN is the same legal supplier present (the branch
    # registration scenario in LABELLING rule 20), so the invoice is
    # insufficient_evidence, never timing_not_filed. A single missing invoice
    # of a filed supplier is likewise insufficient_evidence.
    if line.side != "register":
        return False
    line_gstin = line.gstin.upper().strip()
    if not line_gstin:
        return False
    line_pan = gstin_pan(line.gstin)
    for other in ctx.gstr2b:
        other_gstin = other.gstin.upper().strip()
        if other_gstin == line_gstin:
            return False
        if line_pan and gstin_pan(other.gstin) == line_pan:
            return False
    return True


_RULES: tuple[tuple[str, Callable[[InvoiceLine, EvidenceContext], bool]], ...] = (
    ("duplicate", _rule_duplicate),
    ("invalid_gstin", _rule_invalid_gstin),
    ("rcm", _rule_rcm),
    ("sec_17_5_blocked", _rule_sec_17_5_blocked),
    ("sec_16_4_expired", _rule_sec_16_4_expired),
    ("pos_or_branch_mismatch", _rule_pos_or_branch_mismatch),
    ("tax_head_mismatch", _rule_tax_head_mismatch),
    ("value_or_rate_variance", _rule_value_or_rate_variance),
    ("credit_note_unpaired", _rule_credit_note_unpaired),
    ("timing_not_filed", _rule_timing_not_filed),
)


def diagnose_line(line: InvoiceLine, ctx: EvidenceContext) -> Verdict:
    """Diagnose one line with the LABELLING precedence; elimination last."""
    for cause, rule in _RULES:
        if rule(line, ctx):
            return Verdict(cause=cause, rule=cause, confidence=CONFIDENCE_POSITIVE)
    return Verdict(cause=INSUFFICIENT, rule="elimination", confidence=CONFIDENCE_ELIMINATION)


def diagnose_context(ctx: EvidenceContext) -> dict[str, Verdict]:
    """Verdict for every line in the context, keyed by ``line_id``."""
    return {line.line_id: diagnose_line(line, ctx) for line in (*ctx.register, *ctx.gstr2b)}


__all__ = [
    "BLOCKED_CATEGORY_KEYWORDS",
    "CAUSES",
    "CAUSE_PRECEDENCE",
    "CONFIDENCE_ELIMINATION",
    "CONFIDENCE_POSITIVE",
    "HEAD_TOLERANCE_PAISE",
    "INSUFFICIENT",
    "TOTAL_TOLERANCE_PAISE",
    "EvidenceContext",
    "Verdict",
    "build_context",
    "diagnose_context",
    "diagnose_line",
    "head_mode",
    "s16_4_cutoff",
]
