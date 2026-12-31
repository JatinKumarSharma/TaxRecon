"""Run report and exports (plan 05 §7.6, P1-08).

Pure rendering: record dataclass in, bytes out. No database access — the run
service builds the records from ``invoice_lines``/``matches`` and calls these
renderers. Money is formatted at the edge only (ADR-0009): ₹ with Indian
grouping, e.g. ₹1,23,45,678.90.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from taxrecon.engine.money import format_rupees

BUCKETS_COLUMNS = [
    "Side",
    "GSTIN",
    "Supplier Name",
    "Invoice No",
    "Invoice Date",
    "Taxable Value (₹)",
    "IGST (₹)",
    "CGST (₹)",
    "SGST (₹)",
    "Cess (₹)",
    "Total (₹)",
    "Doc Type",
    "RCM",
    "Duplicate",
    "Bucket",
    "Tier",
    "Score",
    "Counterpart Line Id",
    "Method",
    "Notes",
    "Tax Diff (₹)",
    "Line Id",
]

EXCEPTIONS_COLUMNS = [
    "Period",
    "Side",
    "Bucket",
    "GSTIN",
    "Supplier Name",
    "Invoice No",
    "Invoice Date",
    "Taxable Value (₹)",
    "Total (₹)",
    "Recommended Action",
    "Evidence Summary",
]

BUCKET_SHEETS = [
    ("matched", "Matched"),
    ("matched_with_diff", "Matched with diff"),
    ("open", "Open"),
    ("missing", "Missing"),
    ("ambiguous", "Ambiguous"),
    ("rcm", "RCM"),
]

REVIEW_BUCKETS = ("open", "missing", "ambiguous", "matched_with_diff")

# Deterministic, bucket-derived actions for v1 (P4 adds labels, confidence and
# deadlines; nothing here is a model call).
RECOMMENDED_ACTION = {
    "open": "Not in GSTR-2B yet: hold the ITC claim and chase the supplier to file",
    "missing": "In GSTR-2B but not your books: book the purchase and claim if invoice held",
    "ambiguous": "Manual review: multiple plausible candidates, do not auto-claim",
    "matched_with_diff": "Review the tax-head split with the supplier before claiming",
}


@dataclass(frozen=True)
class ExportLine:
    """One flat row for exports; sibling of the DB rows, not a schema."""

    line_id: str
    side: str
    gstin: str
    party_name: str
    invoice_no: str
    invoice_date: str
    taxable_paise: int
    igst_paise: int
    cgst_paise: int
    sgst_paise: int
    cess_paise: int
    total_paise: int
    doc_type: str
    is_rcm: bool
    is_duplicate: bool
    bucket: str
    tier: str
    score: float | None
    counterpart_id: str | None
    method: str
    notes: tuple[str, ...] = field(default_factory=tuple)
    tax_diff: dict[str, int] | None = None

    def tax_diff_text(self) -> str:
        deltas = self.tax_diff or {}
        parts = [f"{head} {format_rupees(delta, signed=True)}" for head, delta in deltas.items()]
        return ", ".join(parts)


@dataclass(frozen=True)
class ExportContext:
    """Run metadata needed for the Summary sheet / filename."""

    period: str
    engine_version: str
    rules_version: str
    summary: dict[str, Any]


def _bucket_sort_key(row: ExportLine) -> tuple[str, str, str]:
    return (row.side, row.invoice_no, row.line_id)


def buckets_row(row: ExportLine) -> list[str]:
    """Flat row matching BUCKETS_COLUMNS (money already ₹-formatted)."""
    return [
        row.side,
        row.gstin,
        row.party_name,
        row.invoice_no,
        row.invoice_date,
        format_rupees(row.taxable_paise),
        format_rupees(row.igst_paise),
        format_rupees(row.cgst_paise),
        format_rupees(row.sgst_paise),
        format_rupees(row.cess_paise),
        format_rupees(row.total_paise),
        row.doc_type,
        "Yes" if row.is_rcm else "No",
        "Yes" if row.is_duplicate else "No",
        row.bucket,
        row.tier,
        f"{row.score:g}" if row.score is not None else "",
        row.counterpart_id or "",
        row.method,
        "; ".join(row.notes),
        row.tax_diff_text(),
        row.line_id,
    ]


def exceptions_row(row: ExportLine, period: str) -> list[str]:
    evidence = _evidence_summary(row, period)
    return [
        period,
        row.side,
        row.bucket,
        row.gstin,
        row.party_name,
        row.invoice_no,
        row.invoice_date,
        format_rupees(row.taxable_paise),
        format_rupees(row.total_paise),
        RECOMMENDED_ACTION[row.bucket],
        evidence,
    ]


def _evidence_summary(row: ExportLine, period: str) -> str:
    amount = format_rupees(row.total_paise)
    if row.bucket == "open":
        return (
            f"Register line {row.invoice_no} dated {row.invoice_date} for {amount} "
            f"has no GSTR-2B counterpart in {period}"
        )
    if row.bucket == "missing":
        return (
            f"GSTR-2B line {row.invoice_no} dated {row.invoice_date} for {amount} "
            f"has no purchase-register counterpart in {period}"
        )
    if row.bucket == "ambiguous":
        return (
            f"Multiple plausible counterparts for {row.invoice_no} dated "
            f"{row.invoice_date} for {amount} in {period}"
        )
    deltas = row.tax_diff_text()
    return (
        f"Invoice {row.invoice_no} matched with tax-head differences "
        f"({deltas or 'heads differ'}) in {period}"
    )


def review_lines(rows: list[ExportLine]) -> list[ExportLine]:
    """Reviewable lines, one row per exception unit.

    A matched_with_diff pair is one exception and is shown from the register
    side; open/missing/ambiguous lines are shown once each.
    """
    return [
        row
        for row in rows
        if row.bucket in REVIEW_BUCKETS
        and not (row.bucket == "matched_with_diff" and row.side == "gstr2b")
    ]


def duplicate_rows(rows: list[ExportLine]) -> list[ExportLine]:
    return [row for row in rows if row.is_duplicate]


def _csv_bytes(columns: list[str], rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def render_buckets_csv(rows: list[ExportLine]) -> bytes:
    ordered = sorted(rows, key=_bucket_sort_key)
    return _csv_bytes(BUCKETS_COLUMNS, [buckets_row(row) for row in ordered])


def render_exceptions_csv(rows: list[ExportLine], period: str) -> bytes:
    ordered = sorted(review_lines(rows), key=_bucket_sort_key)
    return _csv_bytes(EXCEPTIONS_COLUMNS, [exceptions_row(row, period) for row in ordered])


def _style_header(sheet: Any, columns: list[str]) -> None:
    sheet.append(columns)
    header_fill = PatternFill("solid", fgColor="1F2A37")
    header_font = Font(color="FFFFFF", bold=True)
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    widths = [max(12, min(44, len(str(value)) + 2)) for value in columns]
    for idx, width in enumerate(widths, start=1):
        sheet.column_dimensions[sheet.cell(row=1, column=idx).column_letter].width = width


def _write_table(sheet: Any, columns: list[str], rows: list[list[str]]) -> None:
    _style_header(sheet, columns)
    for row in rows:
        sheet.append(row)


def _summary_sheet(context: ExportContext, rows: list[ExportLine]) -> list[list[str]]:
    counts = context.summary.get("bucket_counts", {})
    tier_counts = context.summary.get("tier_counts", {})
    lines = context.summary.get("lines", {})
    out: list[list[str]] = [
        ["Field", "Value"],
        ["Period", context.period],
        ["Engine version", context.engine_version],
        ["Rules version", context.rules_version],
        ["Register lines", str(lines.get("register", 0))],
        ["GSTR-2B lines", str(lines.get("gstr2b", 0))],
    ]
    for bucket in ("matched", "matched_with_diff", "open", "missing", "ambiguous", "rcm"):
        bucket_rows = [row for row in rows if row.bucket == bucket]
        taxable = sum(row.taxable_paise for row in bucket_rows)
        total = sum(row.total_paise for row in bucket_rows)
        count = counts.get(bucket, 0)
        out.append(
            [
                f"Bucket: {bucket}",
                f"lines {count} | taxable {format_rupees(taxable)} | total {format_rupees(total)}",
            ]
        )
    for tier, count in sorted(tier_counts.items()):
        out.append([f"Tier: {tier}", str(count)])
    return out


def render_buckets_xlsx(rows: list[ExportLine], context: ExportContext) -> bytes:
    wb = Workbook()
    summary = wb.active
    assert summary is not None
    summary.title = "Summary"
    _style_header(summary, ["Field", "Value"])
    for row in _summary_sheet(context, rows)[1:]:
        summary.append(row)

    for bucket, sheet_name in BUCKET_SHEETS:
        sheet = wb.create_sheet(sheet_name)
        assert sheet is not None
        bucket_rows = [row for row in rows if row.bucket == bucket]
        _write_table(
            sheet,
            BUCKETS_COLUMNS,
            [buckets_row(row) for row in sorted(bucket_rows, key=_bucket_sort_key)],
        )

    duplicates = wb.create_sheet("Duplicates")
    assert duplicates is not None
    _write_table(
        duplicates,
        BUCKETS_COLUMNS,
        [buckets_row(row) for row in sorted(duplicate_rows(rows), key=_bucket_sort_key)],
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def render_exceptions_xlsx(rows: list[ExportLine], context: ExportContext) -> bytes:
    wb = Workbook()
    sheet = wb.active
    assert sheet is not None
    sheet.title = "Exceptions"
    ordered = sorted(review_lines(rows), key=_bucket_sort_key)
    _write_table(
        sheet,
        EXCEPTIONS_COLUMNS,
        [exceptions_row(row, context.period) for row in ordered],
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
