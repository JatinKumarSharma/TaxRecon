"""Purchase-register CSV reader (Tally/Zoho/Busy exports, plan 05 §7.2, P1-04)."""

from __future__ import annotations

import csv
import io
from pathlib import Path

from taxrecon.api.errors import IngestError
from taxrecon.engine.parsers.register import (
    MAX_CSV_FIELD,
    MAX_ROWS,
    ParsedFile,
    parse_register_rows,
)


def read_register_csv(content: bytes) -> list[list[object]]:
    """Decode and parse a CSV export into raw grid rows."""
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


def parse_register_csv(
    content: bytes, filename: str, period: str, max_rows: int = MAX_ROWS
) -> ParsedFile:
    """Parse a purchase-register CSV into normalised lines + an ingest report."""
    if not content:
        raise IngestError("register file is empty")
    if Path(filename).suffix.lower() != ".csv":
        raise IngestError(
            "register must be a .csv or .xlsx file",
            details={"accepted": [".csv", ".xlsx"], "filename": filename},
        )
    return parse_register_rows(
        content,
        filename,
        period,
        fmt="csv",
        rows=read_register_csv(content),
        max_rows=max_rows,
    )
