"""Register CSV/XLSX source fixtures, ingest mappings and templates (plan 05 P1-04)."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taxrecon.api.errors import IngestError
from taxrecon.engine.parsers import (
    parse_gstr2b,
    parse_register,
    parse_register_csv,
    parse_register_xlsx,
)
from taxrecon.engine.parsers.register import load_ingest_mappings
from taxrecon.main import create_app

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"

# fixture filename -> (detected source, first invoice date)
SOURCES = {
    "tally": ("register_tally.csv", "tally", "2026-10-05"),
    "zoho": ("register_zoho.csv", "zoho", "2026-10-02"),
    "busy": ("register_busy.csv", "busy", "2026-10-03"),
}


@pytest.mark.parametrize("source", sorted(SOURCES))
def test_source_fixture_parses_to_expected_rows(source: str) -> None:
    fixture, _detected, first_date = SOURCES[source]
    parsed = parse_register((FIXTURES / fixture).read_bytes(), fixture, "2026-10")
    report = parsed.report
    # 8 data rows; the trailing grand-total/summary row is skipped by rule.
    assert report.rows_total == 8
    assert report.rows_accepted == 8
    assert report.rows_rejected == 0
    assert report.errors == []
    assert report.warnings == []
    assert report.format == "csv"
    assert [ln.line_id for ln in parsed.lines] == [f"r{i:04d}" for i in range(1, 9)]
    assert all(ln.gstin_valid for ln in parsed.lines)
    doc_types = [ln.doc_type for ln in parsed.lines]
    assert doc_types.count("credit_note") == 1
    assert doc_types.count("debit_note") == 1
    assert sum(1 for ln in parsed.lines if ln.is_rcm) == 1
    assert parsed.lines[0].invoice_date == first_date
    assert parsed.lines[0].party_name == "Northstar Fabrics"


def test_source_detection_scores_specific_sources() -> None:
    mappings = load_ingest_mappings()
    assert mappings.detect_source(["Voucher No", "Voucher Date", "Integrated Tax"]).name == "tally"
    assert (
        mappings.detect_source(["Invoice Number", "Vendor GSTIN", "Reverse Charge Applicable"]).name
        == "zoho"
    )
    assert mappings.detect_source(["Bill No", "Bill Date", "Ledger Name", "IGST Amount"]).name == (
        "busy"
    )
    assert mappings.detect_source(["Column A", "Column B"]).name == "generic"


def test_missing_required_column_is_named_with_source() -> None:
    fixture = FIXTURES / "register_tally.csv"
    lines = fixture.read_text(encoding="utf-8").splitlines()
    header = lines[0].split(",")
    dropped = header.index("Bill Amount")
    trimmed = [
        ",".join(cell for i, cell in enumerate(line.split(",")) if i != dropped) for line in lines
    ]
    content = ("\n".join(trimmed) + "\n").encode()

    with pytest.raises(IngestError) as exc_info:
        parse_register(content, "register.csv", "2026-10")
    message = exc_info.value.message
    details = exc_info.value.details
    assert "missing required columns" in message
    assert "total" in message
    assert details["missing_columns"] == ["total"]  # type: ignore[index]
    assert details["source"] == "tally"  # type: ignore[index]
    assert details["source_label"] == "Tally Prime / Tally ERP 9"  # type: ignore[index]
    assert "Voucher No" in details["available_columns"]  # type: ignore[operator]
    assert "total" in details["expected_columns"]  # type: ignore[operator]


def test_bad_rows_over_five_percent_fail_with_line_numbers() -> None:
    header = (
        "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,Doc Type,Is RCM\n"
    )
    good = "27AAAPZ1234C1Z2,INV-{i},2026-10-05,1000.00,180.00,0.00,0.00,0.00,1180.00,Invoice,No\n"
    bad = (
        "27AAAPZ1234C1Z2,INV-BAD-{i},not-a-date,1000.00,180.00,0.00,0.00,0.00,1180.00,Invoice,No\n"
    )
    rows = [good.format(i=i) for i in range(1, 22)]
    rows[4] = bad.format(i=5)  # data row 5 -> sheet line 6
    rows[11] = bad.format(i=12)  # data row 12 -> sheet line 13
    content = (header + "".join(rows)).encode()

    with pytest.raises(IngestError) as exc_info:
        parse_register(content, "register.csv", "2026-10")
    assert "2 of 21" in exc_info.value.message
    assert "5% limit" in exc_info.value.message
    rejected_rows = exc_info.value.details["rejected_rows"]  # type: ignore[index]
    assert [entry["row"] for entry in rejected_rows] == [6, 13]
    assert all("invoice_date" in reason for entry in rejected_rows for reason in entry["reasons"])


def test_register_csv_and_xlsx_entry_points() -> None:
    content = (FIXTURES / "register_tally.csv").read_bytes()
    parsed = parse_register_csv(content, "register.csv", "2026-10")
    assert parsed.report.format == "csv"
    assert parsed.report.rows_accepted == 8

    openpyxl = pytest.importorskip("openpyxl")
    rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    xlsx = parse_register_xlsx(buf.getvalue(), "register.xlsx", "2026-10")
    assert xlsx.report.format == "xlsx"
    # The summary row is skipped by rule before it ever counts as a data row.
    assert xlsx.report.rows_total == 8
    assert xlsx.report.rows_accepted == 8
    assert [ln.invoice_no for ln in xlsx.lines] == [f"TL-100{i}" for i in range(1, 9)]


def test_template_endpoints_serve_parseable_samples() -> None:
    with TestClient(create_app()) as client:
        reg = client.get("/api/v1/snapshots/template/register")
        assert reg.status_code == 200
        assert reg.headers["content-type"].startswith("text/csv")
        assert "attachment" in reg.headers["content-disposition"]
        assert "register-template.csv" in reg.headers["content-disposition"]
        parsed = parse_register(reg.content, "register-template.csv", "2026-10")
        assert parsed.report.rows_accepted == 3
        assert parsed.report.errors == []
        doc_types = [ln.doc_type for ln in parsed.lines]
        assert doc_types.count("credit_note") == 1

        two_b = client.get("/api/v1/snapshots/template/gstr2b")
        assert two_b.status_code == 200
        assert two_b.headers["content-type"].startswith("application/json")
        assert "gstr2b-template.json" in two_b.headers["content-disposition"]
        parsed_2b = parse_gstr2b(two_b.content, "gstr2b-template.json", "2026-10")
        assert parsed_2b.report.rows_accepted == 1
        assert parsed_2b.report.errors == []

        unknown = client.get("/api/v1/snapshots/template/ims")
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "not_found"
