"""Shared HTTP helpers for the OpenAI-compatible and Ollama adapters."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_DURATION_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def error_text(response: httpx.Response) -> str:
    """Extract a concise provider error message from a response body."""
    try:
        data = response.json()
    except (ValueError, TypeError):
        data = None
    parts: list[str] = []
    if isinstance(data, Mapping):
        error = data.get("error")
        if isinstance(error, Mapping):
            for key in ("message", "type", "code"):
                value = error.get(key)
                if isinstance(value, str) and value.strip():
                    parts.append(value.strip())
        elif isinstance(error, str) and error.strip():
            parts.append(error.strip())
        for key in ("message", "detail"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
    if not parts:
        text = (response.text or "").strip()
        if text:
            parts.append(text)
    return " ".join(parts)[:500]


def _parse_duration_value(text: str, now: datetime | None) -> float | None:
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    tokens = _DURATION_RE.findall(text)
    if tokens and "".join(number + unit for number, unit in tokens) == text.replace(" ", ""):
        return round(
            sum(float(number) * _DURATION_UNITS[unit] for number, unit in tokens),
            6,
        )
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return max(0.0, (when - current.astimezone(UTC)).total_seconds())


def parse_duration(value: str | None) -> float | None:
    """Parse a header duration: numeric seconds, ``1m30s`` style or an HTTP date."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    return _parse_duration_value(text, None)


def parse_retry_after(headers: Mapping[str, str], *, now: datetime | None = None) -> float | None:
    """Read ``Retry-After`` from a response (case-insensitive headers)."""
    value: str | None = None
    for key, item in headers.items():
        if str(key).lower() == "retry-after":
            value = str(item)
            break
    if value is None or not value.strip():
        return None
    return _parse_duration_value(value.strip(), now)


def parse_json_object(text: str) -> dict[str, object] | None:
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def token_count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0


__all__ = ["error_text", "parse_duration", "parse_json_object", "parse_retry_after", "token_count"]
