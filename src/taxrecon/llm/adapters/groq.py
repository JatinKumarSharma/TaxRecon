"""Groq chat-completions adapter (plan 05 P2-03, doc 03 10.1).

Groq exposes an OpenAI-compatible ``/chat/completions`` endpoint. This adapter
maps requests/responses to the provider-agnostic base types, sends JSON-schema
structured output when the registry entry declares ``json_schema`` (and falls
back to ``json_object`` when it declares that), extracts usage, and maps
provider failures to stable :class:`LLMError` codes:

* 401/403 -> ``invalid_key`` (not retryable)
* 404 -> ``model_unavailable`` (not retryable)
* 429 -> ``quota_exhausted`` when the body reports a daily limit (RPD/TPD;
  ``daily_quota=True``, ``retry_after_s`` until 00:00 UTC) else
  ``rate_limited`` (retryable, honouring ``Retry-After``)
* 5xx -> ``provider_unavailable`` (retryable)
* timeout -> ``timeout`` (retryable)
* transport failure -> ``network_error`` (retryable)
* other 4xx -> ``invalid_request`` (not retryable)
* malformed 2xx payload -> ``invalid_response`` (not retryable)

Adapter error messages and any captured headers are scrubbed with the
provider key so the key never reaches logs, API errors or traces.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

import httpx

from taxrecon.llm.base import LLMError, LLMRequest, LLMResponse, ProviderHealth
from taxrecon.llm.redact import SecretRedactor, register_secret
from taxrecon.llm.registry import ModelEntry, ModelRegistry, get_registry

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_TIMEOUT_S = 30.0

_DAILY_QUOTA_RE = re.compile(
    r"\b(?:rpd|tpd)\b|(?:requests?|tokens?)\s+per\s+day|per\s+day\b|daily\s+(?:limit|quota)",
    re.IGNORECASE,
)
_DURATION_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


@dataclass(frozen=True, slots=True)
class RateLimitInfo:
    """Best-effort rate-limit headers returned by Groq (doc 03 8.1)."""

    requests_limit: int | None = None
    requests_remaining: int | None = None
    requests_reset_s: float | None = None
    tokens_limit: int | None = None
    tokens_remaining: int | None = None
    tokens_reset_s: float | None = None
    retry_after_s: float | None = None

    def as_dict(self) -> dict[str, int | float | None]:
        return {
            "requests_limit": self.requests_limit,
            "requests_remaining": self.requests_remaining,
            "requests_reset_s": self.requests_reset_s,
            "tokens_limit": self.tokens_limit,
            "tokens_remaining": self.tokens_remaining,
            "tokens_reset_s": self.tokens_reset_s,
            "retry_after_s": self.retry_after_s,
        }

    def quota_remaining(self) -> dict[str, int] | None:
        out: dict[str, int] = {}
        if self.requests_remaining is not None:
            out["requests"] = self.requests_remaining
        if self.tokens_remaining is not None:
            out["tokens"] = self.tokens_remaining
        return out or None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def seconds_until_utc_midnight(now: datetime | None = None) -> float:
    """Seconds until the next 00:00 UTC (Groq free-plan daily reset)."""
    current = now or _utcnow()
    current = current.replace(tzinfo=UTC) if current.tzinfo is None else current.astimezone(UTC)
    tomorrow = current + timedelta(days=1)
    next_midnight = datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=UTC)
    return max(0.0, (next_midnight - current).total_seconds())


def parse_duration(value: str | None) -> float | None:
    """Parse a duration header (``7``, ``7.5s``, ``1m30s``, ``500ms``, HTTP date)."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    tokens = _DURATION_TOKEN_RE.findall(text)
    if tokens and "".join(number + unit for number, unit in tokens) == text.replace(" ", ""):
        units = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
        total = sum(float(number) * units[unit] for number, unit in tokens)
        return round(total, 6) if math.isfinite(total) else None
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - _utcnow()).total_seconds())


def _int_header(headers: Mapping[str, str], name: str) -> int | None:
    raw = headers.get(name)
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return None


