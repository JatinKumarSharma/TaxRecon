"""Invoice-line normalisation: keys, variants, doc types, duplicates (plan 05 §7.3)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from taxrecon.engine.gstin import pan as gstin_pan
from taxrecon.engine.gstin import state_code
from taxrecon.engine.money import parse_money_paise

ALPHA_RUN_RE = re.compile(r"[A-Z]+")
DIGIT_RUN_RE = re.compile(r"[0-9]+")

NOISE_TOKENS: frozenset[str] = frozenset({"INVOICE", "INV", "TAX", "BILL"})

DOC_TYPES = ("invoice", "credit_note", "debit_note")


@dataclass
class InvoiceLine:
    side: str  # "register" | "gstr2b"
    line_id: str
    gstin: str
    invoice_no: str
    invoice_date: str  # ISO date
    taxable_paise: int
    total_paise: int
    igst_paise: int = 0
    cgst_paise: int = 0
    sgst_paise: int = 0
    cess_paise: int = 0
    doc_type: str = "invoice"  # invoice | credit_note | debit_note
    is_rcm: bool = False
    amendment_of: str | None = None  # original invoice no for amendments
    invoice_no_norm: str = ""
    invoice_key: str = ""
    invoice_key_variants: list[str] = field(default_factory=list)
    gstin_valid: bool = True
    pan: str | None = None
    state: str | None = None
    is_duplicate: bool = False
    period: str = ""


def normalise_invoice_no(raw: str) -> str:
    """NFKC -> upper -> collapse whitespace -> strip chars outside [A-Z0-9]."""
    text = unicodedata.normalize("NFKC", raw).upper()
    text = " ".join(text.split())
    return "".join(ch for ch in text if ch.isalnum() and ch.isascii())


def _segments(key: str) -> list[str]:
    return re.findall(r"[A-Z]+|[0-9]+", key)


def _is_fy_pair(a: str, b: str) -> bool:
    return len(a) == 2 and len(b) == 2 and b.isdigit() and a.isdigit() and int(b) == int(a) + 1


def _strip_trailing_fy(segs: list[str]) -> list[str]:
    """Strip a trailing FY-style segment: 4+ digits forming YY+YY, or a trailing
    pair of 2-digit segments where the second is first+1 (e.g. 26 / 27)."""
    if len(segs) >= 2 and segs[-1].isdigit() and segs[-2].isdigit():
        two = segs[-2][-2:] + segs[-1][-2:] if len(segs[-1]) == 2 else None
        if two and _is_fy_pair(two[:2], two[2:]):
            return segs[:-2]
    if len(segs) >= 1 and segs[-1].isdigit() and len(segs[-1]) >= 4:
        tail = segs[-1][-4:]
        if _is_fy_pair(tail[:2], tail[2:]):
            return segs[:-1]
    return segs


def invoice_key_from_norm(norm: str, noise: frozenset[str] = NOISE_TOKENS) -> str:
    segs = _segments(norm)
    meaningful = [s for s in segs if s not in noise] or segs
    stripped = _strip_trailing_fy(meaningful)
    if not stripped:  # everything was FY/noise: keep the normalised number
        stripped = [norm] if norm else ["-"]
    out = []
    for seg in stripped:
        if seg.isdigit():
            seg = seg.lstrip("0") or "0"
        out.append(seg)
    return "-".join(out) if out else norm


def key_variants(key: str) -> list[str]:
    """Ordered variants per plan 05 §7.1; variant 1 (full key) is used by T0 too."""
    segs = _segments(key)
    without_leading_alpha = list(segs)
    while without_leading_alpha and without_leading_alpha[0].isalpha():
        without_leading_alpha = without_leading_alpha[1:]
    without_trailing_alpha = list(segs)
    while without_trailing_alpha and without_trailing_alpha[-1].isalpha() and len(without_trailing_alpha) > 1:
        without_trailing_alpha = without_trailing_alpha[:-1]
    both = without_leading_alpha
    while both and both[-1].isalpha() and len(both) > 1:
        both = both[:-1]
    variants = [
        key,
        "-".join(without_leading_alpha) or key,
        "-".join(without_trailing_alpha) or key,
        "-".join(both) or key,
    ]
    seen: set[str] = set()
    return [v for v in variants if not (v in seen or seen.add(v))]


def period_of(iso_date: str) -> str:
    return iso_date[:7]


def parse_date(iso_date: str) -> date:
    return date.fromisoformat(iso_date)


def mark_duplicates(lines: list[InvoiceLine]) -> None:
    """Flag all-but-first of (same side, gstin, key, total within Rs 1)."""
    seen: dict[tuple[str, str, str, int], int] = {}
    for line in lines:
        if not line.invoice_key:
            continue
        total_bucket = line.total_paise // 100
        k = (line.side, line.gstin, line.invoice_key, total_bucket)
        if k in seen:
            line.is_duplicate = True
        else:
            seen[k] = 1


def build_line(**kwargs: object) -> InvoiceLine:
    """Normalise a parsed row into an InvoiceLine (validation keeps rows, flags them)."""
    line = InvoiceLine(**kwargs)  # type: ignore[arg-type]
    line.invoice_no_norm = normalise_invoice_no(line.invoice_no)
    line.invoice_key = invoice_key_from_norm(line.invoice_no_norm)
    line.invoice_key_variants = key_variants(line.invoice_key)
    g = line.gstin.upper()
    line.gstin_valid = len(g) == 15 and state_code(g) is not None
    line.pan = gstin_pan(g)
    line.state = state_code(g)
    line.period = period_of(line.invoice_date)
    return line
