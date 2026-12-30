"""P1-10 carry-forward tests: adjacent-period timing links via T3 (plan 05 §7.4)."""

from __future__ import annotations

from collections.abc import Callable

from taxrecon.engine.carryforward import adjacent_periods, find_carry_hits
from taxrecon.engine.matching import load_thresholds, match
from taxrecon.engine.normalise import InvoiceLine, build_line

VALID = "27AAAPZ1234C1Z2"


def _line(
    side: str,
    lid: str,
    no: str,
    date: str,
    *,
    total: int = 118_000,
    gstin: str = VALID,
    doc_type: str = "invoice",
) -> InvoiceLine:
    return build_line(
        side=side,
        line_id=lid,
        gstin=gstin,
        invoice_no=no,
        invoice_date=date,
        taxable_paise=total,
        total_paise=total,
        igst_paise=18_000,
        doc_type=doc_type,
    )


def _table_lookup(
    table: dict[tuple[str, str], list[InvoiceLine]],
) -> tuple[Callable[[str, str], list[InvoiceLine]], list[tuple[str, str]]]:
    calls: list[tuple[str, str]] = []

    def lookup(side: str, period: str) -> list[InvoiceLine]:
        calls.append((side, period))
        return table.get((side, period), [])

    return lookup, calls


# --- adjacent-period arithmetic -------------------------------------------------


def test_adjacent_periods_are_prior_and_next_month() -> None:
    assert adjacent_periods("2026-10") == ["2026-09", "2026-11"]
    assert adjacent_periods("2026-01") == ["2025-12", "2026-02"]
    assert adjacent_periods("2025-12") == ["2025-11", "2026-01"]


# --- the two-period fixture -----------------------------------------------------


def test_month1_open_line_carry_matches_month2_2b_line() -> None:
    register_m1 = [
        _line("register", "r1", "INV-1", "2026-10-05"),  # matched in month 1
        _line("register", "r2", "INV-9", "2026-10-06"),  # not in month-1 2B
    ]
    gstr2b_m1 = [_line("gstr2b", "b1", "INV-1", "2026-10-07")]
    late_2b = [_line("gstr2b", "b9", "INV-9", "2026-11-02")]
    lookup, calls = _table_lookup({("gstr2b", "2026-11"): late_2b})

    result = match(register_m1, gstr2b_m1, period="2026-10", t3_lookup=lookup)

    outcome = result.outcomes["r2"]
    assert outcome.bucket == "matched"
    assert outcome.tier == 3
    assert outcome.method == "t3_carry_from:2026-11"
    assert outcome.notes == ["carry_from:2026-11"]
    assert outcome.counterpart_line_id == "b9"
    # Month-1 lines behave exactly as before the T3 pass.
    assert result.outcomes["r1"].bucket == "matched"
    assert result.outcomes["b1"].counterpart_line_id == "r1"
    # The lookup is only asked for the adjacent periods, and only for the side
    # that still has unmatched lines (every month-1 2B line found a partner).
    assert sorted(calls) == [("gstr2b", "2026-09"), ("gstr2b", "2026-11")]


def test_month1_missing_2b_line_carry_matches_month2_register_line() -> None:
    register_m1 = [_line("register", "r1", "INV-1", "2026-10-05")]
    # 2B month 1 holds an extra invoice the register recorded only in month 2.
    gstr2b_m1 = [
        _line("gstr2b", "b1", "INV-1", "2026-10-07"),
        _line("gstr2b", "b2", "INV-8", "2026-10-08"),
    ]
    late_register = [_line("register", "r9", "INV-8", "2026-11-03")]
    lookup, _calls = _table_lookup({("register", "2026-11"): late_register})

    result = match(register_m1, gstr2b_m1, period="2026-10", t3_lookup=lookup)

    outcome = result.outcomes["b2"]
    assert outcome.bucket == "matched"
    assert outcome.tier == 3
    assert outcome.method == "t3_carry_from:2026-11"
    assert outcome.counterpart_line_id == "r9"
    assert result.outcomes["b1"].counterpart_line_id == "r1"


