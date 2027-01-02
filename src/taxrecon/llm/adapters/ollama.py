"""Ollama native adapter (plan 05 P2-04, doc 03 6 and 10.1).

Uses Ollama's native API: ``POST /api/chat`` for completions (JSON-schema
output via the ``format`` field), ``GET /api/tags`` for the model list and
health, and ``POST /api/show`` for local discovery metadata (parameter size,
context length, tools capability). Base URLs are restricted by the SSRF guard
to loopback, ``host.docker.internal`` or deployment-allowlisted local hosts.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from taxrecon.config import get_settings
from taxrecon.llm.adapters._http import (
    error_text,
    parse_json_object,
    parse_retry_after,
    token_count,
)
from taxrecon.llm.base import LLMError, LLMRequest, LLMResponse, ProviderHealth
from taxrecon.llm.redact import SecretRedactor
from taxrecon.llm.registry import ModelRegistry, get_registry
from taxrecon.llm.ssrf import HostResolver, SSRFError, validate_ollama_base_url

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_TIMEOUT_S = 60.0
_STRUCTURED_MODES = frozenset({"json_schema", "json_object", "none"})
_PARAM_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([bm])\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class OllamaModelInfo:
    """Metadata returned by ``POST /api/show`` for local discovery."""

    name: str
    parameter_size: str | None = None
    parameters_total_b: float | None = None
    context_tokens: int | None = None
    tool_calling: bool | None = None
    family: str | None = None


def parse_parameter_size(value: str | None) -> float | None:
    """Convert Ollama's ``details.parameter_size`` (``8.0B``) to billions."""
    if not value:
        return None
    match = _PARAM_SIZE_RE.match(value)
    if match is None:
        return None
    number = float(match.group(1))
    unit = match.group(2).lower()
    if unit == "b":
        return round(number, 3)
    return round(number / 1000.0, 6)


def _extract_context_tokens(data: Mapping[str, object]) -> int | None:
    model_info = data.get("model_info")
    if not isinstance(model_info, Mapping):
        return None
    architecture = model_info.get("general.architecture")
    if isinstance(architecture, str):
        value = model_info.get(f"{architecture}.context_length")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    for key, value in model_info.items():
        if (
            isinstance(key, str)
            and key.endswith(".context_length")
            and isinstance(value, int)
            and not isinstance(value, bool)
            and value > 0
        ):
            return value
    return None


def _extract_tool_calling(data: Mapping[str, object]) -> bool | None:
    capabilities = data.get("capabilities")
    if not isinstance(capabilities, list):
        return None
    return any(isinstance(item, str) and item == "tools" for item in capabilities)


def _extract_model_names(data: object) -> list[str] | None:
    entries = data.get("models") if isinstance(data, Mapping) else None
    if not isinstance(entries, list):
        return None
    names: list[str] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        name = entry.get("name") or entry.get("model")
        if isinstance(name, str) and name.strip() and name not in names:
            names.append(name)
    return names


