"""Provider-agnostic LLM interface (plan 05 §10, doc 03 §2).

Adapters implement :class:`LLMProvider`; agents talk to the router, never to a
provider directly. Requests and responses are plain dataclasses so adapters and
tests can construct them without coupling to a vendor SDK.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """One message in the chat transcript sent to a provider."""

    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """A single completion request.

    ``model`` is the registry ``api_model_id`` / ``ollama_tag`` (or an adapter
    specific id for a custom endpoint). ``json_schema`` requests structured
    JSON output when the adapter/model supports it.
    """

    model: str
    messages: Sequence[ChatMessage]
    json_schema: dict[str, Any] | None = None
    max_output_tokens: int = 1200
    temperature: float = 0.0
    timeout_s: float | None = None
    schema_name: str = "diagnosis"


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """A completion response plus usage metadata required by the ledger."""

    text: str
    parsed: dict[str, Any] | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str | None = None
    latency_ms: int = 0
    raw: object | None = None


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    """Best-effort provider health for the settings/test endpoints."""

    ok: bool
    reachable: bool
    key_valid: bool | None = None
    quota_remaining: dict[str, int] | None = None
    detail: str | None = None
    retry_after_s: float | None = None


class LLMError(Exception):
    """Normalised provider error with a stable machine-readable code.

    Adapters map vendor errors to these codes; ``redact`` runs on ``message``
    before it reaches a log, API error envelope or ``agent_runs`` row.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after_s: float | None = None,
        daily_quota: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after_s = retry_after_s
        # True for a provider daily-quota 429 (e.g. Groq RPD/TPD): retries and
        # the circuit breaker must stay open until 00:00 UTC.
        self.daily_quota = daily_quota


@runtime_checkable
class LLMProvider(Protocol):
    """The single interface every model adapter implements."""

    name: str

    async def complete(self, req: LLMRequest) -> LLMResponse: ...

    async def list_models(self) -> list[str]: ...

    async def health(self) -> ProviderHealth: ...
