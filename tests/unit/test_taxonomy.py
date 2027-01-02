"""Taxonomy unit tests: LABELLING rules 15–24 and their precedence (P4-03).

Pure functions over fixture-style rows — no DB, no gold file, no model. The
gold-set acceptance test lives in ``test_diagnosis_prepass_gold.py``.
"""

from __future__ import annotations

from datetime import date

from taxrecon.engine.taxonomy import (
    CONFIDENCE_ELIMINATION,
    CONFIDENCE_POSITIVE,
    build_context,
    diagnose_context,
    head_mode,
    s16_4_cutoff,
)

VALID = "27AAAPZ1234C1Z2"  # Maharashtra supplier
VALID_KAR = "29AAAPZ1234C1ZY"  # same PAN, Karnataka (check digit valid)
OTHER = "29BBBQU5678D1Z7"  # different PAN, Karnataka
VALID_2 = "07CCCPR9012E1ZS"  # Delhi supplier
BAD = "27AAAPZ1234C1Z3"  # check digit fails


def _line(line_id: str, **overrides: object) -> dict:
    row = {
        "line_id": line_id,
        "gstin": VALID,
        "invoice_no": f"INV-{line_id}",
        "invoice_date": "2026-05-04",
        "taxable_paise": 100000,
        "total_paise": 118000,
        "igst_paise": 18000,
        "cgst_paise": 0,
        "sgst_paise": 0,
        "cess_paise": 0,
        "doc_type": "invoice",
    }
    row.update(overrides)
    return row


def _diagnose(register: list[dict], gstr2b: list[dict], as_of: str | None = None):
    ctx = build_context(register, gstr2b, as_of)
    return ctx, diagnose_context(ctx)


# --- duplicate (rule 15) ---------------------------------------------------


def test_duplicate_chains_within_rupee_tolerance_inclusive() -> None:
    register = [
        _line("r1", invoice_no="INV-DUP", total_paise=90000 + 16200),
        _line("r2", invoice_no="INV-DUP", taxable_paise=90050, total_paise=90100 + 16200),
        _line("r3", invoice_no="INV-DUP", taxable_paise=90100, total_paise=90200 + 16200),
    ]
    _, verdicts = _diagnose(register, [])
    assert verdicts["r1"].cause != "duplicate"
    assert verdicts["r2"].cause == "duplicate"
    assert verdicts["r3"].cause == "duplicate"  # chains within ₹1 of the previous line


def test_duplicate_boundary_exactly_rupee_is_duplicate() -> None:
    register = [
        _line("r1", invoice_no="INV-EDGE", total_paise=118000),
        _line("r2", invoice_no="INV-EDGE", taxable_paise=100100, total_paise=118100),
    ]
    _, verdicts = _diagnose(register, [])
    assert verdicts["r2"].cause == "duplicate"


def test_duplicate_boundary_over_rupee_is_not_duplicate() -> None:
    register = [
        _line("r1", invoice_no="INV-EDGE", total_paise=118000),
        _line("r2", invoice_no="INV-EDGE", taxable_paise=100200, total_paise=118200),
    ]
    _, verdicts = _diagnose(register, [])
    assert verdicts["r2"].cause != "duplicate"


def test_duplicate_is_per_side() -> None:
    register = [_line("r1", invoice_no="INV-X")]
    two_b = [
        _line("b1", invoice_no="INV-X"),
        _line("b2", invoice_no="INV-X"),
    ]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["b1"].cause != "duplicate"
    assert verdicts["b2"].cause == "duplicate"


# --- invalid_gstin (rule 16) -----------------------------------------------


def test_invalid_gstin_register_line() -> None:
    register = [_line("r1", gstin=BAD)]
    _, verdicts = _diagnose(register, [])
    assert verdicts["r1"].cause == "invalid_gstin"
    assert verdicts["r1"].confidence == CONFIDENCE_POSITIVE


def test_invalid_gstin_beats_credit_note_unpaired_but_loses_to_duplicate() -> None:
    register = [
        _line("r1", gstin=BAD, invoice_no="CN-1", doc_type="credit_note"),
        _line("r2", gstin=BAD, invoice_no="CN-1", doc_type="credit_note"),
    ]
    _, verdicts = _diagnose(register, [])
    # duplicate (precedence 1) beats invalid_gstin (precedence 2)
    assert verdicts["r2"].cause == "duplicate"


# --- rcm (rule 17) ----------------------------------------------------------


def test_rcm_wins_over_timing_when_supplier_absent() -> None:
    register = [_line("r1", invoice_no="INV-RCM", is_rcm=True)]
    _, verdicts = _diagnose(register, [])  # 2B wholly empty
    assert verdicts["r1"].cause == "rcm"


