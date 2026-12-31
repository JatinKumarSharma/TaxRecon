"""Money parsing to integer paise (plan 05 §7.1: never floats)."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_CURRENCY_NOISE_RE = re.compile(r"(?i)(?:rs\.?|inr|rupees?)")
_STRIP_RE = re.compile(r"[₹,\s]")


class MoneyParseError(ValueError):
    pass


def parse_money_paise(raw: int | float | str | Decimal | None) -> int:
    """Parse a rupee amount into integer paise.

    Rejects values with non-zero digits beyond 2 decimals; None counts as 0
    (missing optional field).
    """
    if raw is None:
        return 0
    if isinstance(raw, int):
        return raw * 100
    if isinstance(raw, float):
        raw = Decimal(str(raw))
    if isinstance(raw, Decimal):
        value = raw
    else:
        text = _CURRENCY_NOISE_RE.sub("", str(raw))
        text = _STRIP_RE.sub("", text)
        if not text or text in {"-", "."}:
            return 0
        try:
            value = Decimal(text)
        except InvalidOperation as exc:
            raise MoneyParseError(f"unparseable amount: {raw!r}") from exc
    if value != value.quantize(Decimal("0.01")):
        raise MoneyParseError(f"more than 2 decimal places: {raw!r}")
    return int(value * 100)


def group_indian(rupees: int) -> str:
    """Group an integer rupee count in the Indian system: 1,23,45,678."""
    digits = str(abs(rupees))
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    parts: list[str] = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    parts.insert(0, head)
    return ",".join(parts) + "," + tail


def format_rupees(paise: int, *, signed: bool = False) -> str:
    """Format integer paise as ₹ with Indian grouping: ₹1,23,45,678.90.

    Formatting only happens at the edge (ADR-0009); arithmetic stays in paise.
    """
    rounded = int(paise)
    sign = "-" if rounded < 0 else ("+" if signed and rounded > 0 else "")
    absolute = abs(rounded)
    rupees, fraction = divmod(absolute, 100)
    return f"{sign}₹{group_indian(rupees)}.{fraction:02d}"