# --- limits of the search --------------------------------------------------------


def test_three_month_old_line_is_never_linked() -> None:
    register_m1 = [_line("register", "r1", "INV-9", "2026-10-06")]
    lookup, calls = _table_lookup(
        {("gstr2b", "2026-07"): [_line("gstr2b", "b_old", "INV-9", "2026-07-04")]}
    )

    result = match(register_m1, [], period="2026-10", t3_lookup=lookup)

    assert result.outcomes["r1"].bucket == "open"  # not auto-linked
    # Only the adjacent periods were ever requested.
    assert {period for _side, period in calls} == {"2026-09", "2026-11"}


def test_carry_respects_gstin_and_doc_type() -> None:
    register_m1 = [_line("register", "r1", "INV-9", "2026-10-06")]
    other_gstin = _line("gstr2b", "b1", "INV-9", "2026-11-02", gstin="29AAACR1234F1ZQ")
    credit_note = _line("gstr2b", "b2", "INV-9", "2026-11-02", doc_type="credit_note")
    lookup, _calls = _table_lookup({("gstr2b", "2026-11"): [other_gstin, credit_note]})

    result = match(register_m1, [], period="2026-10", t3_lookup=lookup)
    assert result.outcomes["r1"].bucket == "open"

    same_kind = [_line("gstr2b", "b3", "INV-9", "2026-11-02")]
    lookup2, _c2 = _table_lookup({("gstr2b", "2026-11"): same_kind})
    result = match(register_m1, [], period="2026-10", t3_lookup=lookup2)
    assert result.outcomes["r1"].bucket == "matched"
    assert result.outcomes["r1"].tier == 3


# --- ambiguity inside the carry pass ---------------------------------------------


def test_two_carry_candidates_leave_the_line_ambiguous() -> None:
    register_m1 = [_line("register", "r1", "INV-9", "2026-10-06")]
    rivals = [
        _line("gstr2b", "b1", "INV-9", "2026-11-02"),
        _line("gstr2b", "b2", "INV-9", "2026-11-03"),
    ]
    lookup, _calls = _table_lookup({("gstr2b", "2026-11"): rivals})

    result = match(register_m1, [], period="2026-10", t3_lookup=lookup)
    assert result.outcomes["r1"].bucket == "ambiguous"
    assert result.outcomes["r1"].notes == ["multiple_carry_candidates"]


def test_one_external_line_claimed_by_two_open_lines_is_ambiguous() -> None:
    register_m1 = [
        _line("register", "r1", "INV-9", "2026-10-06"),
        _line("register", "r2", "INV 9", "2026-10-07"),
    ]
    lookup, _calls = _table_lookup(
        {("gstr2b", "2026-11"): [_line("gstr2b", "b1", "INV-9", "2026-11-02")]}
    )

    result = match(register_m1, [], period="2026-10", t3_lookup=lookup)
    assert result.outcomes["r1"].bucket == "ambiguous"
    assert result.outcomes["r2"].bucket == "ambiguous"


def test_find_carry_hits_directly_reports_the_hit() -> None:
    open_lines = [_line("register", "r1", "INV-9", "2026-10-06")]
    lookup, _calls = _table_lookup(
        {("gstr2b", "2026-09"): [_line("gstr2b", "b0", "INV-9", "2026-09-28")]}
    )

    result = find_carry_hits(
        open_lines,
        other_side="gstr2b",
        period="2026-10",
        lookup=lookup,
        thresholds=load_thresholds(),
    )
    assert set(result.hits) == {"r1"}
    hit = result.hits["r1"]
    assert hit.other_line_id == "b0"
    assert hit.period == "2026-09"  # prior month wins when both would match
    assert hit.tier == 1
    assert result.ambiguous == frozenset()