# --- sec_17_5_blocked (rule 18) --------------------------------------------


def test_blocked_by_keyword() -> None:
    register = [
        _line("r1", item_description="motor vehicle - company SUV purchase"),
    ]
    _, verdicts = _diagnose(register, [_line("b1", invoice_no="INV-r1")])
    assert verdicts["r1"].cause == "sec_17_5_blocked"


def test_blocked_never_inferred_without_description() -> None:
    register = [_line("r1")]  # identical to gold blocked fixtures but no description
    _, verdicts = _diagnose(register, [_line("b1", invoice_no="INV-r1")])
    assert verdicts["r1"].cause == "insufficient_evidence"


# --- sec_16_4_expired (rule 19) ---------------------------------------------


def test_16_4_cutoff_uses_financial_year_boundaries() -> None:
    # FY 2024-25 ends 2025-03-31; the first 30 November after is 2025-11-30.
    assert s16_4_cutoff("2024-08-15") == date(2025, 11, 30)
    assert s16_4_cutoff("2025-03-31") == date(2025, 11, 30)
    # FY 2025-26 ends 2026-03-31; cutoff is 2026-11-30.
    assert s16_4_cutoff("2025-04-01") == date(2026, 11, 30)
    assert s16_4_cutoff("2026-03-20") == date(2026, 11, 30)


def test_16_4_after_cutoff_is_expired() -> None:
    register = [_line("r1", invoice_date="2024-08-15")]
    two_b = [_line("b1", invoice_no="INV-r1", invoice_date="2024-08-15")]
    _, verdicts = _diagnose(register, two_b, as_of="2026-06-30")
    assert verdicts["r1"].cause == "sec_16_4_expired"


def test_16_4_exactly_at_cutoff_is_not_expired() -> None:
    register = [_line("r1", invoice_date="2024-08-15")]
    two_b = [_line("b1", invoice_no="INV-r1", invoice_date="2024-08-15")]
    _, verdicts = _diagnose(register, two_b, as_of="2025-11-30")
    assert verdicts["r1"].cause == "insufficient_evidence"


def test_16_4_missing_as_of_date_never_expires() -> None:
    register = [_line("r1", invoice_date="2020-08-15")]
    _, verdicts = _diagnose(register, [], as_of=None)
    assert verdicts["r1"].cause != "sec_16_4_expired"


def test_16_4_beats_tax_head_mismatch_when_both_visible() -> None:
    register = [_line("r1", invoice_date="2025-02-20", invoice_no="INV-EXP")]
    two_b = [
        _line(
            "b1",
            invoice_no="INV-EXP",
            invoice_date="2025-02-20",
            igst_paise=0,
            cgst_paise=9000,
            sgst_paise=9000,
        )
    ]
    _, verdicts = _diagnose(register, two_b, as_of="2026-06-30")
    assert verdicts["r1"].cause == "sec_16_4_expired"


# --- pos_or_branch_mismatch (rule 20) ---------------------------------------


def test_pos_requires_head_swap() -> None:
    register = [
        _line(
            "r1",
            gstin=VALID_KAR,
            invoice_no="INV-POS",
            cgst_paise=6750,
            sgst_paise=6750,
            igst_paise=0,
        )
    ]
    two_b = [
        _line(
            "b1",
            invoice_no="INV-POS",
            cgst_paise=6750,
            sgst_paise=6750,
            igst_paise=0,
        )
    ]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause == "insufficient_evidence"


def test_pos_same_pan_different_state_with_swap() -> None:
    register = [_line("r1", gstin=VALID, invoice_no="INV-POS")]
    two_b = [
        _line(
            "b1",
            gstin=VALID_KAR,
            invoice_no="INV-POS",
            igst_paise=0,
            cgst_paise=8100,
            sgst_paise=8100,
        )
    ]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause == "pos_or_branch_mismatch"


# --- tax_head_mismatch (rule 21) ---------------------------------------------


def test_tax_head_mismatch_igst_vs_intra() -> None:
    register = [_line("r1", invoice_no="INV-TH")]
    two_b = [
        _line(
            "b1",
            invoice_no="INV-TH",
            igst_paise=0,
            cgst_paise=9000,
            sgst_paise=9000,
        )
    ]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause == "tax_head_mismatch"


def test_tax_head_mismatch_cess_added_still_counts() -> None:
    register = [_line("r1", invoice_no="INV-TH")]
    two_b = [_line("b1", invoice_no="INV-TH", igst_paise=17000, cess_paise=1000)]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause == "tax_head_mismatch"


