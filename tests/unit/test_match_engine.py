"""P1-06 match-engine done-when tests: date window, ambiguity, margin, tax-head diff."""

from __future__ import annotations

from taxrecon.engine.matching import MatchThresholds, _t2_score, load_thresholds, match
from taxrecon.engine.normalise import build_line

VALID = "27AAAPZ1234C1Z2"


def _line(
    side: str,
    lid: str,
    no: str,
    *,
    date: str = "2026-10-05",
    total: int = 118_000,
    taxable: int = 100_000,
    igst: int = 18_000,
    gstin: str = VALID,
    doc_type: str = "invoice",
):
    return build_line(
        side=side,
        line_id=lid,
        gstin=gstin,
        invoice_no=no,
        invoice_date=date,
        taxable_paise=taxable,
        total_paise=total,
        igst_paise=igst,
        doc_type=doc_type,
    )


# --- 45 vs 46-day date window -------------------------------------------------


def test_t2_date_window_is_inclusive_at_45_days() -> None:
    thresholds = load_thresholds()  # date_window_days = 45
    reg = _line("register", "r1", "XZ-901", date="2026-10-05")
    at_45 = _line("gstr2b", "b1", "AB-901", date="2026-11-19")  # exactly 45 days later
    at_46 = _line("gstr2b", "b2", "AB-901", date="2026-11-20")  # 46 days later

    assert _t2_score(reg, at_45, thresholds) is not None
    assert _t2_score(reg, at_46, thresholds) is None


def test_t2_pairs_across_the_45_day_boundary_but_not_beyond() -> None:
    # "XZ-901" and "AB-902" share no invoice-key variants, so only T2 can pair
    # them; lower the score gate so the boundary candidate (date score 0 at
    # 45 days) is still accepted end-to-end.
    thresholds = MatchThresholds(t2_min_score=0.40)
    reg = _line("register", "r1", "XZ-901", date="2026-10-05")

    result = match([reg], [_line("gstr2b", "b1", "AB-902", date="2026-11-19")], thresholds)
    assert result.outcomes["r1"].bucket == "matched"
    assert result.outcomes["r1"].tier == 2

    result = match([reg], [_line("gstr2b", "b2", "AB-902", date="2026-11-20")], thresholds)
    assert result.outcomes["r1"].bucket == "open"
    assert result.outcomes["b2"].bucket == "missing"


# --- ambiguity ----------------------------------------------------------------


def test_one_register_line_claimed_by_two_2b_lines_is_ambiguous() -> None:
    reg = _line("register", "r1", "INV-1")
    result = match([reg], [_line("gstr2b", "b1", "INV-1"), _line("gstr2b", "b2", "INV-1")])
    assert result.outcomes["r1"].bucket == "ambiguous"
    assert result.outcomes["b1"].bucket == "ambiguous"
    assert result.outcomes["b2"].bucket == "ambiguous"


# --- margin rule ---------------------------------------------------------------


def test_t2_margin_rule_rejects_a_pair_without_a_clear_winner() -> None:
    # "INW-124" and "INK-125" both score 0.70 against "INV-123" (whose key is
    # the noise-stripped "123"): two equal T2 candidates never clear the
    # margin (default 0.10), so nothing is auto-accepted.
    thresholds = MatchThresholds(t2_min_score=0.65)
    reg = _line("register", "r1", "INV-123")
    result = match(
        [reg],
        [
            _line("gstr2b", "b1", "INW-124"),
            _line("gstr2b", "b2", "INK-125"),
        ],
        thresholds,
    )
    assert result.outcomes["r1"].bucket == "ambiguous"
    assert result.outcomes["b1"].bucket == "ambiguous"
    assert result.outcomes["b2"].bucket == "ambiguous"


def test_t2_margin_rule_accepts_when_no_rival_exists() -> None:
    # The same fuzzy pair alone is accepted: the margin rule only guards
    # against rivals, it does not forbid fuzzy matches.
    thresholds = MatchThresholds(t2_min_score=0.65)
    reg = _line("register", "r1", "INV-123")
    result = match([reg], [_line("gstr2b", "b1", "INW-124")], thresholds)
    assert result.outcomes["r1"].bucket == "matched"
    assert result.outcomes["r1"].tier == 2
    assert result.outcomes["b1"].counterpart_line_id == "r1"


# --- tax-head split -------------------------------------------------------------


def test_tax_head_split_matches_with_diff() -> None:
    reg = _line("register", "r1", "INV-1", taxable=100_000, igst=18_000, total=118_000)
    # Same total, same GSTIN, same key -> T0, but the tax heads split:
    # 2B reports IGST 180 + CGST 90 + SGST 90 on a lower taxable value.
    two = build_line(
        side="gstr2b",
        line_id="b1",
        gstin=VALID,
        invoice_no="INV-1",
        invoice_date="2026-10-05",
        taxable_paise=90_000,
        total_paise=118_000,
        igst_paise=18_000,
        cgst_paise=9_000,
        sgst_paise=9_000,
    )
    result = match([reg], [two])
    outcome = result.outcomes["r1"]
    assert outcome.bucket == "matched_with_diff"
    assert outcome.counterpart_line_id == "b1"
    assert outcome.tax_diff == {"igst": 0, "cgst": 9_000, "sgst": 9_000, "cess": 0}
    assert result.outcomes["b1"].bucket == "matched_with_diff"
    assert result.summary["matched_with_diff"] == 2


def test_small_tax_head_diff_stays_a_plain_match() -> None:
    reg = _line("register", "r1", "INV-1", taxable=100_000, igst=18_000, total=118_000)
    two = build_line(
        side="gstr2b",
        line_id="b1",
        gstin=VALID,
        invoice_no="INV-1",
        invoice_date="2026-10-05",
        taxable_paise=100_000,
        total_paise=118_000,
        igst_paise=18_000,
        cgst_paise=50,  # 50 paise difference: inside the 100-paise head tolerance
    )
    result = match([reg], [two])
    assert result.outcomes["r1"].bucket == "matched"
    assert result.outcomes["r1"].tax_diff is None
