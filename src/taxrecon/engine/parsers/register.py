"""Purchase-register parsing core shared by the CSV and XLSX readers (plan 05 §7.2).

Column aliases come from ``rules/ingest_mappings.yaml`` (Tally/Zoho/Busy plus a
generic union). ``parse_register`` dispatches by file extension to
``register_csv.parse_register_csv`` or ``register_xlsx.parse_register_xlsx``;
both share the header detection, row mapping and validation implemented here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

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
HEADER_WINDOW = 10

MAPPINGS_PATH = Path(__file__).resolve().parents[2] / "rules" / "ingest_mappings.yaml"
SPECIFIC_SOURCES = ("tally", "zoho", "busy")

REQUIRED = ("gstin", "invoice_no", "invoice_date", "taxable_value", "total")

_TRUTHY = {"y", "yes", "true", "1", "rcm", "reverse charge"}


@dataclass
class ParsedFile:
    lines: list[InvoiceLine]
    report: IngestReport


@dataclass(frozen=True)
class RegisterSource:
    """One register source's column aliases (plan 05 §7.2)."""

    name: str
    label: str
    aliases: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class IngestMappings:
    """Loaded ``ingest_mappings.yaml``: per-source aliases plus the merged union."""

    specific_sources: tuple[RegisterSource, ...]
    generic: RegisterSource
    alias_lookup: dict[str, str]
    required: tuple[str, ...]
    expected_columns: tuple[str, ...]

    def detect_source(self, header_row: list[object]) -> RegisterSource:
        """Best-matching specific source for a header row, else ``generic``."""
        headers = {_norm_header(cell) for cell in header_row}
        best: RegisterSource | None = None
        best_score = 0
        for source in self.specific_sources:
            source_aliases = {alias for aliases in source.aliases.values() for alias in aliases}
            score = len(headers & source_aliases)
            if score > best_score:
                best, best_score = source, score
        return self.generic if best is None else best


@lru_cache(maxsize=1)
def load_ingest_mappings() -> IngestMappings:
    """Load ``rules/ingest_mappings.yaml`` (cached; tests reload via cache_clear)."""
    data = yaml.safe_load(MAPPINGS_PATH.read_text(encoding="utf-8")) or {}
    sources: dict[str, RegisterSource] = {}
    for name, spec in (data.get("sources") or {}).items():
        sources[str(name)] = RegisterSource(
            name=str(name),
            label=str((spec or {}).get("label") or name),
            aliases={
                str(field): tuple(aliases)
                for field, aliases in ((spec or {}).get("columns") or {}).items()
            },
        )
    specific = tuple(sources[name] for name in SPECIFIC_SOURCES if name in sources)
    generic = sources.get("generic") or RegisterSource(
        name="generic", label="Generic purchase register", aliases={}
    )
    alias_lookup: dict[str, str] = {}
    for source in (*specific, generic):
        for canonical, aliases in source.aliases.items():
            for alias in aliases:
                alias_lookup.setdefault(alias, canonical)
    return IngestMappings(
        specific_sources=specific,
        generic=generic,
        alias_lookup=alias_lookup,
        required=tuple(data.get("required") or REQUIRED),
        expected_columns=tuple(generic.aliases),
    )


def _norm_header(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _cell_str(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _map_header(row: list[object], alias_lookup: dict[str, str]) -> dict[str, int]:
    mapped: dict[str, int] = {}
    for idx, cell in enumerate(row):
        canonical = alias_lookup.get(_norm_header(cell))
        if canonical and canonical not in mapped:
            mapped[canonical] = idx
    return mapped


def _find_header(
    rows: list[list[object]], mappings: IngestMappings
) -> tuple[int, dict[str, int], str] | None:
    """Return (header row index, canonical->column map, detected source) or None."""
    best: tuple[int, dict[str, int]] | None = None
    for idx, row in enumerate(rows[:HEADER_WINDOW]):
        mapping = _map_header(row, mappings.alias_lookup)
        if all(col in mapping for col in mappings.required):
            return idx, mapping, mappings.detect_source(row).name
        if best is None or len(mapping) > len(best[1]):
            best = (idx, mapping)
    if best and len(best[1]) >= 2 and not all(col in best[1] for col in mappings.required):
        missing = [col for col in mappings.required if col not in best[1]]
        source = mappings.detect_source(rows[best[0]])
        available = [_cell_str(c) for c in rows[best[0]] if _cell_str(c)]
        raise IngestError(
            "register is missing required columns: " + ", ".join(missing),
            details={
                "missing_columns": missing,
                "available_columns": available,
                "expected_columns": list(mappings.expected_columns),
                "source": source.name,
                "source_label": source.label,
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


def parse_register_rows(
    content: bytes,
    filename: str,
    period: str,
    *,
    fmt: str,
    rows: list[list[object]],
    max_rows: int = MAX_ROWS,
) -> ParsedFile:
    """Shared pipeline over raw grid rows: header detection, mapping, validation."""
    mappings = load_ingest_mappings()
    report = IngestReport(
        filename=filename,
        kind="register",
        format=fmt,
        sha256=fingerprint(content),
        size_bytes=len(content),
    )
    header = _find_header(rows, mappings)
    if header is None:
        raise fail_ingest(
            report,
            "could not find a purchase-register header row in the first 10 rows",
            {"expected_columns": list(mappings.expected_columns)},
        )
    header_idx, mapping, _source = header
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
            "item_description": _cell_str(cell("item_description")),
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
    if report.rows_total > max_rows:
        raise fail_ingest(
            report,
            f"register has more than {max_rows:,} rows; split the file by month",
            {"limit": max_rows},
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


def parse_register(
    content: bytes, filename: str, period: str, max_rows: int = MAX_ROWS
) -> ParsedFile:
    """Parse a purchase register CSV/XLSX into normalised lines + an ingest report."""
    if not content:
        raise IngestError("register file is empty")
    ext = Path(filename).suffix.lower()
    if ext == ".csv":
        from taxrecon.engine.parsers.register_csv import parse_register_csv

        return parse_register_csv(content, filename, period, max_rows)
    if ext == ".xlsx":
        from taxrecon.engine.parsers.register_xlsx import parse_register_xlsx

        return parse_register_xlsx(content, filename, period, max_rows)
    raise IngestError(
        "register must be a .csv or .xlsx file",
        details={"accepted": [".csv", ".xlsx"], "filename": filename},
    )