def parse_rate_limit_headers(headers: Mapping[str, str]) -> RateLimitInfo:
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    return RateLimitInfo(
        requests_limit=_int_header(lowered, "x-ratelimit-limit-requests"),
        requests_remaining=_int_header(lowered, "x-ratelimit-remaining-requests"),
        requests_reset_s=parse_duration(lowered.get("x-ratelimit-reset-requests")),
        tokens_limit=_int_header(lowered, "x-ratelimit-limit-tokens"),
        tokens_remaining=_int_header(lowered, "x-ratelimit-remaining-tokens"),
        tokens_reset_s=parse_duration(lowered.get("x-ratelimit-reset-tokens")),
        retry_after_s=parse_duration(lowered.get("retry-after")),
    )


def is_daily_quota_error(body_text: str) -> bool:
    """True when a Groq 429 body reports the requests/tokens-per-day limit."""
    return bool(body_text) and bool(_DAILY_QUOTA_RE.search(body_text))


def _error_text(response: httpx.Response) -> str:
    """Extract a human-readable provider error message from a response body."""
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


def _usage_tokens(payload: Mapping[str, object]) -> tuple[int, int]:
    """Read prompt/completion tokens from ``usage`` (or Groq's ``x_groq.usage``)."""

    def _read(source: object) -> tuple[int, int] | None:
        if not isinstance(source, Mapping):
            return None
        prompt = source.get("prompt_tokens")
        completion = source.get("completion_tokens")
        if not isinstance(prompt, int) or isinstance(prompt, bool):
            prompt = 0
        if not isinstance(completion, int) or isinstance(completion, bool):
            completion = 0
        return max(0, prompt), max(0, completion)

    usage = _read(payload.get("usage"))
    if usage is not None:
        return usage
    x_groq = payload.get("x_groq")
    if isinstance(x_groq, Mapping):
        nested = _read(x_groq.get("usage"))
        if nested is not None:
            return nested
    return 0, 0


