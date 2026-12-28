"""Shared parser helpers: dates, fingerprints, ingest reports, errors."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from taxrecon.api.errors import IngestError

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d-%b-%y",
    "%d %b %y",
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass
class IngestIssue:
    row: int
    column: str
    reason: str
    value: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"row": self.row, "column": self.column, "reason": self.reason}
        if self.value:
            out["value"] = self.value
        return out


@dataclass
class IngestReport:
    filename: str
    kind: str
    format: str
    sha256: str
    size_bytes: int
    rows_total: int = 0
    rows_accepted: int = 0
    rows_rejected: int = 0
    errors: list[IngestIssue] = field(default_factory=list)
    warnings: list[IngestIssue] = field(default_factory=list)
    rejected_rows: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "kind": self.kind,
            "format": self.format,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "rows_total": self.rows_total,
            "rows_accepted": self.rows_accepted,
            "rows_rejected": self.rows_rejected,
            "errors": [e.to_dict() for e in self.errors[:40]],
            "errors_truncated": len(self.errors) > 40,
            "warnings": [w.to_dict() for w in self.warnings[:20]],
            "warnings_truncated": len(self.warnings) > 20,
        }

    def add_error(self, row: int, column: str, reason: str, value: str = "") -> None:
        self.errors.append(IngestIssue(row=row, column=column, reason=reason, value=value))

    def add_warning(self, row: int, column: str, reason: str, value: str = "") -> None:
        self.warnings.append(IngestIssue(row=row, column=column, reason=reason, value=value))


def parse_date_value(raw: object) -> str | None:
    """Parse common Indian/ISO/Excel date values into an ISO date string."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        # Excel serial date (days since 1899-12-30); reject implausible numbers.
        if 20_000 <= float(raw) <= 80_000:
            return (date(1899, 12, 30) + timedelta(days=int(raw))).isoformat()
        return None
    text = str(raw).strip()
    if not text:
        return None
    if _ISO_DATE_RE.match(text):
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    # ISO datetime string: keep the date part.
    if "T" in text:
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            return None
    return None


def fingerprint(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def reject_lines(report: IngestReport, max_rows: int = 10) -> list[dict[str, Any]]:
    """Group rejected rows for the API response (first few rows with their reasons)."""
    grouped: dict[int, list[str]] = {}
    for err in report.errors:
        grouped.setdefault(err.row, []).append(f"{err.column}: {err.reason}")
    return [
        {"row": row, "reasons": reasons[:4]} for row, reasons in sorted(grouped.items())[:max_rows]
    ]


def fail_ingest(
    report: IngestReport, message: str, extra: dict[str, Any] | None = None
) -> IngestError:
    details: dict[str, Any] = {"report": report.to_dict(), "rejected_rows": reject_lines(report)}
    if extra:
        details.update(extra)
    return IngestError(message, details=details)
