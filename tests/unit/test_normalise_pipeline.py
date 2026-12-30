"""P1-05 normalisation/validation pipeline tests (plan 05 §7.3 done-when list).

Covers: bad GSTIN check digit flagged not dropped; CN/DN pairing; RCM excluded
from matching; duplicate flags with the inclusive ₹1 tolerance; and the ₹1
total-reconciliation tolerance (100 paise passes, 101 fails).
"""

from __future__ import annotations

import pytest

from taxrecon.api.errors import IngestError
from taxrecon.engine import matching
from taxrecon.engine.gstin import check_digit
from taxrecon.engine.normalise import build_line, mark_duplicates
from taxrecon.engine.parsers import parse_gstr2b, parse_register

VALID = "27AAAPZ1234C1Z2"
OTHER_VALID = "29AAACR1234F1ZQ"
BAD_CHECK = VALID[:14] + ("A" if check_digit(VALID[:14]) != "A" else "B")

REGISTER_HEADER = (
    "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,Doc Type,Is RCM\n"
)


def _register_row(
    invoice_no: str,
    *,
    gstin: str = VALID,
    total: str = "1180.00",
    rcm: str = "No",
    doc_type: str = "Invoice",
) -> str:
    return (
        f"{gstin},{invoice_no},2026-10-05,1000.00,180.00,0.00,0.00,0.00,{total},{doc_type},{rcm}\n"
    )


def _parse_register(rows: list[str]):
    return parse_register((REGISTER_HEADER + "".join(rows)).encode(), "register.csv", "2026-10")


def _line(side: str, lid: str, no: str, total: int, gstin: str = VALID, doc_type: str = "invoice"):
    return build_line(
        side=side,
        line_id=lid,
        gstin=gstin,
        invoice_no=no,
        invoice_date="2026-10-05",
        taxable_paise=total,
        total_paise=total,
        doc_type=doc_type,
    )


# --- bad check digit flagged, not dropped ------------------------------------


def test_register_row_with_bad_check_digit_is_kept_and_flagged() -> None:
    parsed = _parse_register([_register_row("INV-1", gstin=BAD_CHECK)])
    report = parsed.report
    assert report.rows_total == 1
    assert report.rows_accepted == 1
    assert report.rows_rejected == 0
    assert report.errors == []
    assert [(w.row, w.column) for w in report.warnings] == [(2, "gstin")]
    assert "check-digit" in report.warnings[0].reason

    line = parsed.lines[0]
    assert line.gstin_valid is False
    # PAN and state are still derived from the raw GSTIN for evidence.
    assert line.pan == "AAAPZ1234C"
    assert line.state == "27"
    # The line still participates in matching on its merits.
    result = matching.match([line], [_line("gstr2b", "b1", "INV-1", 118000, gstin=VALID)])
    assert result.outcomes[line.line_id].bucket == "open"  # GSTINs differ -> no T0/T1


def test_gstr2b_row_with_bad_check_digit_is_kept_and_flagged() -> None:
    doc = (
        '{"data":{"docdata":{"b2b":[{"ctin":"' + BAD_CHECK + '","inv":[{'
        '"inum":"INV-1","idt":"2026-10-05","val":1180,"txval":1000,'
        '"itm_det":[{"txval":1000,"iamt":180,"camt":0,"samt":0,"csamt":0}]}]}]}}}'
    ).encode()
    parsed = parse_gstr2b(doc, "gstr2b.json", "2026-10")
    assert parsed.report.rows_accepted == 1
    assert parsed.report.rows_rejected == 0
    assert [(w.row, w.column) for w in parsed.report.warnings] == [(1, "ctin")]
    assert parsed.lines[0].gstin_valid is False


# --- CN / DN pairing ---------------------------------------------------------


def test_credit_note_pairs_with_credit_note() -> None:
    reg = _line("register", "r1", "CN-1", 59000, doc_type="credit_note")
    two = _line("gstr2b", "b1", "CN-1", 59000, doc_type="credit_note")
    result = matching.match([reg], [two])
    assert result.outcomes["r1"].bucket == "matched"
    assert result.outcomes["r1"].tier == 0
    assert result.outcomes["b1"].counterpart_line_id == "r1"


def test_debit_note_pairs_with_debit_note() -> None:
    reg = _line("register", "r1", "DN-1", 11800, doc_type="debit_note")
    two = _line("gstr2b", "b1", "DN-1", 11800, doc_type="debit_note")
    result = matching.match([reg], [two])
    assert result.outcomes["r1"].bucket == "matched"
    assert result.outcomes["b1"].counterpart_line_id == "r1"


