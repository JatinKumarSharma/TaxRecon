"""OpenAI-compatible gateway adapter (plan 05 P2-04, doc 03 10.1).

Works with any ``/v1`` chat-completions endpoint: self-hosted company gateways,
vLLM, llama.cpp server and LM Studio. The base URL is validated by the SSRF
guard (:mod:`taxrecon.llm.ssrf`) before any request is made: custom URLs are
only accepted in self-host mode and must resolve to a non-public address or an
owner-allow-listed IP. The bearer key is optional for local gateways and is
scrubbed from every error message.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from taxrecon.config import get_settings
from taxrecon.llm.adapters._http import (
    error_text,
    parse_json_object,
    parse_retry_after,
    token_count,
)
from taxrecon.llm.base import LLMError, LLMRequest, LLMResponse, ProviderHealth
from taxrecon.llm.redact import SecretRedactor, register_secret
from taxrecon.llm.registry import ModelEntry, ModelRegistry, get_registry
from taxrecon.llm.ssrf import (
    HostResolver,
    SSRFError,
    validate_openai_compat_base_url,
)

DEFAULT_TIMEOUT_S = 30.0
_STRUCTURED_MODES = frozenset({"json_schema", "json_object", "none"})


def _normalize_base_url(base_url: str) -> str:
    trimmed = base_url.rstrip("/")
    split = urlsplit(trimmed)
    if not split.path or split.path == "/":
        return f"{trimmed}/v1"
    return trimmed


def _extract_model_ids(data: object) -> list[str] | None:
    entries = data.get("data") if isinstance(data, Mapping) else None
    if not isinstance(entries, list):
        return None
    ids: list[str] = []
    for entry in entries:
        if isinstance(entry, Mapping) and isinstance(entry.get("id"), str) and entry["id"].strip():
            ids.append(entry["id"])
    return ids


class OpenAICompatAdapter:
    """Async adapter for any OpenAI-compatible ``/chat/completions`` endpoint."""

    name = "openai_compat"

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        *,
        edition: str | None = None,
        allowlist: Iterable[str] = (),
        timeout_s: float = DEFAULT_TIMEOUT_S,
        registry: ModelRegistry | None = None,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: HostResolver | None = None,
        structured_output: str | None = None,
    ) -> None:
        if structured_output is not None and structured_output not in _STRUCTURED_MODES:
            raise ValueError(
                f"structured_output must be one of {sorted(_STRUCTURED_MODES)} or None"
            )
        resolved_edition = edition if edition is not None else get_settings().edition
        try:
            validated = validate_openai_compat_base_url(
                base_url,
                edition=resolved_edition,
                allowlist=allowlist,
                resolver=resolver,
            )
        except SSRFError as exc:
            raise LLMError(
                "invalid_base_url",
                f"Invalid OpenAI-compatible base URL: {exc}",
                retryable=False,
            ) from None
        self._base_url = _normalize_base_url(validated)
        cleaned_key = api_key.strip() if isinstance(api_key, str) else ""
        self._api_key: str | None = cleaned_key or None
        if self._api_key is not None:
            register_secret(self._api_key)
        self._redactor = SecretRedactor([self._api_key] if self._api_key is not None else ())
        self._timeout_s = timeout_s
        self._registry = registry if registry is not None else get_registry()
        self._structured_output = structured_output
        self._client = client or httpx.AsyncClient(
            timeout=timeout_s, transport=transport, follow_redirects=False
        )
        self._owns_client = client is None

    def __repr__(self) -> str:
        return f"OpenAICompatAdapter(base_url={self._base_url!r})"

    def redact(self, text: str) -> str:
        """Scrub this adapter's key from text before it leaves the adapter."""
        return self._redactor.text(text)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> OpenAICompatAdapter:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "taxrecon-openai-compat-adapter",
        }
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _message(self, prefix: str, body: str) -> str:
        cleaned = self._redactor.text(body.strip()) if body else ""
        if not cleaned:
            return self._redactor.text(prefix)
        return self._redactor.text(f"{prefix}: {cleaned}")

    def _resolve_model(self, model: str) -> tuple[str, str]:
        if not isinstance(model, str) or not model.strip():
            raise LLMError("invalid_request", "model must not be empty", retryable=False)
        requested = model.strip()
        entry: ModelEntry | None = self._registry.maybe_get(requested)
        if entry is None:
            for candidate in self._registry:
                if candidate.provider == "openai_compat" and candidate.api_model_id == requested:
                    entry = candidate
                    break
        if entry is not None and entry.provider == "openai_compat":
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
                    f"model {entry.id!r} has no API model id",
                    retryable=False,
                )
            return entry.api_model_id, self._structured_output or entry.structured_output
        # Custom servers serve model ids that are not in the registry; pass the
        # id through as typed and treat it as unverified upstream.
        return requested, self._structured_output or "json_schema"

    def _build_payload(self, req: LLMRequest, model: str, mode: str) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": model,
            "messages": [
                {"role": message.role, "content": message.content} for message in req.messages
            ],
            "temperature": req.temperature,
            "max_tokens": req.max_output_tokens,
        }
        if req.json_schema is not None:
            if mode == "json_schema":
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": req.schema_name or "diagnosis",
                        "schema": req.json_schema,
                        "strict": True,
                    },
                }
            elif mode == "json_object":
                payload["response_format"] = {"type": "json_object"}
        return payload

    def _raise_for_status(self, response: httpx.Response, model: str | None) -> None:
        status = response.status_code
        body = error_text(response)
        if status in (401, 403):
            raise LLMError(
                "invalid_key",
                self._message(
                    f"OpenAI-compatible endpoint rejected the API key (HTTP {status})", body
                ),
                retryable=False,
            )
        if status == 402:
            raise LLMError(
                "quota_exhausted",
                self._message(
                    "OpenAI-compatible endpoint reports no credit or quota (HTTP 402)", body
                ),
                retryable=False,
            )
        if status == 404:
            target = f"model {model!r}" if model else "endpoint"
            raise LLMError(
                "model_unavailable",
                self._message(f"OpenAI-compatible {target} is unavailable", body),
                retryable=False,
            )
        if status == 429:
            raise LLMError(
                "rate_limited",
                self._message("OpenAI-compatible endpoint rate limit reached (HTTP 429)", body),
                retryable=True,
                retry_after_s=parse_retry_after(response.headers),
            )
        if status >= 500:
            raise LLMError(
                "provider_unavailable",
                self._message(f"OpenAI-compatible endpoint is unavailable (HTTP {status})", body),
                retryable=True,
            )
        if 400 <= status < 500:
            raise LLMError(
                "invalid_request",
                self._message(
                    f"OpenAI-compatible endpoint rejected the request (HTTP {status})", body
                ),
                retryable=False,
            )
        raise LLMError(
            "provider_unavailable",
            self._message(f"OpenAI-compatible endpoint returned unexpected HTTP {status}", body),
            retryable=True,
        )

    async def complete(self, req: LLMRequest) -> LLMResponse:
        model, mode = self._resolve_model(req.model)
        payload = self._build_payload(req, model, mode)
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
                self._redactor.text(f"OpenAI-compatible request timed out after {timeout:g}s"),
                retryable=True,
            ) from None
        except httpx.HTTPError as exc:
            raise LLMError(
                "network_error",
                self._message("OpenAI-compatible endpoint is unreachable", str(exc)),
                retryable=True,
            ) from None
        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code < 200 or response.status_code >= 300:
            self._raise_for_status(response, model)
        try:
            data = response.json()
        except (ValueError, TypeError):
            raise LLMError(
                "invalid_response",
                "OpenAI-compatible endpoint returned a non-JSON response",
                retryable=False,
            ) from None
        if not isinstance(data, Mapping):
            raise LLMError(
                "invalid_response",
                "OpenAI-compatible endpoint returned an unexpected response shape",
                retryable=False,
            )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError(
                "invalid_response",
                "OpenAI-compatible response has no choices",
                retryable=False,
            )
        first = choices[0]
        if not isinstance(first, Mapping):
            raise LLMError(
                "invalid_response",
                "OpenAI-compatible response choice is malformed",
                retryable=False,
            )
        message = first.get("message")
        if not isinstance(message, Mapping):
            raise LLMError(
                "invalid_response",
                "OpenAI-compatible response has no message",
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
                "OpenAI-compatible response has no text content",
                retryable=False,
            )
        usage = data.get("usage")
        input_tokens = 0
        output_tokens = 0
        if isinstance(usage, Mapping):
            input_tokens = token_count(usage.get("prompt_tokens")) or token_count(
                usage.get("input_tokens")
            )
            output_tokens = token_count(usage.get("completion_tokens")) or token_count(
                usage.get("output_tokens")
            )
        finish_reason = first.get("finish_reason")
        return LLMResponse(
            text=text,
            parsed=parse_json_object(text),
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
            raise LLMError(
                "timeout", "OpenAI-compatible model list request timed out", retryable=True
            ) from None
        except httpx.HTTPError as exc:
            raise LLMError(
                "network_error",
                self._message("OpenAI-compatible endpoint is unreachable", str(exc)),
                retryable=True,
            ) from None
        if response.status_code < 200 or response.status_code >= 300:
            self._raise_for_status(response, None)
        try:
            data = response.json()
        except (ValueError, TypeError):
            raise LLMError(
                "invalid_response",
                "OpenAI-compatible endpoint returned a non-JSON model list",
                retryable=False,
            ) from None
        ids = _extract_model_ids(data)
        if ids is None:
            raise LLMError(
                "invalid_response",
                "OpenAI-compatible model list is malformed",
                retryable=False,
            )
        return ids

    async def health(self) -> ProviderHealth:
        url = f"{self._base_url}/models"
        try:
            response = await self._client.get(url, headers=self._headers(), timeout=10.0)
        except httpx.TimeoutException:
            return ProviderHealth(ok=False, reachable=False, key_valid=None, detail="timeout")
        except httpx.HTTPError:
            return ProviderHealth(ok=False, reachable=False, key_valid=None, detail="network_error")
        status = response.status_code
        if status == 200:
            try:
                data: Any = response.json()
                ids = _extract_model_ids(data)
                count = len(ids) if ids is not None else None
            except (ValueError, TypeError):
                count = None
            detail = f"{count} models available" if count is not None else None
            return ProviderHealth(ok=True, reachable=True, key_valid=True, detail=detail)
        if status in (401, 403):
            return ProviderHealth(ok=False, reachable=True, key_valid=False, detail="invalid_key")
        if status == 402:
            return ProviderHealth(
                ok=False, reachable=True, key_valid=True, detail="quota_exhausted"
            )
        if status == 429:
            return ProviderHealth(
                ok=False,
                reachable=True,
                key_valid=True,
                detail="rate_limited",
                retry_after_s=parse_retry_after(response.headers),
            )
        if status >= 500:
            return ProviderHealth(
                ok=False, reachable=True, key_valid=None, detail="provider_unavailable"
            )
        return ProviderHealth(ok=False, reachable=True, key_valid=None, detail=f"http_{status}")


__all__ = ["DEFAULT_TIMEOUT_S", "OpenAICompatAdapter"]
