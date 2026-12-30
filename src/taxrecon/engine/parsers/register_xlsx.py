"""Purchase-register XLSX reader (plan 05 §7.2, P1-04)."""

from __future__ import annotations

import io
from pathlib import Path

from taxrecon.api.errors import IngestError
from taxrecon.engine.parsers.register import (
    MAX_ROWS,
    ParsedFile,
    parse_register_rows,
)


def read_register_xlsx(content: bytes) -> list[list[object]]:
    """Read the first worksheet in read-only mode into raw grid rows."""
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


def parse_register_xlsx(
    content: bytes, filename: str, period: str, max_rows: int = MAX_ROWS
) -> ParsedFile:
    """Parse a purchase-register XLSX into normalised lines + an ingest report."""
    if not content:
        raise IngestError("register file is empty")
    if Path(filename).suffix.lower() != ".xlsx":
        raise IngestError(
            "register must be a .csv or .xlsx file",
            details={"accepted": [".csv", ".xlsx"], "filename": filename},
        )
    return parse_register_rows(
        content,
        filename,
        period,
        fmt="xlsx",
        rows=read_register_xlsx(content),
        max_rows=max_rows,
    )
