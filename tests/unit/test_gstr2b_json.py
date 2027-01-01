"""GSTR-2B JSON parser tests for P1-03: fixtures, amendments, structure detection."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from taxrecon.api.errors import IngestError
from taxrecon.engine.matching import match
from taxrecon.engine.normalise import build_line
from taxrecon.engine.parsers import parse_gstr2b

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "gstr2b_official_shape.json"

A = "27AAAPZ1234C1Z2"
B = "29AAACR1234F1ZQ"


def _invoice(
    invoice_no: str,
    date: str,
    txval: int,
    tax: int,
    *,
    marker: str = "B2B",
    oinum: str | None = None,
) -> dict[str, object]:
    inv: dict[str, object] = {
        "inum": invoice_no,
        "idt": date,
        "val": txval + tax,
        "inv_typ": marker,
        "itm_det": [{"txval": txval, "iamt": tax, "camt": 0, "samt": 0, "csamt": 0}],
    }
    if oinum is not None:
        inv["oinum"] = oinum
        inv["oidt"] = date
    return inv


def _note(
    note_no: str,
    date: str,
    txval: int,
    tax: int,
    ntty: str,
    *,
    oinum: str | None = None,
) -> dict[str, object]:
    note: dict[str, object] = {
        "nt_num": note_no,
        "nt_dt": date,
        "val": txval + tax,
        "ntty": ntty,
        "itm_det": [{"txval": txval, "iamt": tax, "camt": 0, "samt": 0, "csamt": 0}],
    }
    if oinum is not None:
        note["oinum"] = oinum
        note["oidt"] = date
    return note


def _doc(sections: dict[str, object]) -> bytes:
    return json.dumps({"data": {"docdata": sections}}).encode()


def test_official_shape_fixture_line_counts_match() -> None:
    parsed = parse_gstr2b(FIXTURE.read_bytes(), "gstr2b.json", "2026-10")
    report = parsed.report
    # 3 b2b invoices + 1 b2ba amended invoice + 2 cdnr notes + 2 cdnra amended notes.
    assert report.rows_total == 8
    assert report.rows_accepted == 8
    assert report.rows_rejected == 0
    assert report.errors == []
    assert report.warnings == []
    assert report.kind == "gstr2b"
    assert report.format == "json"

    lines = parsed.lines
    assert len(lines) == 8
    assert all(ln.gstin_valid for ln in lines)
    by_no = {ln.invoice_no: ln for ln in lines}

    # b2b rows are plain invoices with no amendment link.
    assert by_no["INV/0101/26-27"].doc_type == "invoice"
    assert by_no["INV/0101/26-27"].amendment_of is None
    assert by_no["INV/0101/26-27"].taxable_paise == 10_000_000  # two items summed
    assert by_no["INV/0101/26-27"].igst_paise == 1_800_000
    assert by_no["INV-9002"].invoice_date == "2026-10-05"  # dd-mm-yyyy parsed

    # b2ba: amended invoice keeps doc_type "invoice" but links to the original.
    amended = by_no["INV/0102/26-27"]
    assert amended.doc_type == "invoice"
    assert amended.amendment_of == "INV/0101/26-27"
    assert amended.raw["section"] == "b2ba"
    assert amended.raw["oinum"] == "INV/0101/26-27"
    assert amended.raw["oidt"] == "2026-10-05"

    # cdnr: ntty C/D classify credit/debit notes.
    assert by_no["CN/0007/26-27"].doc_type == "credit_note"
    assert by_no["CN/0007/26-27"].amendment_of is None
    assert by_no["DN/0003/26-27"].doc_type == "debit_note"

    # cdnra: amended notes keep their note type and link to the original note.
    assert by_no["CN/0101/26-27"].doc_type == "credit_note"
    assert by_no["CN/0101/26-27"].amendment_of == "CN/0007/26-27"
    assert by_no["CN/0101/26-27"].raw["section"] == "cdnra"
    assert by_no["DN/0101/26-27"].doc_type == "debit_note"
    assert by_no["DN/0101/26-27"].amendment_of == "DN/0003/26-27"

    counts = {dt: 0 for dt in ("invoice", "credit_note", "debit_note", "amendment")}
    for ln in lines:
        counts[ln.doc_type] += 1
    assert counts == {"invoice": 4, "credit_note": 2, "debit_note": 2, "amendment": 0}


def test_amendment_pairs_and_superseded_original_excluded() -> None:
    register_line = build_line(
        side="register",
        line_id="r0001",
        gstin=A,
        invoice_no="INV-1",
        invoice_date="2026-10-05",
        taxable_paise=100_000,
        total_paise=118_000,
        igst_paise=18_000,
    )
    original = build_line(
        side="gstr2b",
        line_id="b0001",
        gstin=A,
        invoice_no="INV-1",
        invoice_date="2026-10-05",
        taxable_paise=100_000,
        total_paise=118_000,
        igst_paise=18_000,
    )
    amended = build_line(
        side="gstr2b",
        line_id="b0002",
        gstin=A,
        invoice_no="INV-1",  # amendments keep the original document number
        invoice_date="2026-10-20",
        taxable_paise=130_000,
        total_paise=153_400,
        igst_paise=23_400,
        amendment_of="INV-1",
    )
    result = match([register_line], [original, amended])
    # The original is superseded by the later amendment; the amended record
    # pairs against the register line on its own number.
    assert "b0001" not in result.outcomes
    assert result.outcomes["b0002"].bucket == "missing"  # amount differs: not a match
    assert result.outcomes["r0001"].bucket == "open"

    # The amended record can carry the match when the amounts happen to align.
    amended.total_paise = 118_000
    amended.taxable_paise = 100_000
    amended.igst_paise = 18_000
    result = match([register_line], [original, amended])
    assert "b0001" not in result.outcomes
    assert result.outcomes["r0001"].bucket == "matched"
    assert result.outcomes["b0002"].bucket == "matched"
    assert result.outcomes["b0002"].counterpart_line_id == "r0001"


def test_earlier_amendment_superseded_by_latest() -> None:
    register_line = build_line(
        side="register",
        line_id="r0001",
        gstin=A,
        invoice_no="INV-1",
        invoice_date="2026-10-05",
        taxable_paise=100_000,
        total_paise=118_000,
        igst_paise=18_000,
    )
    first = build_line(
        side="gstr2b",
        line_id="b0001",
        gstin=A,
        invoice_no="INV-1",
        invoice_date="2026-10-10",
        taxable_paise=100_000,
        total_paise=118_000,
        igst_paise=18_000,
        amendment_of="INV-1",
    )
    latest = build_line(
        side="gstr2b",
        line_id="b0002",
        gstin=A,
        invoice_no="INV-1",
        invoice_date="2026-10-25",
        taxable_paise=100_000,
        total_paise=118_000,
        igst_paise=18_000,
        amendment_of="INV-1",
    )
    result = match([register_line], [first, latest])
    # Only the latest amendment is effective; the earlier one is superseded too.
    assert "b0001" not in result.outcomes
    assert result.outcomes["b0002"].bucket == "matched"
    assert result.outcomes["r0001"].counterpart_line_id == "b0002"


def test_marker_a_with_oinum_becomes_amendment() -> None:
    rows = [_invoice(f"INV-{i}", "2026-10-05", 1000, 180) for i in range(24)]
    rows.append(_invoice("INV-AMD", "2026-10-06", 1000, 180, marker="A", oinum="INV-1"))
    parsed = parse_gstr2b(_doc({"b2b": [{"ctin": A, "inv": rows}]}), "gstr2b.json", "2026-10")
    assert parsed.report.rows_accepted == 25
    amended = [ln for ln in parsed.lines if ln.invoice_no == "INV-AMD"]
    assert len(amended) == 1
    assert amended[0].doc_type == "amendment"
    assert amended[0].amendment_of == "INV-1"


def test_cdnr_note_without_marker_defaults_to_credit_note() -> None:
    note = _note("CN-90", "2026-10-05", 500, 90, ntty="")
    parsed = parse_gstr2b(_doc({"cdnr": [{"ctin": B, "nt": [note]}]}), "gstr2b.json", "2026-10")
    assert parsed.report.rows_accepted == 1
    line = parsed.lines[0]
    assert line.doc_type == "credit_note"
    assert line.amendment_of is None


def test_single_amendment_without_oinum_is_rejected_but_file_kept() -> None:
    rows = [_invoice(f"INV-{i}", "2026-10-05", 1000, 180) for i in range(24)]
    rows.append(_invoice("INV-AMD-BAD", "2026-10-06", 1000, 180, marker="A"))
    parsed = parse_gstr2b(_doc({"b2b": [{"ctin": A, "inv": rows}]}), "gstr2b.json", "2026-10")
    report = parsed.report
    assert report.rows_total == 25
    assert report.rows_accepted == 24
    assert report.rows_rejected == 1
    assert report.errors[0].reason == ("amended row is missing the original invoice number (oinum)")
    assert all(ln.amendment_of is None for ln in parsed.lines)


def test_amended_sections_without_oinum_fail_above_the_five_percent_limit() -> None:
    good = [
        _invoice(f"INV-AMD-{i}", "2026-10-05", 1000, 180, oinum=f"INV-ORIG-{i}") for i in range(10)
    ]
    bad = [
        _invoice("INV-AMD-BAD-1", "2026-10-06", 1000, 180),
        _invoice("INV-AMD-BAD-2", "2026-10-07", 1000, 180),
    ]
    with pytest.raises(IngestError) as exc_info:
        parse_gstr2b(_doc({"b2ba": [{"ctin": A, "inv": good + bad}]}), "gstr2b.json", "2026-10")
    assert "5% limit" in exc_info.value.message
    assert "2 of 12" in exc_info.value.message

    good_b2b = [_invoice(f"INV-{i}", "2026-10-05", 1000, 180) for i in range(24)]
    bad_note = _note("CN-AMD-BAD", "2026-10-06", 1000, 180, ntty="C")  # no oinum
    parsed = parse_gstr2b(
        _doc({"b2b": [{"ctin": A, "inv": good_b2b}], "cdnra": [{"ctin": B, "nt": [bad_note]}]}),
        "gstr2b.json",
        "2026-10",
    )
    assert parsed.report.rows_total == 25
    assert parsed.report.rows_accepted == 24
    assert parsed.report.rows_rejected == 1
    assert "oinum" in parsed.report.errors[0].reason


@pytest.mark.parametrize(
    ("payload", "expected_message"),
    [
        (b'{"data":{"docdata":{}}}', "no b2b or cdnr section"),
        (b'{"data":{}}', "expected data.docdata"),
        (b'{"fp":"x"}', "expected data.docdata"),
        (b"[]", "root must be an object"),
        (b'{"data":{"docdata":{"b2b":{"ctin":"x"}}}}', "section b2b must be a list"),
        (b'{"data":{"docdata":{"b2ba":42}}}', "section b2ba must be a list"),
    ],
)
def test_unknown_structure_fails_the_whole_file(payload: bytes, expected_message: str) -> None:
    with pytest.raises(IngestError) as exc_info:
        parse_gstr2b(payload, "gstr2b.json", "2026-10")
    assert exc_info.value.message.startswith("unsupported GSTR-2B JSON structure")
    assert expected_message in exc_info.value.message
    details = exc_info.value.details
    assert details["report"]["rows_total"] == 0  # type: ignore[index]
    assert details["report"]["rows_accepted"] == 0  # type: ignore[index]


def test_empty_sections_and_wrong_extension_fail() -> None:
    with pytest.raises(IngestError) as exc_info:
        parse_gstr2b(_doc({"b2b": [], "cdnr": []}), "gstr2b.json", "2026-10")
    assert "no invoices" in exc_info.value.message
    good = _doc({"b2b": [{"ctin": A, "inv": [_invoice("INV-1", "2026-10-05", 1000, 180)]}]})
    with pytest.raises(IngestError):
        parse_gstr2b(good, "gstr2b.txt", "2026-10")