def test_credit_note_never_pairs_with_debit_note_or_invoice() -> None:
    reg_cn = _line("register", "r1", "N-1", 59000, doc_type="credit_note")
    two_dn = _line("gstr2b", "b1", "N-1", 59000, doc_type="debit_note")
    result = matching.match([reg_cn], [two_dn])
    assert result.outcomes["r1"].bucket == "open"
    assert result.outcomes["b1"].bucket == "missing"

    two_inv = _line("gstr2b", "b2", "N-1", 59000, doc_type="invoice")
    result = matching.match([reg_cn], [two_inv])
    assert result.outcomes["r1"].bucket == "open"
    assert result.outcomes["b2"].bucket == "missing"


# --- RCM excluded from matching ---------------------------------------------


def test_rcm_register_row_is_flagged_and_excluded_from_matching() -> None:
    parsed = _parse_register(
        [
            _register_row("INV-RCM", rcm="Yes"),
            _register_row("INV-NORMAL"),
        ]
    )
    assert [ln.is_rcm for ln in parsed.lines] == [True, False]

    two_b = parse_gstr2b(
        (
            '{"data":{"docdata":{"b2b":[{"ctin":"' + VALID + '","inv":[{'
            '"inum":"INV-NORMAL","idt":"2026-10-05","val":1180,"txval":1000,'
            '"itm_det":[{"txval":1000,"iamt":180,"camt":0,"samt":0,"csamt":0}]}]}]}}}'
        ).encode(),
        "gstr2b.json",
        "2026-10",
    )
    result = matching.match(parsed.lines, two_b.lines)
    buckets = {lid: out.bucket for lid, out in result.outcomes.items()}
    # The RCM line keeps its own bucket even though an identical 2B line exists.
    assert buckets["r0001"] == "rcm"
    assert buckets["r0002"] == "matched"
    assert buckets["b0001"] == "matched"


# --- duplicate flags ---------------------------------------------------------


def test_duplicate_flags_use_the_inclusive_one_rupee_tolerance() -> None:
    lines = [
        _line("register", "a1", "INV-1", 100_000),  # first occurrence: never flagged
        _line("register", "a2", "inv 1", 100_050),  # +50 paise -> duplicate
        _line("register", "a3", "INV-1", 100_100),  # exactly +Rs 1 -> duplicate
        _line("register", "a4", "INV-1", 100_201),  # +101 paise from a3 -> not a duplicate
    ]
    mark_duplicates(lines)
    assert [ln.is_duplicate for ln in lines] == [False, True, True, False]


def test_duplicate_flags_never_cross_gstin_side_or_key() -> None:
    lines = [
        _line("register", "a1", "INV-1", 100_000, gstin=VALID),
        _line("register", "a2", "INV-1", 100_000, gstin=OTHER_VALID),
        _line("gstr2b", "b1", "INV-1", 100_000, gstin=VALID),
        _line("register", "a3", "INV-2", 100_000, gstin=VALID),
    ]
    mark_duplicates(lines)
    assert not any(ln.is_duplicate for ln in lines)


def test_duplicate_rows_stay_in_the_file_as_evidence() -> None:
    parsed = _parse_register(
        [
            _register_row("INV-1"),
            _register_row("INV-1", total="1180.50"),
        ]
    )
    assert parsed.report.rows_accepted == 2
    assert parsed.report.rows_rejected == 0
    mark_duplicates(parsed.lines)
    assert [ln.is_duplicate for ln in parsed.lines] == [False, True]


# --- ₹1 total-reconciliation tolerance ---------------------------------------


def test_total_reconciliation_passes_at_100_paise_and_fails_at_101() -> None:
    # Declared total off by exactly Rs 1.00 (100 paise) is inside the tolerance.
    parsed = _parse_register([_register_row("INV-OK", total="1181.00")])
    assert parsed.report.rows_accepted == 1
    assert parsed.report.rows_rejected == 0
    assert parsed.report.errors == []
    assert parsed.lines[0].total_paise == 118_100

    # Off by Rs 1.01 (101 paise) the row is rejected with a named reason.
    rows = [_register_row(f"INV-{i}") for i in range(24)]
    rows.append(_register_row("INV-BAD", total="1181.01"))
    parsed = _parse_register(rows)
    assert parsed.report.rows_total == 25
    assert parsed.report.rows_rejected == 1
    error = parsed.report.errors[0]
    assert error.column == "total"
    assert "does not equal" in error.reason

    # A file whose bad rows exceed the 5% limit fails entirely.
    with pytest.raises(IngestError, match="5% limit") as exc_info:
        _parse_register([_register_row("INV-BAD", total="1181.01")])
    assert exc_info.value.details["report"]["rows_rejected"] == 1  # type: ignore[index]