def test_tax_head_mismatch_requires_same_gstin() -> None:
    register = [_line("r1", invoice_no="INV-TH")]
    two_b = [
        _line(
            "b1",
            gstin=OTHER,
            invoice_no="INV-TH",
            igst_paise=0,
            cgst_paise=9000,
            sgst_paise=9000,
        )
    ]
    _, verdicts = _diagnose(register, two_b)
    # same key, different GSTIN: no pos (different PAN), no tax_head (GSTIN differs)
    assert verdicts["r1"].cause != "tax_head_mismatch"


# --- value_or_rate_variance (rule 22) ----------------------------------------


def test_value_variance_over_rupee() -> None:
    register = [_line("r1", invoice_no="INV-VV")]
    two_b = [
        _line(
            "b1",
            invoice_no="INV-VV",
            taxable_paise=95000,
            igst_paise=17100,
            total_paise=112100,
        )
    ]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause == "value_or_rate_variance"


def test_value_variance_exactly_rupee_is_not_variance() -> None:
    register = [_line("r1", invoice_no="INV-VV", total_paise=118000)]
    two_b = [
        _line(
            "b1",
            invoice_no="INV-VV",
            taxable_paise=100100,
            igst_paise=17900,
            total_paise=118000,
        )
    ]
    _, verdicts = _diagnose(register, two_b)
    # totals equal (118000 both); heads differ by exactly ₹1 (not > ₹1): no cause
    assert verdicts["r1"].cause == "insufficient_evidence"


# --- credit_note_unpaired (rule 23) ------------------------------------------


def test_credit_note_unpaired_labels_the_orphan_note() -> None:
    register = [
        _line("r1", invoice_no="INV-CN-1"),
        _line(
            "r2",
            invoice_no="CN-CN-1",
            doc_type="credit_note",
            total_paise=59000,
            taxable_paise=50000,
            igst_paise=9000,
        ),
    ]
    _, verdicts = _diagnose(register, [])
    assert verdicts["r2"].cause == "credit_note_unpaired"
    assert verdicts["r1"].cause != "credit_note_unpaired"


def test_credit_note_with_same_supplier_note_on_other_side_is_not_unpaired() -> None:
    register = [
        _line(
            "r1",
            invoice_no="CN-PAIRED",
            doc_type="credit_note",
            taxable_paise=50000,
            igst_paise=9000,
            total_paise=59000,
        ),
    ]
    two_b = [
        _line(
            "b1",
            invoice_no="CN-PAIRED",
            doc_type="credit_note",
            taxable_paise=50000,
            igst_paise=9000,
            total_paise=59000,
        ),
    ]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause != "credit_note_unpaired"


# --- timing_not_filed (rule 24) ----------------------------------------------


def test_timing_requires_supplier_wholly_absent() -> None:
    register = [_line("r1", invoice_no="INV-TM")]
    two_b = [_line("b1", gstin=OTHER, invoice_no="INV-OTHER")]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause == "timing_not_filed"


def test_timing_not_filed_when_supplier_filed() -> None:
    register = [_line("r1", invoice_no="INV-TM")]
    two_b = [_line("b1", invoice_no="INV-OTHER-1")]  # same supplier, different invoice
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause != "timing_not_filed"


def test_timing_presence_is_judged_at_pan_level() -> None:
    # A filing under the same PAN for a different state GSTIN is the same
    # supplier present — never timing.
    register = [_line("r1", gstin=VALID_KAR, invoice_no="INV-TM")]
    two_b = [_line("b1", gstin=VALID, invoice_no="INV-OTHER-1")]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause != "timing_not_filed"


# --- elimination and confidence ------------------------------------------------


def test_elimination_verdict_has_low_confidence() -> None:
    register = [_line("r1", invoice_no="INV-NOTHING")]
    two_b = [_line("b1", invoice_no="INV-OTHER")]
    _, verdicts = _diagnose(register, two_b)
    assert verdicts["r1"].cause == "insufficient_evidence"
    assert verdicts["r1"].rule == "elimination"
    assert verdicts["r1"].confidence == CONFIDENCE_ELIMINATION


def test_head_mode_classification() -> None:
    ctx = build_context(
        [
            _line("a", igst_paise=18000, cgst_paise=0, sgst_paise=0),
            _line("b", igst_paise=0, cgst_paise=9000, sgst_paise=9000),
            _line("c", igst_paise=5000, cgst_paise=2000, sgst_paise=2000),
        ],
        [],
    )
    modes = {line.line_id: head_mode(line) for line in ctx.register}
    assert modes == {"a": "igst", "b": "intra", "c": "mixed"}
