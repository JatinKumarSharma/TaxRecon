"""Purchase-register CSV/XLSX parser (Tally/Zoho/Busy-style exports, plan 05 §7.2)."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path

from taxrecon.api.errors import IngestError
from taxrecon.engine.money import MoneyParseError, parse_money_paise
from taxrecon.engine.normalise import InvoiceLine, build_line
from taxrecon.engine.parsers.common import (
    IngestReport,
    fail_ingest,
    fingerprint,
    parse_date_value,
    reject_lines,
)

MAX_ROWS = 5_000
MAX_CSV_FIELD = 2_000

# Canonical field -> accepted header aliases (normalised: lower-case alphanumeric only).
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "gstin": (
        "gstin",
        "suppliergstin",
        "partygstin",
        "vendorgstin",
        "gstinuin",
        "gstinofsupplier",
        "suppliergst",
    ),
    "invoice_no": (
        "invoiceno",
        "invoicenumber",
        "invno",
        "billno",
        "billnumber",
        "voucherno",
        "vouchernumber",
        "invoicenum",
        "billnum",
    ),
    "invoice_date": (
        "invoicedate",
        "billdate",
        "voucherdate",
        "invdate",
        "date",
    ),
    "taxable_value": (
        "taxablevalue",
        "taxableamount",
        "taxable",
        "taxableval",
        "assessablevalue",
    ),
    "total": (
        "total",
        "invoicetotal",
        "totalamount",
        "totalvalue",
        "grandtotal",
        "billamount",
        "invoicevalue",
        "totalinvoicevalue",
    ),
    "igst": ("igst", "igstamount", "integratedtax"),
    "cgst": ("cgst", "cgstamount", "centraltax"),
    "sgst": ("sgst", "sgstamount", "statetax", "utgst", "utgstamount"),
    "cess": ("cess", "cessamount"),
    "doc_type": ("doctype", "documenttype", "type", "vouchertype", "invoicetype"),
    "is_rcm": ("rcm", "isrcm", "reversecharge", "reversechargeapplicable"),
    "party_name": (
        "partyname",
        "suppliername",
        "vendorname",
        "party",
        "supplier",
        "name",
    ),
}

REQUIRED = ("gstin", "invoice_no", "invoice_date", "taxable_value", "total")
ALIAS_LOOKUP = {
    alias: canonical for canonical, aliases in COLUMN_ALIASES.items() for alias in aliases
}

_TRUTHY = {"y", "yes", "true", "1", "rcm", "reverse charge"}


@dataclass
class ParsedFile:
    lines: list[InvoiceLine]
    report: IngestReport


def _norm_header(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _cell_str(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _read_csv_rows(content: bytes) -> list[list[object]]:
    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise IngestError("register file could not be decoded as text")
    reader = csv.reader(io.StringIO(text))
    rows: list[list[object]] = []
    for row in reader:
        if len(row) > 60:
            raise IngestError("register file has too many columns")
        rows.append([cell[:MAX_CSV_FIELD] for cell in row])
    return rows


def _read_xlsx_rows(content: bytes) -> list[list[object]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise IngestError("XLSX support is not installed on this server") from exc
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several parser exceptions
        raise IngestError("register XLSX file could not be opened") from exc
    try:
        ws = wb.worksheets[0]
        rows: list[list[object]] = []
        for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if idx > MAX_ROWS + 100:
                raise IngestError(
                    "register file has too many rows",
                    details={"limit": MAX_ROWS},
                )
            rows.append(list(row))
        return rows
    finally:
        wb.close()


def _map_header(row: list[object]) -> dict[str, int]:
    mapped: dict[str, int] = {}
    for idx, cell in enumerate(row):
        canonical = ALIAS_LOOKUP.get(_norm_header(cell))
        if canonical and canonical not in mapped:
            mapped[canonical] = idx
    return mapped


def _find_header(rows: list[list[object]]) -> tuple[int, dict[str, int]] | None:
    best: tuple[int, dict[str, int]] | None = None
    for idx, row in enumerate(rows[:10]):
        mapping = _map_header(row)
        if all(col in mapping for col in REQUIRED):
            return idx, mapping
        if best is None or len(mapping) > len(best[1]):
            best = (idx, mapping)
    if best and len(best[1]) >= 2 and not all(col in best[1] for col in REQUIRED):
        missing = [col for col in REQUIRED if col not in best[1]]
        available = [_cell_str(c) for c in rows[best[0]] if _cell_str(c)]
        raise IngestError(
            "register is missing required columns: " + ", ".join(missing),
            details={
                "missing_columns": missing,
                "available_columns": available,
                "expected_columns": list(COLUMN_ALIASES),
            },
        )
    return None


def _doc_type(raw_type: str, invoice_no: str) -> str:
    t = raw_type.strip().lower()
    if any(token in t for token in ("credit", "cr note", "cn")):
        return "credit_note"
    if any(token in t for token in ("debit", "dr note", "dn")):
        return "debit_note"
    prefix = re.sub(r"[^A-Z]", "", invoice_no.upper())[:3]
    if prefix.startswith(("CN", "CR")):
        return "credit_note"
    if prefix.startswith(("DN", "DR")):
        return "debit_note"
    return "invoice"


def _period_ok(iso_date: str, period: str) -> bool:
    """True when the invoice date is within the declared period ±1 month."""
    try:
        y, m = (int(x) for x in period.split("-"))
        py, pm = (int(x) for x in iso_date[:7].split("-"))
    except ValueError:
        return True
    delta = (py - y) * 12 + (pm - m)
    return -1 <= delta <= 1


def parse_register(content: bytes, filename: str, period: str) -> ParsedFile:
    """Parse a purchase register CSV/XLSX into normalised lines + an ingest report."""
    if not content:
        raise IngestError("register file is empty")
    ext = Path(filename).suffix.lower()
    if ext not in {".csv", ".xlsx"}:
        raise IngestError(
            "register must be a .csv or .xlsx file",
            details={"accepted": [".csv", ".xlsx"], "filename": filename},
        )
    report = IngestReport(
        filename=filename,
        kind="register",
        format=ext.lstrip("."),
        sha256=fingerprint(content),
        size_bytes=len(content),
    )
    rows = _read_xlsx_rows(content) if ext == ".xlsx" else _read_csv_rows(content)
    header = _find_header(rows)
    if header is None:
        raise fail_ingest(
            report,
            "could not find a purchase-register header row in the first 10 rows",
            {"expected_columns": list(COLUMN_ALIASES)},
        )
    header_idx, mapping = header
    lines: list[InvoiceLine] = []
    data_index = 0

    for excel_row, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        if not any(_cell_str(c) for c in row):
            continue

        def cell(col: str, _row: list[object] = row) -> object:
            idx = mapping.get(col)
            if idx is None or idx >= len(_row):
                return ""
            return _row[idx]

        invoice_no = _cell_str(cell("invoice_no"))
        gstin = _cell_str(cell("gstin")).upper()
        row_text = " ".join(_cell_str(c) for c in row).lower()
        first_cells = " ".join(_cell_str(c) for c in row[:2]).lower()
        if not invoice_no:
            # Summary/total lines are skipped by rule; a blank data row is an error.
            if any(k in first_cells for k in ("total", "grand total", "sub total", "subtotal")):
                continue
            if any(k in row_text for k in ("total", "grand total", "subtotal")):
                continue
            report.rows_total += 1
            report.rows_rejected += 1
            report.add_error(excel_row, "invoice_no", "invoice number is blank")
            report.rejected_rows.append({"row": excel_row, "reasons": ["invoice_no: blank"]})
            continue
        if any(k in first_cells for k in ("grand total", "sub total", "subtotal")) or (
            invoice_no.lower() in {"total", "grand total", "subtotal", "sub total"}
        ):
            continue

        report.rows_total += 1
        data_index += 1
        errors_before = len(report.errors)
        row_errors: list[str] = []

        if not gstin:
            report.add_error(excel_row, "gstin", "supplier GSTIN is blank")
            row_errors.append("gstin: blank")
        invoice_date = parse_date_value(cell("invoice_date"))
        if invoice_date is None:
            report.add_error(
                excel_row,
                "invoice_date",
                "unrecognised date (use YYYY-MM-DD or DD-MM-YYYY)",
                _cell_str(cell("invoice_date")),
            )
            row_errors.append("invoice_date: unrecognised")
        amounts: dict[str, int] = {}
        for col in ("taxable_value", "total", "igst", "cgst", "sgst", "cess"):
            try:
                amounts[col] = parse_money_paise(cell(col))  # type: ignore[arg-type]
            except MoneyParseError:
                report.add_error(
                    excel_row, col, "invalid amount (max 2 decimals)", _cell_str(cell(col))
                )
                row_errors.append(f"{col}: invalid amount")
                amounts[col] = 0
        if not row_errors:
            expected_total = (
                amounts["taxable_value"]
                + amounts["igst"]
                + amounts["cgst"]
                + amounts["sgst"]
                + amounts["cess"]
            )
            if abs(amounts["total"] - expected_total) > 100:
                diff = (amounts["total"] - expected_total) / 100
                report.add_error(
                    excel_row,
                    "total",
                    f"total does not equal taxable + IGST + CGST + SGST + cess "
                    f"(difference ₹{diff:,.2f}; tolerance ₹1.00)",
                    _cell_str(cell("total")),
                )
                row_errors.append("total: does not reconcile with tax heads")

        if row_errors or len(report.errors) > errors_before:
            report.rows_rejected += 1
            report.rejected_rows.append({"row": excel_row, "reasons": row_errors})
            continue

        assert invoice_date is not None
        is_rcm = _cell_str(cell("is_rcm")).lower() in _TRUTHY
        raw_type = _cell_str(cell("doc_type"))
        raw = {
            "source_row": excel_row,
            "gstin": gstin,
            "party_name": _cell_str(cell("party_name")),
            "invoice_no": invoice_no,
            "invoice_date": _cell_str(cell("invoice_date")),
            "invoice_date_iso": invoice_date,
            "taxable_value": _cell_str(cell("taxable_value")),
            "igst": _cell_str(cell("igst")),
            "cgst": _cell_str(cell("cgst")),
            "sgst": _cell_str(cell("sgst")),
            "cess": _cell_str(cell("cess")),
            "total": _cell_str(cell("total")),
            "doc_type": raw_type,
            "rcm": _cell_str(cell("is_rcm")),
        }
        line = build_line(
            side="register",
            line_id=f"r{data_index:04d}",
            gstin=gstin,
            invoice_no=invoice_no,
            invoice_date=invoice_date,
            taxable_paise=amounts["taxable_value"],
            total_paise=amounts["total"],
            igst_paise=amounts["igst"],
            cgst_paise=amounts["cgst"],
            sgst_paise=amounts["sgst"],
            cess_paise=amounts["cess"],
            doc_type=_doc_type(raw_type, invoice_no),
            is_rcm=is_rcm,
            source_row=excel_row,
            party_name=str(raw["party_name"]),
            raw=raw,
        )
        if not line.gstin_valid:
            report.add_warning(
                excel_row,
                "gstin",
                "GSTIN failed format/state/check-digit validation; row kept and flagged",
                gstin,
            )
        if not _period_ok(invoice_date, period):
            report.add_warning(
                excel_row,
                "invoice_date",
                f"invoice date {invoice_date} is outside declared period {period} ±1 month",
                invoice_date,
            )
        lines.append(line)
        report.rows_accepted += 1

    if report.rows_total == 0:
        raise fail_ingest(report, "register contains no data rows")
    if report.rows_total > MAX_ROWS:
        raise fail_ingest(
            report,
            f"register has more than {MAX_ROWS:,} rows; split the file by month",
            {"limit": MAX_ROWS},
        )
    if report.rows_rejected > 0 and report.rows_rejected / report.rows_total > 0.05:
        raise fail_ingest(
            report,
            f"{report.rows_rejected} of {report.rows_total} register rows failed validation "
            "(more than the 5% limit); fix the listed rows and retry",
            {"rejected_rows": reject_lines(report, max_rows=25)},
        )
    if not lines:
        raise fail_ingest(report, "register has no valid data rows")
    return ParsedFile(lines=lines, report=report)