class GroqAdapter:
    """Async Groq adapter implementing :class:`taxrecon.llm.base.LLMProvider`."""

    name = "groq"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        registry: ModelRegistry | None = None,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Groq API key must not be empty")
        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._registry = registry if registry is not None else get_registry()
        self._redactor = SecretRedactor([self._api_key])
        register_secret(self._api_key)
        self._client = client or httpx.AsyncClient(
            timeout=timeout_s, transport=transport, follow_redirects=False
        )
        self._owns_client = client is None
        self.last_rate_limit: RateLimitInfo | None = None

    def __repr__(self) -> str:
        return f"GroqAdapter(base_url={self._base_url!r})"

    def redact(self, text: str) -> str:
        """Scrub this adapter's key from text before it leaves the adapter."""
        return self._redactor.text(text)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> GroqAdapter:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "taxrecon-groq-adapter",
        }

    def _resolve_model(self, model: str) -> ModelEntry:
        entry = self._registry.maybe_get(model)
        if entry is None:
            for candidate in self._registry:
                if candidate.api_model_id == model and candidate.provider == "groq":
                    entry = candidate
                    break
        if entry is None or entry.provider != "groq":
            raise LLMError(
                "model_unavailable",
                f"model {model!r} is not available on Groq",
                retryable=False,
            )
        if entry.status == "retired":
            replacement = entry.replacement_id or "another model"
            raise LLMError(
                "model_unavailable",
                f"model {entry.id!r} is retired; use {replacement}",
                retryable=False,
            )
        if not entry.api_model_id:
            raise LLMError(
                "model_unavailable",
                f"model {entry.id!r} has no Groq model id",
                retryable=False,
            )
        return entry

    def _build_payload(self, req: LLMRequest, entry: ModelEntry) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": entry.api_model_id,
            "messages": [
                {"role": message.role, "content": message.content} for message in req.messages
            ],
            "temperature": req.temperature,
            "max_completion_tokens": req.max_output_tokens,
        }
        if req.json_schema is not None:
            if entry.structured_output == "json_schema":
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": req.schema_name or "diagnosis",
                        "schema": req.json_schema,
                        "strict": True,
                    },
                }
            elif entry.structured_output == "json_object":
                payload["response_format"] = {"type": "json_object"}
        return payload

    def _record_headers(self, headers: Mapping[str, str]) -> RateLimitInfo:
        info = parse_rate_limit_headers(headers)
        self.last_rate_limit = info
        return info

    def _message(self, prefix: str, body: str) -> str:
        cleaned = self._redactor.text(body.strip()) if body else ""
        if not cleaned:
            return self._redactor.text(prefix)
        return self._redactor.text(f"{prefix}: {cleaned}")

    def _raise_for_status(self, response: httpx.Response, model: str) -> None:
        status = response.status_code
        body = _error_text(response)
        if status in (401, 403):
            raise LLMError(
                "invalid_key",
                self._message(f"Groq rejected the API key (HTTP {status})", body),
                retryable=False,
            )
        if status == 404:
            raise LLMError(
                "model_unavailable",
                self._message(f"Groq model {model!r} is unavailable", body),
                retryable=False,
            )
        if status == 429:
            if is_daily_quota_error(body):
                raise LLMError(
                    "quota_exhausted",
                    self._message(
                        "Groq daily quota reached; resets at 00:00 UTC",
                        body,
                    ),
                    retryable=False,
                    retry_after_s=seconds_until_utc_midnight(),
                    daily_quota=True,
                )
            info = parse_rate_limit_headers(response.headers)
            retry_after = info.retry_after_s
            if retry_after is None:
                candidates = [
                    value
                    for value in (info.tokens_reset_s, info.requests_reset_s)
                    if value is not None
                ]
                retry_after = max(candidates) if candidates else None
            raise LLMError(
                "rate_limited",
                self._message("Groq rate limit reached (HTTP 429)", body),
                retryable=True,
                retry_after_s=retry_after,
            )
        if status >= 500:
            raise LLMError(
                "provider_unavailable",
                self._message(f"Groq is unavailable (HTTP {status})", body),
                retryable=True,
            )
        if 400 <= status < 500:
            raise LLMError(
                "invalid_request",
                self._message(f"Groq rejected the request (HTTP {status})", body),
                retryable=False,
            )
        raise LLMError(
            "provider_unavailable",
            self._message(f"Groq returned unexpected HTTP {status}", body),
            retryable=True,
        )

    async def complete(self, req: LLMRequest) -> LLMResponse:
        entry = self._resolve_model(req.model)
        payload = self._build_payload(req, entry)
        url = f"{self._base_url}/chat/completions"
        timeout = req.timeout_s if req.timeout_s is not None else self._timeout_s
        started = time.perf_counter()
        try:
            response = await self._client.post(
                url, headers=self._headers(), json=payload, timeout=timeout
            )
        except httpx.TimeoutException:
            raise LLMError(
                "timeout",
                self._redactor.text(f"Groq request timed out after {timeout:g}s"),
                retryable=True,
            ) from None
        except httpx.TransportError as exc:
            raise LLMError(
                "network_error",
                self._message("Groq is unreachable", str(exc)),
                retryable=True,
            ) from None
        except httpx.HTTPError as exc:
            raise LLMError(
                "network_error",
                self._message("Groq request failed", str(exc)),
                retryable=True,
            ) from None
        latency_ms = int((time.perf_counter() - started) * 1000)
        self._record_headers(response.headers)
        if response.status_code < 200 or response.status_code >= 300:
            self._raise_for_status(response, entry.id)
        try:
            data = response.json()
        except (ValueError, TypeError):
            raise LLMError(
                "invalid_response",
                "Groq returned a non-JSON response",
                retryable=False,
            ) from None
        if not isinstance(data, Mapping):
            raise LLMError(
                "invalid_response",
                "Groq returned an unexpected response shape",
                retryable=False,
            )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError(
                "invalid_response",
                "Groq response has no choices",
                retryable=False,
            )
        first = choices[0]
        if not isinstance(first, Mapping):
            raise LLMError(
                "invalid_response",
                "Groq response choice is malformed",
                retryable=False,
            )
        message = first.get("message")
        if not isinstance(message, Mapping):
            raise LLMError(
                "invalid_response",
                "Groq response has no message",
                retryable=False,
            )
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, Mapping):
            text = json.dumps(content, ensure_ascii=False)
        else:
            raise LLMError(
                "invalid_response",
                "Groq response has no text content",
                retryable=False,
            )
        parsed: dict[str, object] | None = None
        try:
            candidate = json.loads(text)
        except (ValueError, TypeError):
            candidate = None
        if isinstance(candidate, dict):
            parsed = candidate
        input_tokens, output_tokens = _usage_tokens(data)
        finish_reason = first.get("finish_reason")
        return LLMResponse(
            text=text,
            parsed=parsed,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            finish_reason=str(finish_reason) if finish_reason is not None else None,
            latency_ms=latency_ms,
            raw=dict(data),
        )

    async def list_models(self) -> list[str]:
        url = f"{self._base_url}/models"
        try:
            response = await self._client.get(url, headers=self._headers(), timeout=10.0)
        except httpx.TimeoutException:
            raise LLMError("timeout", "Groq model list request timed out", retryable=True) from None
        except httpx.HTTPError as exc:
            raise LLMError(
                "network_error",
                self._message("Groq is unreachable", str(exc)),
                retryable=True,
            ) from None
        self._record_headers(response.headers)
        if response.status_code < 200 or response.status_code >= 300:
            self._raise_for_status(response, "models")
        try:
            data = response.json()
        except (ValueError, TypeError):
            raise LLMError(
                "invalid_response", "Groq returned a non-JSON model list", retryable=False
            ) from None
        entries = data.get("data") if isinstance(data, Mapping) else None
        if not isinstance(entries, list):
            raise LLMError("invalid_response", "Groq model list is malformed", retryable=False)
        ids: list[str] = []
        for entry in entries:
            if isinstance(entry, Mapping) and isinstance(entry.get("id"), str):
                ids.append(entry["id"])
        return ids

    async def health(self) -> ProviderHealth:
        url = f"{self._base_url}/models"
        try:
            response = await self._client.get(url, headers=self._headers(), timeout=10.0)
        except httpx.TimeoutException:
            return ProviderHealth(
                ok=False,
                reachable=False,
                key_valid=None,
                detail="timeout",
            )
        except httpx.HTTPError:
            return ProviderHealth(
                ok=False,
                reachable=False,
                key_valid=None,
                detail="network_error",
            )
        info = self._record_headers(response.headers)
        status = response.status_code
        if status == 200:
            try:
                data = response.json()
                entries = data.get("data") if isinstance(data, Mapping) else None
                count = len(entries) if isinstance(entries, list) else None
            except (ValueError, TypeError):
                count = None
            detail = f"{count} models available" if count is not None else None
            return ProviderHealth(
                ok=True,
                reachable=True,
                key_valid=True,
                quota_remaining=info.quota_remaining(),
                detail=detail,
            )
        if status in (401, 403):
            return ProviderHealth(
                ok=False,
                reachable=True,
                key_valid=False,
                quota_remaining=info.quota_remaining(),
                detail="invalid_key",
            )
        if status == 429:
            body = _error_text(response)
            daily = is_daily_quota_error(body)
            return ProviderHealth(
                ok=False,
                reachable=True,
                key_valid=True,
                quota_remaining=info.quota_remaining(),
                detail="quota_exhausted" if daily else "rate_limited",
                retry_after_s=seconds_until_utc_midnight() if daily else info.retry_after_s,
            )
        if status >= 500:
            return ProviderHealth(
                ok=False,
                reachable=True,
                key_valid=None,
                quota_remaining=info.quota_remaining(),
                detail="provider_unavailable",
            )
        return ProviderHealth(
            ok=False,
            reachable=True,
            key_valid=None,
            quota_remaining=info.quota_remaining(),
            detail=f"http_{status}",
        )


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_TIMEOUT_S",
    "GroqAdapter",
    "RateLimitInfo",
    "is_daily_quota_error",
    "parse_duration",
    "parse_rate_limit_headers",
    "seconds_until_utc_midnight",
]
