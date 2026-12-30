"""Official-shape GSTR-2B JSON parser (plan 05 §7.2, P1-03).

Sections under ``data.docdata``:

- ``b2b[]``   supplier invoices (``ctin``, ``inv[]`` with ``inum``, ``idt``,
  ``val``, ``txval``, ``itm_det[]``/``items[]`` tax heads ``iamt``/``camt``/
  ``samt``/``csamt``, ``inv_typ``)
- ``b2ba[]``  amended supplier invoices: each ``inv`` also carries ``oinum`` /
  ``oidt``, the original document being amended
- ``cdnr[]``  credit/debit notes (``nt[]`` with ``nt_num``, ``nt_dt``, ``ntty``
  ``C``/``D``)
- ``cdnra[]`` amended credit/debit notes: each ``nt`` also carries ``oinum``

Classification (plan 05 §7.3): note/invoice type markers ``C``/``D``/``A`` map
to ``credit_note``/``debit_note``/``amendment``; rows without a marker use the
section default (invoices vs credit notes). Amended rows (``b2ba``/``cdnra`` or
marker ``A``) carry ``amendment_of`` = the original document number ``oinum``;
an amended row without ``oinum`` is rejected with a named reason. The parser
detects the structure marker and an unknown structure fails the whole upload
with "unsupported GSTR-2B JSON structure" — never a partial file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from taxrecon.api.errors import IngestError
from taxrecon.engine.money import MoneyParseError, parse_money_paise
from taxrecon.engine.normalise import InvoiceLine, build_line
from taxrecon.engine.parsers.common import (
    IngestReport,
    fail_ingest,
    fingerprint,
    parse_date_value,
)
from taxrecon.engine.parsers.register import ParsedFile

MAX_ROWS = 5_000

SECTION_DEFAULT_DOC_TYPE = {
    "b2b": "invoice",
    "b2ba": "invoice",
    "cdnr": "credit_note",
    "cdnra": "credit_note",
}
AMENDED_SECTIONS = frozenset({"b2ba", "cdnra"})
STRUCTURE_PREFIX = "unsupported GSTR-2B JSON structure"
EXPECTED_PATH = "data.docdata.b2b[]/b2ba[]/cdnr[]/cdnra[]"


def _rupees(paise: int) -> str:
    return f"{paise / 100:.2f}"


def _as_paise(value: object) -> int:
    """Parse a JSON amount into absolute paise (notes are stored as positive amounts)."""
    paise = parse_money_paise(value)  # type: ignore[arg-type]
    return abs(paise)


def _item_totals(items: list[dict[str, Any]]) -> tuple[int, int, int, int, int]:
    taxable = igst = cgst = sgst = cess = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        taxable += _as_paise(item.get("txval"))
        igst += _as_paise(item.get("iamt"))
        cgst += _as_paise(item.get("camt"))
        sgst += _as_paise(item.get("samt"))
        cess += _as_paise(item.get("csamt"))
    return taxable, igst, cgst, sgst, cess


def _marker(inv: dict[str, Any]) -> str:
    return str(inv.get("ntty") or inv.get("inv_typ") or "").strip().upper()


def _doc_type_for(section: str, marker: str) -> str:
    if marker == "C":
        return "credit_note"
    if marker == "D":
        return "debit_note"
    if marker == "A":
        return "amendment"
    return SECTION_DEFAULT_DOC_TYPE[section]


def _extract_rows(
    data: dict[str, Any],
) -> list[tuple[str, int, str, dict[str, Any]]]:
    """Return (section, row index, gstin, raw invoice/note dict) per document row."""
    docdata = data.get("docdata")
    if not isinstance(docdata, dict):
        raise IngestError(
            f"{STRUCTURE_PREFIX}: expected data.docdata",
            details={"expected_path": EXPECTED_PATH},
        )
    sections = {
        name: docdata.get(name)
        for name in ("b2b", "b2ba", "cdnr", "cdnra")
        if docdata.get(name) is not None
    }
    if not sections:
        raise IngestError(
            f"{STRUCTURE_PREFIX}: no b2b or cdnr section",
            details={"expected_path": EXPECTED_PATH},
        )
    rows: list[tuple[str, int, str, dict[str, Any]]] = []
    for section, block_list in sections.items():
        if not isinstance(block_list, list):
            raise IngestError(
                f"{STRUCTURE_PREFIX}: section {section} must be a list",
                details={"expected_path": EXPECTED_PATH, "section": section},
            )
        for block in block_list:
            if not isinstance(block, dict):
                continue
            gstin = str(block.get("ctin") or "").strip().upper()
            # b2b/b2ba carry invoices under inv[]; cdnr/cdnra carry notes under nt[]
            # (some portal exports use inv[] for notes too).
            entries = block.get("nt") if section.startswith("cdn") else None
            if entries is None and isinstance(block.get("inv"), list):
                entries = block.get("inv")
            for entry in entries or []:
                if isinstance(entry, dict):
                    rows.append((section, len(rows), gstin, entry))
    return rows


def _parse_row(
    section: str, gstin: str, inv: dict[str, Any], row_no: int
) -> tuple[dict[str, Any] | None, str | None]:
    invoice_no = str(inv.get("inum") or inv.get("nt_num") or inv.get("invoice_no") or "").strip()
    if not invoice_no:
        return None, "invoice number is blank"
    raw_date = inv.get("idt") if inv.get("idt") is not None else inv.get("nt_dt")
    invoice_date = parse_date_value(raw_date)
    if invoice_date is None:
        return None, f"unrecognised invoice date: {raw_date!r}"
    items = inv.get("itm_det")
    if items is None:
        items = inv.get("items")
    if not isinstance(items, list):
        items = []
    item_taxable, igst, cgst, sgst, cess = _item_totals(items)
    try:
        inv_taxable = _as_paise(inv.get("txval")) if inv.get("txval") is not None else item_taxable
        if item_taxable and not inv.get("txval"):
            inv_taxable = item_taxable
        total = (
            _as_paise(inv.get("val"))
            if inv.get("val") is not None
            else inv_taxable + igst + cgst + sgst + cess
        )
    except MoneyParseError as exc:
        return None, str(exc)
    if inv_taxable == 0 and item_taxable:
        inv_taxable = item_taxable

    marker = _marker(inv)
    doc_type = _doc_type_for(section, marker)
    amendment_of = None
    oinum = str(inv.get("oinum") or "").strip()
    if section in AMENDED_SECTIONS or marker == "A":
        # Amended rows must name the original document (plan 05 §7.3).
        if not oinum:
            return None, "amended row is missing the original invoice number (oinum)"
        amendment_of = oinum

    # A length check: if tax heads reconcile to a total differing from val by > ₹1, report it.
    # In real 2B JSON, val may include cess/other heads not present in every schema version;
    # flag as a warning rather than silently altering the declared val.
    warning: str | None = None
    computed_total = inv_taxable + igst + cgst + sgst + cess
    if (igst or cgst or sgst or cess) and abs(total - computed_total) > 100:
        warning = (
            f"2B total ₹{total / 100:,.2f} differs from item sum "
            f"₹{computed_total / 100:,.2f} by more than ₹1"
        )
    raw: dict[str, Any] = {
        "row": row_no,
        "section": section,
        "gstin": gstin,
        "invoice_no": invoice_no,
        "invoice_date": str(raw_date or ""),
        "invoice_date_iso": invoice_date,
        "taxable_value": _rupees(inv_taxable),
        "igst": _rupees(igst),
        "cgst": _rupees(cgst),
        "sgst": _rupees(sgst),
        "cess": _rupees(cess),
        "total": _rupees(total),
        "doc_type": marker,
        "inv_typ": str(inv.get("inv_typ") or ""),
    }
    if amendment_of is not None:
        raw["oinum"] = oinum
        raw["oidt"] = str(inv.get("oidt") or "")
    parsed = {
        "invoice_no": invoice_no,
        "invoice_date": invoice_date,
        "taxable_paise": inv_taxable,
        "igst_paise": igst,
        "cgst_paise": cgst,
        "sgst_paise": sgst,
        "cess_paise": cess,
        "total_paise": total,
        "doc_type": doc_type,
        "amendment_of": amendment_of,
        "raw": raw,
        "warning": warning,
    }
    return parsed, None


def parse_gstr2b(
    content: bytes, filename: str, period: str, max_rows: int = MAX_ROWS
) -> ParsedFile:
    """Parse a GSTR-2B JSON export into normalised lines + an ingest report."""
    if not content:
        raise IngestError("GSTR-2B file is empty")
    ext = Path(filename).suffix.lower()
    if ext not in {".json"}:
        raise IngestError(
            "GSTR-2B upload must be a .json file",
            details={"accepted": [".json"], "filename": filename},
        )
    report = IngestReport(
        filename=filename,
        kind="gstr2b",
        format="json",
        sha256=fingerprint(content),
        size_bytes=len(content),
    )
    try:
        doc = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise fail_ingest(report, f"GSTR-2B file is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise fail_ingest(report, f"{STRUCTURE_PREFIX}: root must be an object")
    data = doc.get("data")
    if not isinstance(data, dict):
        raise fail_ingest(
            report,
            f"{STRUCTURE_PREFIX}: expected data.docdata",
            {"expected_path": EXPECTED_PATH},
        )
    try:
        rows = _extract_rows(data)
    except IngestError as exc:
        raise fail_ingest(report, exc.message, exc.details) from exc
    if not rows:
        raise fail_ingest(report, "GSTR-2B file contains no invoices in b2b or cdnr")
    if len(rows) > max_rows:
        raise fail_ingest(
            report,
            f"GSTR-2B file has more than {max_rows:,} invoices; split the file by month",
            {"limit": max_rows},
        )

    lines: list[InvoiceLine] = []
    for _section, _idx, gstin, inv in rows:
        row_no = len(lines) + 1
        report.rows_total += 1
        if not gstin:
            report.rows_rejected += 1
            report.add_error(row_no, "ctin", "supplier GSTIN (ctin) is blank")
            continue
        try:
            parsed, err = _parse_row(_section, gstin, inv, row_no)
        except MoneyParseError as exc:
            parsed, err = None, str(exc)
        if err or parsed is None:
            report.rows_rejected += 1
            report.add_error(row_no, "invoice", err or "could not parse invoice")
            continue
        if parsed["warning"]:
            report.add_warning(row_no, "total", str(parsed["warning"]))
        line = build_line(
            side="gstr2b",
            line_id=f"b{len(lines) + 1:04d}",
            gstin=gstin,
            invoice_no=parsed["invoice_no"],
            invoice_date=parsed["invoice_date"],
            taxable_paise=parsed["taxable_paise"],
            total_paise=parsed["total_paise"],
            igst_paise=parsed["igst_paise"],
            cgst_paise=parsed["cgst_paise"],
            sgst_paise=parsed["sgst_paise"],
            cess_paise=parsed["cess_paise"],
            doc_type=parsed["doc_type"],
            amendment_of=parsed["amendment_of"],
            source_row=row_no,
            raw=parsed["raw"],
        )
        if not line.gstin_valid:
            report.add_warning(
                row_no,
                "ctin",
                "GSTIN failed format/state/check-digit validation; row kept and flagged",
                gstin,
            )
        try:
            y, m = (int(x) for x in period.split("-"))
            py, pm = (int(x) for x in parsed["invoice_date"][:7].split("-"))
            if not (-1 <= (py - y) * 12 + (pm - m) <= 1):
                report.add_warning(
                    row_no,
                    "invoice_date",
                    f"invoice date {parsed['invoice_date']} is outside declared period "
                    f"{period} ±1 month",
                    str(parsed["invoice_date"]),
                )
        except ValueError:
            pass
        lines.append(line)
        report.rows_accepted += 1

    if not lines:
        raise fail_ingest(report, "GSTR-2B file has no valid invoices")
    if report.rows_rejected / report.rows_total > 0.05:
        raise fail_ingest(
            report,
            f"{report.rows_rejected} of {report.rows_total} GSTR-2B rows failed validation "
            "(more than the 5% limit)",
        )
    return ParsedFile(lines=lines, report=report)
