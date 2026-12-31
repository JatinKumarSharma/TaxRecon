"""Report/export renderer tests (plan 05 §7.6, P1-08): format and golden shapes."""

from __future__ import annotations

import csv
import io

from openpyxl import load_workbook

from taxrecon.engine.money import format_rupees, group_indian
from taxrecon.engine.report import (
    BUCKETS_COLUMNS,
    EXCEPTIONS_COLUMNS,
    ExportContext,
    ExportLine,
    buckets_row,
    exceptions_row,
    render_buckets_csv,
    render_buckets_xlsx,
    render_exceptions_csv,
    render_exceptions_xlsx,
)

VALID = "27AAAPZ1234C1Z2"


def _line(
    lid: str,
    side: str,
    no: str,
    bucket: str,
    *,
    tier: str = "T0",
    score: float | None = 100.0,
    party: str = "Northstar Fabrics",
    taxable: int = 100_000,
    igst: int = 18_000,
    total: int = 118_000,
    is_rcm: bool = False,
    is_duplicate: bool = False,
    counterpart_id: str | None = None,
    tax_diff: dict[str, int] | None = None,
    notes: tuple[str, ...] = (),
    method: str = "t0_exact",
) -> ExportLine:
    return ExportLine(
        line_id=lid,
        side=side,
        gstin=VALID,
        party_name=party,
        invoice_no=no,
        invoice_date="2026-10-05",
        taxable_paise=taxable,
        igst_paise=igst,
        cgst_paise=0,
        sgst_paise=0,
        cess_paise=0,
        total_paise=total,
        doc_type="invoice",
        is_rcm=is_rcm,
        is_duplicate=is_duplicate,
        bucket=bucket,
        tier=tier,
        score=score,
        counterpart_id=counterpart_id,
        method=method,
        notes=notes,
        tax_diff=tax_diff,
    )


def _context() -> ExportContext:
    return ExportContext(
        period="2026-10",
        engine_version="0.2.0",
        rules_version="abc123def456",
        summary={
            "bucket_counts": {"matched": 2, "open": 1},
            "tier_counts": {"T0": 2},
            "lines": {"register": 3, "gstr2b": 3},
        },
    )


def _sample_rows() -> list[ExportLine]:
    return [
        _line("b1", "gstr2b", "INV-1", "matched", counterpart_id="r1"),
        _line("r1", "register", "INV-1", "matched", counterpart_id="b1"),
        _line("b2", "gstr2b", "INV-2", "matched_with_diff", tier="T0", tax_diff={"igst": -1200}),
        _line("r2", "register", "INV-2", "matched_with_diff", tier="T0", tax_diff={"igst": 1200}),
        _line("r3", "register", "INV-3", "open", tier="", score=None, method="no_counterpart"),
        _line("b9", "gstr2b", "INV-9", "missing", tier="", score=None, method="no_register_line"),
        _line(
            "r4",
            "register",
            "INV-4",
            "rcm",
            tier="",
            score=None,
            method="rcm_excluded",
            is_rcm=True,
        ),
        _line(
            "r5",
            "register",
            "INV-3",
            "open",
            tier="",
            score=None,
            method="no_counterpart",
            is_duplicate=True,
        ),
    ]


# --- ₹ formatting ---------------------------------------------------------------


def test_group_indian_places_pairs_after_the_last_three() -> None:
    assert group_indian(0) == "0"
    assert group_indian(999) == "999"
    assert group_indian(1_000) == "1,000"
    assert group_indian(10_000) == "10,000"
    assert group_indian(123_456) == "1,23,456"
    assert group_indian(12_345_678) == "1,23,45,678"
    assert group_indian(123_456_789) == "12,34,56,789"


def test_format_rupees_covers_edges() -> None:
    assert format_rupees(0) == "₹0.00"
    assert format_rupees(99) == "₹0.99"
    assert format_rupees(100) == "₹1.00"
    assert format_rupees(118_000) == "₹1,180.00"
    assert format_rupees(123_456_789_00) == "₹12,34,56,789.00"
    assert format_rupees(-118_000) == "-₹1,180.00"
    assert format_rupees(50) == "₹0.50"
    assert format_rupees(118_000, signed=True) == "+₹1,180.00"
    assert format_rupees(-118_000, signed=True) == "-₹1,180.00"
    assert format_rupees(0, signed=True) == "₹0.00"


