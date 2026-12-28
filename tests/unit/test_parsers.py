"""Parser tests: CSV/XLSX purchase registers and GSTR-2B JSON."""

from __future__ import annotations

import io

import pytest

from taxrecon.api.errors import IngestError
from taxrecon.demo.service import demo_gstr2b_bytes, demo_register_bytes
from taxrecon.engine.parsers import parse_gstr2b, parse_register

G1 = "27AAAPZ1234C1ZV"
HEADER = (
    "GSTIN,Supplier Name,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,"
    "Doc Type,Is RCM\n"
)


def test_demo_register_parses_cleanly() -> None:
    parsed = parse_register(demo_register_bytes(), "register.csv", "2026-10")
    report = parsed.report
    assert report.rows_total == 15
    assert report.rows_accepted == 15
    assert report.rows_rejected == 0
    assert report.errors == []
    assert report.warnings == []
    assert report.format == "csv"
    assert len(report.sha256) == 64
    assert [ln.doc_type for ln in parsed.lines].count("credit_note") == 1
    assert [ln.doc_type for ln in parsed.lines].count("debit_note") == 1
    assert sum(1 for ln in parsed.lines if ln.is_rcm) == 1
    assert all(ln.gstin_valid for ln in parsed.lines)
    assert parsed.lines[0].party_name == "Bharat Weaves Pvt Ltd"
    assert parsed.lines[0].raw["invoice_no"] == "INV/0101/26-27"


def test_demo_gstr2b_parses_cleanly() -> None:
    parsed = parse_gstr2b(demo_gstr2b_bytes(), "gstr2b.json", "2026-10")
    report = parsed.report
    assert report.rows_total == 13
    assert report.rows_accepted == 13
    assert report.rows_rejected == 0
    assert report.warnings == []
    assert report.kind == "gstr2b"
    doc_types = [ln.doc_type for ln in parsed.lines]
    assert doc_types.count("credit_note") == 1
    assert doc_types.count("debit_note") == 1
    assert all(ln.gstin_valid for ln in parsed.lines)


def test_register_accepts_common_aliases_and_blank_lines() -> None:
    content = (
        "Supplier GSTIN,Bill No,Bill Date,Taxable Amount,CGST Amount,SGST Amount,Total,"
        "Voucher Type\n"
        f"{G1},INV-1,05/10/2026,1000,90,90,1180,Invoice\n"
        ",,,,,,,\n"
    ).encode()
    parsed = parse_register(content, "tally.csv", "2026-10")
    assert parsed.report.rows_accepted == 1
    line = parsed.lines[0]
    assert line.invoice_no == "INV-1"
    assert line.invoice_date == "2026-10-05"
    assert line.taxable_paise == 100000
    assert line.cgst_paise == 9000
    assert line.total_paise == 118000


def test_register_reports_row_error_within_five_percent_limit() -> None:
    valid = "".join(
        f"{G1},A,INV-{i},2026-10-05,1000,180,0,0,0,1180,Invoice,No\n" for i in range(20)
    )
    bad = f"{G1},A,INV-BAD,2026-10-05,1000,180,0,0,0,1300,Invoice,No\n"
    parsed = parse_register((HEADER + valid + bad).encode(), "register.csv", "2026-10")
    assert parsed.report.rows_total == 21
    assert parsed.report.rows_accepted == 20
    assert parsed.report.rows_rejected == 1
    assert any("does not equal" in err.reason for err in parsed.report.errors)


def test_register_more_than_five_percent_rejected_raises() -> None:
    bad_rows = "".join(
        f"{G1},A,INV-{i},not-a-date,1000,180,0,0,0,1180,Invoice,No\n" for i in range(2)
    )
    content = (HEADER + bad_rows).encode()
    with pytest.raises(IngestError) as exc_info:
        parse_register(content, "register.csv", "2026-10")
    assert "failed validation" in exc_info.value.message
    details = exc_info.value.details
    assert details["report"]["rows_rejected"] == 2  # type: ignore[index]


def test_register_missing_required_columns_raises() -> None:
    content = b"GSTIN,Invoice No,Invoice Date\n" + f"{G1},INV-1,2026-10-05\n".encode()
    with pytest.raises(IngestError) as exc_info:
        parse_register(content, "register.csv", "2026-10")
    assert "missing required columns" in exc_info.value.message
    assert "taxable_value" in exc_info.value.details["missing_columns"]  # type: ignore[operator]


def test_register_wrong_extension_and_empty_file() -> None:
    with pytest.raises(IngestError):
        parse_register(b"x", "register.xls", "2026-10")
    with pytest.raises(IngestError):
        parse_register(b"", "register.csv", "2026-10")


def test_register_xlsx_parses() -> None:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(
        [
            "GSTIN",
            "Invoice No",
            "Invoice Date",
            "Taxable Value",
            "IGST",
            "Total",
        ]
    )
    ws.append([G1, "INV-X", "2026-10-05", 1000, 180, 1180])
    buf = io.BytesIO()
    wb.save(buf)
    parsed = parse_register(buf.getvalue(), "register.xlsx", "2026-10")
    assert parsed.report.format == "xlsx"
    assert parsed.report.rows_accepted == 1
    assert parsed.lines[0].total_paise == 118000


def test_gstr2b_accepts_official_shape_and_rejects_bad_json() -> None:
    good = (
        '{"data":{"docdata":{"b2b":[{"ctin":"' + G1 + '","inv":[{'
        '"inum":"INV-1","idt":"2026-10-05","val":1180,"txval":1000,'
        '"itm_det":[{"txval":1000,"iamt":180,"camt":0,"samt":0,"csamt":0}]}]}]}}}'
    ).encode()
    parsed = parse_gstr2b(good, "gstr2b.json", "2026-10")
    assert parsed.report.rows_accepted == 1
    assert parsed.lines[0].total_paise == 118000
    assert parsed.lines[0].igst_paise == 18000

    with pytest.raises(IngestError) as exc_info:
        parse_gstr2b(b"{not json", "gstr2b.json", "2026-10")
    assert "not valid JSON" in exc_info.value.message
    assert exc_info.value.details["report"]["rows_total"] == 0  # type: ignore[index]


def test_gstr2b_unsupported_structure_raises() -> None:
    with pytest.raises(IngestError) as exc_info:
        parse_gstr2b(b'{"data":{"docdata":{}}}', "gstr2b.json", "2026-10")
    assert "b2b or cdnr" in exc_info.value.message
    with pytest.raises(IngestError) as exc_info:
        parse_gstr2b(b'{"data":{}}', "gstr2b.json", "2026-10")
    assert "expected data.docdata" in exc_info.value.message
