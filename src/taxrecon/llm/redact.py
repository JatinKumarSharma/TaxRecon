"""Secret scrubbing for logs, errors, traces and audit payloads (P2-02, doc 05 10).

Two layers of protection:

* configured secrets (explicitly passed, registered at runtime by adapters, or
  read from the master/platform key environment variables) are replaced
  literally, longest first;
* common credential shapes (``sk-``, ``gsk_``, ``hf_``, ``Bearer`` tokens,
  ``api_key=...`` query/form values and JSON-style secret fields) are masked
  even when the secret was never registered.

Mapping keys that look like credentials are always masked. The module is safe
for the logging path: it never logs or raises on malformed input.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterable, Mapping

REDACTED = "***"

_SECRET_ENV_VARS = (
    "TAXRECON_SECRET_KEY",
    "PLATFORM_LLM_KEY",
    "GROQ_API_KEY",
    "HF_TOKEN",
    "BACKUP_KEY",
    "RESEND_API_KEY",
)

_SENSITIVE_KEY_RE = re.compile(
    r"(token|secret|password|passwd|authorization|api[_-]?key|private[_-]?key"
    r"|backup[_-]?key|access[_-]?key|cookie|credential)",
    re.IGNORECASE,
)

_BEARER_RE = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{8,}", re.IGNORECASE)
_PREFIX_KEY_RE = re.compile(r"\b(?:sk|gsk|rk|hf|pk)[-_][A-Za-z0-9_\-]{8,}")
_GOOGLE_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}")
_QUERY_SECRET_RE = re.compile(r"(?i)([?&](?:api[_-]?key|key|token|access_token|secret)=)[^&\s]+")
_ASSIGNMENT_SECRET_RE = re.compile(
    r"(?i)([\"']?(?:api[_-]?key|authorization|token|secret|password)[\"']?"
    r"\s*[:=]\s*[\"']?)([^\"'\s,}]+)"
)

_LOCK = threading.Lock()
_REGISTERED_SECRETS: set[str] = set()


def _clean_secret(secret: str | None) -> str:
    if not isinstance(secret, str):
        return ""
    return secret.strip()


def register_secret(secret: str | None) -> None:
    """Register a runtime secret (e.g. a user's provider key) for scrubbing."""
    cleaned = _clean_secret(secret)
    if cleaned:
        with _LOCK:
            _REGISTERED_SECRETS.add(cleaned)


def registered_secrets() -> tuple[str, ...]:
    """Return a snapshot of runtime-registered secrets (for tests/diagnostics)."""
    with _LOCK:
        return tuple(sorted(_REGISTERED_SECRETS))


def _environment_secrets() -> list[str]:
    values: list[str] = []
    for name in _SECRET_ENV_VARS:
        value = _clean_secret(os.environ.get(name))
        if value:
            values.append(value)
    try:
        from taxrecon.config import get_settings

        configured = _clean_secret(get_settings().secret_key)
    except Exception:  # pragma: no cover - logging must never fail on config
        configured = ""
    if configured:
        values.append(configured)
    return values


def _configured_secrets(extra: Iterable[str] = ()) -> list[str]:
    candidates: set[str] = set()
    for value in (*_environment_secrets(), *registered_secrets(), *_iter_secrets(extra)):
        cleaned = _clean_secret(value)
        # Keys are never shorter than a few characters; skipping tiny strings
        # avoids mangling ordinary log text if a misconfigured value is blank.
        if len(cleaned) >= 4:
            candidates.add(cleaned)
    # Longest first so a secret containing another secret is fully masked.
    return sorted(candidates, key=len, reverse=True)


def _iter_secrets(values: Iterable[str]) -> Iterable[str]:
    for value in values:
        if isinstance(value, str):
            yield value


def _scrub_patterns(text: str) -> str:
    text = _BEARER_RE.sub(lambda match: f"{match.group(1)} {REDACTED}", text)
    text = _PREFIX_KEY_RE.sub(REDACTED, text)
    text = _GOOGLE_KEY_RE.sub(REDACTED, text)
    text = _QUERY_SECRET_RE.sub(lambda match: f"{match.group(1)}{REDACTED}", text)
    text = _ASSIGNMENT_SECRET_RE.sub(lambda match: f"{match.group(1)}{REDACTED}", text)
    return text


def redact_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Scrub configured secrets and credential-shaped substrings from ``text``."""
    if not isinstance(text, str):
        text = str(text)
    for secret in _configured_secrets(secrets):
        if secret in text:
            text = text.replace(secret, REDACTED)
    return _scrub_patterns(text)


def redact(value: object, secrets: Iterable[str] = ()) -> object:
    """Recursively scrub a JSON-like value (mappings, lists, tuples, strings).

    Mapping keys matching credential names become ``***``. Unknown values are
    converted to their string form and scrubbed so nothing leaks through an
    exception or SDK object.
    """
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, Mapping):
        return {
            str(key): (REDACTED if _SENSITIVE_KEY_RE.search(str(key)) else redact(item, secrets))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact(item, secrets) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(str(value), secrets)


def redact_headers(headers: Mapping[str, str], secrets: Iterable[str] = ()) -> dict[str, str]:
    """Return a copy of HTTP headers with credentials masked and values scrubbed."""
    out: dict[str, str] = {}
    for key, value in headers.items():
        name = str(key)
        if _SENSITIVE_KEY_RE.search(name):
            out[name] = REDACTED
        else:
            out[name] = redact_text(str(value), secrets)
    return out


def redact_error(error: BaseException, secrets: Iterable[str] = ()) -> str:
    """Format an exception for logs/errors with secrets scrubbed."""
    message = str(error)
    rendered = f"{type(error).__name__}: {message}" if message else type(error).__name__
    return redact_text(rendered, secrets)


class SecretRedactor:
    """A per-provider redactor bound to a key (and the global registry)."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: tuple[str, ...] = tuple(
            cleaned for cleaned in (_clean_secret(s) for s in secrets) if cleaned
        )

    def register(self, secret: str | None) -> None:
        cleaned = _clean_secret(secret)
        if not cleaned:
            return
        self._secrets = (*self._secrets, cleaned)
        register_secret(cleaned)

    def text(self, value: str) -> str:
        return redact_text(value, self._secrets)

    def value(self, value: object) -> object:
        return redact(value, self._secrets)

    def headers(self, headers: Mapping[str, str]) -> dict[str, str]:
        return redact_headers(headers, self._secrets)

    def error(self, error: BaseException) -> str:
        return redact_error(error, self._secrets)


__all__ = [
    "REDACTED",
    "SecretRedactor",
    "redact",
    "redact_error",
    "redact_headers",
    "redact_text",
    "register_secret",
    "registered_secrets",
]