def test_bucket_and_exceptions_rows_match_their_column_contracts() -> None:
    rows = _sample_rows()
    for line in rows:
        assert len(buckets_row(line)) == len(BUCKETS_COLUMNS)
        if line.bucket in ("open", "missing", "ambiguous", "matched_with_diff"):
            assert len(exceptions_row(line, "2026-10")) == len(EXCEPTIONS_COLUMNS)


# --- buckets export --------------------------------------------------------------


def test_buckets_csv_is_flat_with_bucket_column() -> None:
    content = render_buckets_csv(_sample_rows())
    text = content.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    assert rows[0] == BUCKETS_COLUMNS
    assert len(rows) == 1 + len(_sample_rows())
    by_invoice: dict[str, list[list[str]]] = {}
    for row in rows[1:]:
        by_invoice.setdefault(row[3], []).append(row)
    # ₹ formatting flows through to the cell values.
    assert by_invoice["INV-1"][0][5] == "₹1,000.00"
    assert by_invoice["INV-1"][0][10] == "₹1,180.00"
    # The RCM line is present with its bucket and method.
    rcm_row = by_invoice["INV-4"][0]
    assert rcm_row[14] == "rcm"
    assert rcm_row[18] == "rcm_excluded"
    assert rcm_row[12] == "Yes"


def test_buckets_xlsx_sheet_names_and_headers() -> None:
    content = render_buckets_xlsx(_sample_rows(), _context())
    wb = load_workbook(io.BytesIO(content))
    assert wb.sheetnames == [
        "Summary",
        "Matched",
        "Matched with diff",
        "Open",
        "Missing",
        "Ambiguous",
        "RCM",
        "Duplicates",
    ]
    matched = wb["Matched"]
    header = [cell.value for cell in matched[1]]
    assert header == BUCKETS_COLUMNS
    matched_rows = list(matched.iter_rows(min_row=2, values_only=True))
    assert len(matched_rows) == 2
    assert matched_rows[0][5] == "₹1,000.00"

    summary = wb["Summary"]
    values = [tuple(cell.value for cell in row) for row in summary.iter_rows()]
    assert ("Period", "2026-10") in values
    assert any(str(row[0]).startswith("Bucket: matched") for row in values)

    duplicates = wb["Duplicates"]
    dup_rows = list(duplicates.iter_rows(min_row=2, values_only=True))
    assert len(dup_rows) == 1
    assert dup_rows[0][3] == "INV-3"  # the flagged duplicate line
    assert dup_rows[0][13] == "Yes"

    rcm_sheet = wb["RCM"]
    rcm_rows = list(rcm_sheet.iter_rows(min_row=2, values_only=True))
    assert len(rcm_rows) == 1
    assert rcm_rows[0][14] == "rcm"


# --- exceptions export --------------------------------------------------------------


def test_exceptions_csv_keeps_only_review_buckets() -> None:
    rows = _sample_rows()
    content = render_exceptions_csv(rows, "2026-10")
    reader = csv.reader(io.StringIO(content.decode("utf-8-sig")))
    rows_out = list(reader)
    assert rows_out[0] == EXCEPTIONS_COLUMNS
    body = rows_out[1:]
    # open (2 duplicate rows) + missing (1) + matched_with_diff (register side, 1) = 4 rows.
    assert len(body) == 4
    assert {row[2] for row in body} == {"open", "missing", "matched_with_diff"}
    open_row = next(row for row in body if row[2] == "open")
    assert "hold the ITC claim" in open_row[9]
    assert open_row[10].startswith("Register line INV-")
    diff_row = next(row for row in body if row[2] == "matched_with_diff")
    assert "tax-head" in diff_row[9].lower()
    assert "igst" in diff_row[10]


def test_exceptions_xlsx_single_sheet() -> None:
    content = render_exceptions_xlsx(_sample_rows(), _context())
    wb = load_workbook(io.BytesIO(content))
    assert wb.sheetnames == ["Exceptions"]
    sheet = wb["Exceptions"]
    assert [cell.value for cell in sheet[1]] == EXCEPTIONS_COLUMNS