class OllamaAdapter:
    """Async adapter for a local or Docker-hosted Ollama runtime."""

    name = "ollama"

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        edition: str | None = None,
        allowed_hosts: Iterable[str] = (),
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
            self._base_url = validate_ollama_base_url(
                base_url,
                edition=resolved_edition,
                allowed_hosts=allowed_hosts,
                resolver=resolver,
            )
        except SSRFError as exc:
            raise LLMError(
                "invalid_base_url",
                f"Invalid Ollama base URL: {exc}",
                retryable=False,
            ) from None
        self._timeout_s = timeout_s
        self._registry = registry if registry is not None else get_registry()
        self._structured_output = structured_output
        self._redactor = SecretRedactor()
        self._client = client or httpx.AsyncClient(
            timeout=timeout_s, transport=transport, follow_redirects=False
        )
        self._owns_client = client is None

    def __repr__(self) -> str:
        return f"OllamaAdapter(base_url={self._base_url!r})"

    def redact(self, text: str) -> str:
        """Scrub registered secrets and credential patterns from text."""
        return self._redactor.text(text)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> OllamaAdapter:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "taxrecon-ollama-adapter",
        }

    def _message(self, prefix: str, body: str) -> str:
        cleaned = self._redactor.text(body.strip()) if body else ""
        if not cleaned:
            return self._redactor.text(prefix)
        return self._redactor.text(f"{prefix}: {cleaned}")

    def _resolve_model(self, model: str) -> tuple[str, str]:
        if not isinstance(model, str) or not model.strip():
            raise LLMError("invalid_request", "model must not be empty", retryable=False)
        requested = model.strip()
        entry = self._registry.maybe_get(requested)
        if entry is None:
            for candidate in self._registry:
                if candidate.provider == "ollama" and candidate.ollama_tag == requested:
                    entry = candidate
                    break
        if entry is not None and entry.provider == "ollama":
            if entry.status == "retired":
                replacement = entry.replacement_id or "another model"
                raise LLMError(
                    "model_unavailable",
                    f"model {entry.id!r} is retired; use {replacement}",
                    retryable=False,
                )
            if not entry.ollama_tag:
                raise LLMError(
                    "model_unavailable",
                    f"model {entry.id!r} has no Ollama tag",
                    retryable=False,
                )
            return entry.ollama_tag, self._structured_output or entry.structured_output
        # A tag pulled outside the registry is allowed as an unverified model.
        return requested, self._structured_output or "json_schema"

    def _build_payload(self, req: LLMRequest, model: str, mode: str) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": model,
            "messages": [
                {"role": message.role, "content": message.content} for message in req.messages
            ],
            "stream": False,
            "options": {
                "temperature": req.temperature,
                "num_predict": req.max_output_tokens,
            },
        }
        if req.json_schema is not None:
            if mode == "json_schema":
                payload["format"] = req.json_schema
            elif mode == "json_object":
                payload["format"] = "json"
        return payload

    def _raise_for_status(self, response: httpx.Response, model: str | None) -> None:
        status = response.status_code
        body = error_text(response)
        if status in (401, 403):
            raise LLMError(
                "invalid_key",
                self._message(f"Ollama endpoint rejected the request (HTTP {status})", body),
                retryable=False,
            )
        if status == 402:
            raise LLMError(
                "quota_exhausted",
                self._message("Ollama endpoint reports a quota limit (HTTP 402)", body),
                retryable=False,
            )
        if status == 404:
            target = f"Ollama model {model!r}" if model else "Ollama endpoint"
            raise LLMError(
                "model_unavailable",
                self._message(f"{target} is unavailable", body),
                retryable=False,
            )
        if status == 429:
            raise LLMError(
                "rate_limited",
                self._message("Ollama endpoint rate limit reached (HTTP 429)", body),
                retryable=True,
                retry_after_s=parse_retry_after(response.headers),
            )
        if status >= 500:
            raise LLMError(
                "provider_unavailable",
                self._message(f"Ollama endpoint is unavailable (HTTP {status})", body),
                retryable=True,
            )
        if 400 <= status < 500:
            raise LLMError(
                "invalid_request",
                self._message(f"Ollama endpoint rejected the request (HTTP {status})", body),
                retryable=False,
            )
        raise LLMError(
            "provider_unavailable",
            self._message(f"Ollama endpoint returned unexpected HTTP {status}", body),
            retryable=True,
        )

    async def complete(self, req: LLMRequest) -> LLMResponse:
        model, mode = self._resolve_model(req.model)
        payload = self._build_payload(req, model, mode)
        url = f"{self._base_url}/api/chat"
        timeout = req.timeout_s if req.timeout_s is not None else self._timeout_s
        started = time.perf_counter()
        try:
            response = await self._client.post(
                url, headers=self._headers(), json=payload, timeout=timeout
            )
        except httpx.TimeoutException:
            raise LLMError(
                "timeout",
                self._redactor.text(f"Ollama request timed out after {timeout:g}s"),
                retryable=True,
            ) from None
        except httpx.HTTPError as exc:
            raise LLMError(
                "network_error",
                self._message("Ollama is unreachable", str(exc)),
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
                "Ollama returned a non-JSON response",
                retryable=False,
            ) from None
        if not isinstance(data, Mapping):
            raise LLMError(
                "invalid_response",
                "Ollama returned an unexpected response shape",
                retryable=False,
            )
        message = data.get("message")
        if not isinstance(message, Mapping):
            raise LLMError(
                "invalid_response",
                "Ollama response has no message",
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
                "Ollama response has no text content",
                retryable=False,
            )
        finish_reason = data.get("done_reason")
        return LLMResponse(
            text=text,
            parsed=parse_json_object(text),
            input_tokens=token_count(data.get("prompt_eval_count")),
            output_tokens=token_count(data.get("eval_count")),
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
            latency_ms=latency_ms,
            raw=dict(data),
        )

    async def list_models(self) -> list[str]:
        url = f"{self._base_url}/api/tags"
        try:
            response = await self._client.get(url, headers=self._headers(), timeout=10.0)
        except httpx.TimeoutException:
            raise LLMError(
                "timeout", "Ollama model list request timed out", retryable=True
            ) from None
        except httpx.HTTPError as exc:
            raise LLMError(
                "network_error",
                self._message("Ollama is unreachable", str(exc)),
                retryable=True,
            ) from None
        if response.status_code < 200 or response.status_code >= 300:
            self._raise_for_status(response, None)
        try:
            data = response.json()
        except (ValueError, TypeError):
            raise LLMError(
                "invalid_response", "Ollama returned a non-JSON model list", retryable=False
            ) from None
        names = _extract_model_names(data)
        if names is None:
            raise LLMError("invalid_response", "Ollama model list is malformed", retryable=False)
        return names

    async def show_model(self, model: str) -> OllamaModelInfo:
        """Read ``/api/show`` metadata for local discovery (size, context, tools)."""
        tag, _ = self._resolve_model(model)
        url = f"{self._base_url}/api/show"
        try:
            response = await self._client.post(
                url,
                headers=self._headers(),
                json={"model": tag},
                timeout=10.0,
            )
        except httpx.TimeoutException:
            raise LLMError(
                "timeout", "Ollama model info request timed out", retryable=True
            ) from None
        except httpx.HTTPError as exc:
            raise LLMError(
                "network_error",
                self._message("Ollama is unreachable", str(exc)),
                retryable=True,
            ) from None
        if response.status_code < 200 or response.status_code >= 300:
            self._raise_for_status(response, tag)
        try:
            data = response.json()
        except (ValueError, TypeError):
            raise LLMError(
                "invalid_response", "Ollama returned non-JSON model info", retryable=False
            ) from None
        if not isinstance(data, Mapping):
            raise LLMError("invalid_response", "Ollama model info is malformed", retryable=False)
        details = data.get("details")
        parameter_size: str | None = None
        family: str | None = None
        if isinstance(details, Mapping):
            raw_size = details.get("parameter_size")
            if isinstance(raw_size, str):
                parameter_size = raw_size
            raw_family = details.get("family")
            if isinstance(raw_family, str):
                family = raw_family
        return OllamaModelInfo(
            name=tag,
            parameter_size=parameter_size,
            parameters_total_b=parse_parameter_size(parameter_size),
            context_tokens=_extract_context_tokens(data),
            tool_calling=_extract_tool_calling(data),
            family=family,
        )

    async def health(self) -> ProviderHealth:
        url = f"{self._base_url}/api/tags"
        try:
            response = await self._client.get(url, headers=self._headers(), timeout=10.0)
        except httpx.TimeoutException:
            return ProviderHealth(ok=False, reachable=False, key_valid=None, detail="timeout")
        except httpx.HTTPError:
            return ProviderHealth(ok=False, reachable=False, key_valid=None, detail="network_error")
        status = response.status_code
        if status == 200:
            try:
                payload: Any = response.json()
                names = _extract_model_names(payload)
                count = len(names) if names is not None else None
            except (ValueError, TypeError):
                count = None
            detail = f"{count} models available" if count is not None else None
            return ProviderHealth(ok=True, reachable=True, key_valid=None, detail=detail)
        if status in (401, 403):
            return ProviderHealth(ok=False, reachable=True, key_valid=False, detail="invalid_key")
        if status == 429:
            return ProviderHealth(
                ok=False,
                reachable=True,
                key_valid=None,
                detail="rate_limited",
                retry_after_s=parse_retry_after(response.headers),
            )
        if status >= 500:
            return ProviderHealth(
                ok=False, reachable=True, key_valid=None, detail="provider_unavailable"
            )
        return ProviderHealth(ok=False, reachable=True, key_valid=None, detail=f"http_{status}")


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_TIMEOUT_S",
    "OllamaAdapter",
    "OllamaModelInfo",
    "parse_parameter_size",
]
