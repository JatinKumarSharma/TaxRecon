"""AI provider settings: encrypted keys, validation, connection test (P2-06).

Each organisation has at most one active ``provider_configs`` row and one
optional fallback row. API keys are write-only from the API's point of view:
they are encrypted with AES-256-GCM under ``TAXRECON_SECRET_KEY`` and only the
masked ``key_hint`` (last four characters) is ever returned. A PUT that omits
the key keeps the stored key when the provider is unchanged, so the UI never
has to send a key back to preserve it.

Provider and model choices are validated against ``registry/models.yaml`` and
the edition: local models (Ollama) and custom OpenAI-compatible gateways are
only accepted in self-host mode, and their base URLs pass the SSRF guard before
anything is stored. ``POST /settings/ai/test`` makes one minimal live call and
maps failures to stable, distinct error codes.
"""

from __future__ import annotations

import inspect
import json
import math
import time
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.agents import smoke as smoke_runner
from taxrecon.agents.prompts import render_prompt
from taxrecon.api.errors import (
    InvalidBaseUrlError,
    InvalidSettingsError,
    KeyUnreadableError,
    LocalModeUnavailableError,
    ModelUnavailableError,
    ProviderTestError,
    UnsupportedModelError,
)
from taxrecon.config import Settings, get_settings
from taxrecon.db.engine import session_scope
from taxrecon.db.models import ModelCheck, Org, ProviderConfig, UsageLedger, utcnow
from taxrecon.llm.adapters.groq import GroqAdapter
from taxrecon.llm.adapters.ollama import OllamaAdapter, OllamaModelInfo
from taxrecon.llm.adapters.openai_compat import OpenAICompatAdapter
from taxrecon.llm.base import ChatMessage, LLMError, LLMProvider, LLMRequest
from taxrecon.llm.budget import (
    BudgetStore,
    PlatformQuotaPolicy,
    next_utc_month,
    start_of_utc_month,
)
from taxrecon.llm.crypto import CryptoError, decrypt_secret, encrypt_with_hint
from taxrecon.llm.redact import redact_text, register_secret
from taxrecon.llm.registry import (
    ModelCapabilities,
    ModelEntry,
    ModelRegistry,
    check_floor,
    get_registry,
)
from taxrecon.llm.ssrf import (
    HostResolver,
    SSRFError,
    validate_ollama_base_url,
    validate_openai_compat_base_url,
)
from taxrecon.services.snapshots import DEFAULT_ORG_ID, DEFAULT_ORG_NAME, DEFAULT_ORG_SLUG

MODES = ("api", "local", "engine_only")
API_PROVIDERS = ("groq", "openai_compat")
HOSTED_DEFAULT_MONTHLY_CAP_USD = Decimal("5")
SELF_HOST_DEFAULT_MONTHLY_CAP_USD = Decimal("0")
MAX_MONTHLY_CAP_USD = Decimal("100000")
_MICRO_USD = Decimal("1_000_000")
_CAP_QUANTUM = Decimal("0.000001")
_CONNECTION_TEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


class AdapterFactory(Protocol):
    """Injected adapter construction for connection tests (tests fake this)."""

    def __call__(self, target: AdapterTarget) -> LLMProvider: ...


class LocalProbe(Protocol):
    """Injected loopback discovery for ``GET /settings/ai/models``."""

    def __call__(self) -> Awaitable[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class AdapterTarget:
    """Concrete provider target used to build an adapter for a test call."""

    provider: str
    model: str
    base_url: str | None
    api_key: str | None


@dataclass(frozen=True, slots=True)
class AIFallbackInput:
    mode: str | None = None
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None


@dataclass(frozen=True, slots=True)
class AISettingsInput:
    mode: str
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    monthly_cap_usd: float | None = None
    fallback: AIFallbackInput | None = None


@dataclass(frozen=True, slots=True)
class AITestInput:
    mode: str | None = None
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None


@dataclass(frozen=True, slots=True)
class _ValidatedTarget:
    mode: str
    provider: str | None
    model: str | None
    base_url: str | None
    tier: str | None


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _cap_quantum(value: Decimal) -> Decimal:
    return value.quantize(_CAP_QUANTUM, rounding=ROUND_HALF_UP)


def build_adapter(
    target: AdapterTarget,
    *,
    settings: Settings,
    registry: ModelRegistry,
    adapter_factory: AdapterFactory | None = None,
    resolver: HostResolver | None = None,
) -> LLMProvider:
    """Build the provider adapter for ``target`` (shared by settings and diagnosis).

    ``adapter_factory``, when given, is used for every provider (tests inject a
    fake); otherwise the concrete adapter is constructed from ``settings`` and
    the registry. Provider construction is the only place that knows a key.
    """
    if adapter_factory is not None:
        return adapter_factory(target)
    if target.provider == "groq":
        if not target.api_key:
            raise LLMError("api_key_missing", "No API key is configured for Groq.", retryable=False)
        return GroqAdapter(target.api_key, registry=registry)
    if target.provider == "openai_compat":
        return OpenAICompatAdapter(
            target.base_url or "",
            target.api_key,
            edition=settings.edition,
            allowlist=settings.openai_compat_allowlist_list,
            registry=registry,
            resolver=resolver,
        )
    if target.provider == "ollama":
        return OllamaAdapter(
            target.base_url or settings.ollama_base_url,
            edition=settings.edition,
            allowed_hosts=settings.ollama_allowed_hosts_list,
            registry=registry,
            resolver=resolver,
        )
    raise LLMError(
        "unsupported_model",
        f"provider {target.provider!r} is not supported",
        retryable=False,
    )


class AISettingsService:
    """Read/write AI provider configuration for an organisation."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings | None = None,
        *,
        registry: ModelRegistry | None = None,
        budget_store: BudgetStore | None = None,
        adapter_factory: AdapterFactory | None = None,
        local_probe: LocalProbe | None = None,
        resolver: HostResolver | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings or get_settings()
        self._registry = registry or get_registry()
        self._budget = budget_store or BudgetStore(
            session_factory,
            policy=PlatformQuotaPolicy.from_settings(self._settings),
        )
        self._adapter_factory = adapter_factory
        self._local_probe = local_probe
        self._resolver = resolver

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def session_factory(self) -> sessionmaker[Session]:
        return self._session_factory

    @property
    def registry(self) -> ModelRegistry:
        return self._registry

    # ------------------------------------------------------------------ org

    def ensure_default_org(self) -> str:
        """Return the single local workspace used until accounts arrive in P6a."""
        try:
            with session_scope(self._session_factory) as session:
                if session.get(Org, DEFAULT_ORG_ID) is None:
                    session.add(
                        Org(
                            id=DEFAULT_ORG_ID,
                            name=DEFAULT_ORG_NAME,
                            slug=DEFAULT_ORG_SLUG,
                            kind="customer",
                        )
                    )
            return DEFAULT_ORG_ID
        except IntegrityError:
            with self._session_factory() as session:
                if session.get(Org, DEFAULT_ORG_ID) is not None:
                    return DEFAULT_ORG_ID
            raise

    # -------------------------------------------------------------- reading

    def get_settings(self, org_id: str) -> dict[str, Any]:
        """Return the org's AI settings without ever exposing a key."""
        now = utcnow()
        with self._session_factory() as session:
            rows = list(
                session.scalars(select(ProviderConfig).where(ProviderConfig.org_id == org_id))
            )
        active = next((row for row in rows if not row.is_fallback), None)
        fallback = next((row for row in rows if row.is_fallback), None)
        default_cap = self._default_cap()

        if active is None:
            mode = "engine_only"
            provider = None
            model = None
            base_url = None
            has_key = False
            key_hint = None
            tier = None
            smoke_status = None
            smoke_result = None
            cap = default_cap
        else:
            mode = active.mode
            provider = active.provider
            model = active.model_id
            base_url = active.base_url
            has_key = active.api_key_enc is not None
            key_hint = active.key_hint
            tier = active.tier
            smoke_status = active.smoke_status
            smoke_result = active.smoke_result_json
            cap = self._row_cap(active)

        result: dict[str, Any] = {
            "org_id": org_id,
            "edition": self._settings.edition,
            "mode": mode,
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "has_key": has_key,
            "key_hint": key_hint,
            "tier": tier,
            "smoke_status": smoke_status,
            "smoke_result": smoke_result,
            "monthly_cap_usd": float(cap),
            "fallback": None if fallback is None else self._fallback_payload(fallback),
            "usage": self._usage_summary(org_id, cap, now),
            "platform": self._platform_payload(org_id, now),
        }
        return result

    @staticmethod
    def _row_cap(row: ProviderConfig) -> Decimal:
        return _cap_quantum(Decimal(str(row.monthly_cap_usd)))

    def _default_cap(self) -> Decimal:
        if self._settings.edition == "hosted":
            return HOSTED_DEFAULT_MONTHLY_CAP_USD
        return SELF_HOST_DEFAULT_MONTHLY_CAP_USD

    @staticmethod
    def _fallback_payload(row: ProviderConfig) -> dict[str, Any]:
        return {
            "mode": row.mode,
            "provider": row.provider,
            "model": row.model_id,
            "base_url": row.base_url,
            "has_key": row.api_key_enc is not None,
            "key_hint": row.key_hint,
            "tier": row.tier,
            "smoke_status": row.smoke_status,
            "smoke_result": row.smoke_result_json,
        }

    def _usage_summary(self, org_id: str, cap: Decimal, now: datetime) -> dict[str, Any]:
        start = start_of_utc_month(now)
        end = next_utc_month(now)
        actor_key = f"org:{org_id}"
        with self._session_factory() as session:
            count, input_tokens, output_tokens, cost = session.execute(
                select(
                    func.count(UsageLedger.id),
                    func.coalesce(func.sum(UsageLedger.input_tokens), 0),
                    func.coalesce(func.sum(UsageLedger.output_tokens), 0),
                    func.coalesce(func.sum(UsageLedger.cost_micro_usd), 0),
                ).where(
                    UsageLedger.actor_key == actor_key,
                    UsageLedger.occurred_at >= start,
                    UsageLedger.occurred_at < end,
                )
            ).one()
        spend_micro = int(cost)
        cap_micro = self._cap_micro_usd(cap)
        return {
            "month": now.astimezone(UTC).strftime("%Y-%m"),
            "calls": int(count),
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "spend_micro_usd": spend_micro,
            "spend_usd": round(spend_micro / 1_000_000, 6),
            "monthly_cap_usd": float(cap),
            "monthly_cap_micro_usd": cap_micro,
            "cap_reached": cap_micro > 0 and spend_micro >= cap_micro,
        }

    @staticmethod
    def _cap_micro_usd(cap: Decimal) -> int:
        return int((cap * _MICRO_USD).to_integral_value(rounding=ROUND_HALF_UP))

    def _org_month_calls(self, org_id: str, now: datetime) -> int:
        start = start_of_utc_month(now)
        end = next_utc_month(now)
        with self._session_factory() as session:
            total = session.execute(
                select(func.count(UsageLedger.id)).where(
                    UsageLedger.actor_key == f"org:{org_id}",
                    UsageLedger.occurred_at >= start,
                    UsageLedger.occurred_at < end,
                )
            ).scalar_one()
        return int(total)

    def _platform_payload(self, org_id: str, now: datetime) -> dict[str, Any]:
        policy = PlatformQuotaPolicy.from_settings(self._settings)
        status = self._budget.platform_status(now=now)
        return {
            "enabled": bool(self._settings.platform_llm_enabled),
            "provider": self._settings.platform_llm_provider,
            "model": self._settings.platform_llm_model,
            "allowance": {
                "daily_calls": policy.daily_calls,
                "daily_tokens": policy.daily_tokens,
                "per_org_monthly": policy.per_org_monthly,
                "per_guest_daily": policy.per_guest_daily,
                "rpm": policy.rpm,
                "max_inflight": policy.max_inflight,
                "max_output_tokens": policy.max_output_tokens,
            },
            "today": {
                "date": status.quota_date.isoformat(),
                "calls_used": status.calls_used,
                "calls_reserved": status.calls_reserved,
                "tokens_used": status.tokens_used,
                "tokens_reserved": status.tokens_reserved,
                "pending": status.pending,
            },
            "org_month": {
                "month": now.astimezone(UTC).strftime("%Y-%m"),
                "calls_used": self._org_month_calls(org_id, now),
            },
        }

    # ------------------------------------------------------------- updating

    def put_settings(self, org_id: str, payload: AISettingsInput) -> dict[str, Any]:
        """Replace the org's active configuration and optional fallback."""
        target = self._resolve_target(
            mode=payload.mode,
            provider=payload.provider,
            model=payload.model,
            base_url=payload.base_url,
            is_fallback=False,
        )
        fallback_target: _ValidatedTarget | None = None
        if payload.fallback is not None:
            fb = payload.fallback
            fb_mode = fb.mode
            if fb_mode is None:
                fb_provider = _clean(fb.provider)
                fb_mode = "local" if (fb_provider or "").lower() == "ollama" else "api"
            fallback_target = self._resolve_target(
                mode=fb_mode,
                provider=fb.provider,
                model=fb.model,
                base_url=fb.base_url,
                is_fallback=True,
            )

        with session_scope(self._session_factory) as session:
            if session.get(Org, org_id) is None:
                raise InvalidSettingsError(
                    f"organisation {org_id!r} does not exist",
                    details={"org_id": org_id},
                )
            session.execute(select(Org.id).where(Org.id == org_id).with_for_update())
            rows = list(
                session.scalars(select(ProviderConfig).where(ProviderConfig.org_id == org_id))
            )
            existing_active = next((row for row in rows if not row.is_fallback), None)
            existing_fallback = next((row for row in rows if row.is_fallback), None)

            if payload.monthly_cap_usd is not None:
                cap = self._validate_cap(payload.monthly_cap_usd)
            elif existing_active is not None:
                cap = self._row_cap(existing_active)
            else:
                cap = self._default_cap()

            key_enc, key_hint, key_changed = self._apply_key(
                target, payload.api_key, existing_active
            )
            same_active = (
                existing_active is not None
                and existing_active.mode == target.mode
                and existing_active.provider == target.provider
                and existing_active.model_id == target.model
                and existing_active.base_url == target.base_url
                and not key_changed
            )
            smoke_status = existing_active.smoke_status if same_active and existing_active else None
            smoke_result = (
                existing_active.smoke_result_json if same_active and existing_active else None
            )

            fb_key_enc: str | None = None
            fb_key_hint: str | None = None
            fb_smoke_status: str | None = None
            fb_smoke_result: dict[str, Any] | None = None
            if fallback_target is not None and payload.fallback is not None:
                fb_key_enc, fb_key_hint, fb_key_changed = self._apply_key(
                    fallback_target, payload.fallback.api_key, existing_fallback
                )
                same_fallback = (
                    existing_fallback is not None
                    and existing_fallback.mode == fallback_target.mode
                    and existing_fallback.provider == fallback_target.provider
                    and existing_fallback.model_id == fallback_target.model
                    and existing_fallback.base_url == fallback_target.base_url
                    and not fb_key_changed
                )
                if same_fallback and existing_fallback is not None:
                    fb_smoke_status = existing_fallback.smoke_status
                    fb_smoke_result = existing_fallback.smoke_result_json

            for row in rows:
                session.delete(row)
            session.flush()

            now = utcnow()
            session.add(
                ProviderConfig(
                    id=str(uuid.uuid4()),
                    org_id=org_id,
                    mode=target.mode,
                    provider=target.provider,
                    model_id=target.model,
                    base_url=target.base_url,
                    api_key_enc=key_enc,
                    key_hint=key_hint,
                    is_fallback=False,
                    monthly_cap_usd=cap,
                    tier=target.tier,
                    smoke_status=smoke_status,
                    smoke_result_json=smoke_result,
                    created_at=now,
                    updated_at=now,
                )
            )
            if fallback_target is not None:
                session.add(
                    ProviderConfig(
                        id=str(uuid.uuid4()),
                        org_id=org_id,
                        mode=fallback_target.mode,
                        provider=fallback_target.provider,
                        model_id=fallback_target.model,
                        base_url=fallback_target.base_url,
                        api_key_enc=fb_key_enc,
                        key_hint=fb_key_hint,
                        is_fallback=True,
                        monthly_cap_usd=cap,
                        tier=fallback_target.tier,
                        smoke_status=fb_smoke_status,
                        smoke_result_json=fb_smoke_result,
                        created_at=now,
                        updated_at=now,
                    )
                )
        return self.get_settings(org_id)

    def delete_key(self, org_id: str) -> dict[str, Any]:
        """Forget every stored provider key for the organisation."""
        with session_scope(self._session_factory) as session:
            rows = list(
                session.scalars(select(ProviderConfig).where(ProviderConfig.org_id == org_id))
            )
            now = utcnow()
            for row in rows:
                row.api_key_enc = None
                row.key_hint = None
                if not row.is_fallback:
                    row.smoke_status = None
                    row.smoke_result_json = None
                row.updated_at = now
        return self.get_settings(org_id)

    def _validate_cap(self, value: float) -> Decimal:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise InvalidSettingsError(
                "monthly_cap_usd must be a number",
                details={"monthly_cap_usd": str(value)},
            ) from None
        if not math.isfinite(number) or number < 0:
            raise InvalidSettingsError(
                "monthly_cap_usd must be zero or a positive finite number (0 = no cap)",
                details={"monthly_cap_usd": number},
            )
        cap = _cap_quantum(Decimal(str(number)))
        if cap > MAX_MONTHLY_CAP_USD:
            raise InvalidSettingsError(
                f"monthly_cap_usd must not exceed {MAX_MONTHLY_CAP_USD}",
                details={"monthly_cap_usd": number},
            )
        return cap

    def _apply_key(
        self,
        target: _ValidatedTarget,
        new_api_key: str | None,
        existing: ProviderConfig | None,
    ) -> tuple[str | None, str | None, bool]:
        cleaned = _clean(new_api_key)
        if target.mode != "api":
            had_key = existing is not None and existing.api_key_enc is not None
            return None, None, had_key
        if cleaned is not None:
            try:
                key_enc, hint = encrypt_with_hint(cleaned, self._settings.secret_key)
            except CryptoError as exc:
                raise InvalidSettingsError(
                    "provider keys cannot be encrypted with the current master key",
                    details={"reason": exc.code},
                ) from None
            register_secret(cleaned)
            return key_enc, hint, True
        if existing is not None and existing.provider == target.provider:
            return existing.api_key_enc, existing.key_hint, False
        had_key = existing is not None and existing.api_key_enc is not None
        return None, None, had_key

    # ------------------------------------------------------------ validation

    def _registry_entry_for(self, provider: str, model: str) -> ModelEntry | None:
        for entry in self._registry:
            if entry.provider != provider:
                continue
            if entry.id == model:
                return entry
            if provider == "ollama" and entry.ollama_tag == model:
                return entry
            if provider != "ollama" and entry.api_model_id == model:
                return entry
        return None

    def _resolve_target(
        self,
        *,
        mode: str | None,
        provider: str | None,
        model: str | None,
        base_url: str | None,
        is_fallback: bool,
    ) -> _ValidatedTarget:
        mode_value = _clean(mode)
        if mode_value is None:
            raise InvalidSettingsError("mode is required (api, local or engine_only)")
        mode_value = mode_value.lower()
        if mode_value not in MODES:
            raise InvalidSettingsError(
                f"unsupported mode {mode_value!r}",
                details={"mode": mode_value, "allowed": list(MODES)},
            )
        if is_fallback and mode_value == "engine_only":
            raise InvalidSettingsError("a fallback provider cannot use engine_only mode")
        if mode_value == "engine_only":
            return _ValidatedTarget("engine_only", None, None, None, None)

        provider_value = _clean(provider)
        provider_value = provider_value.lower() if provider_value is not None else None
        model_value = _clean(model)
        base_value = _clean(base_url)
        edition = self._settings.edition

        if mode_value == "local":
            if edition != "self_host":
                raise LocalModeUnavailableError(
                    "Local models are only available in self-host mode.",
                    details={"edition": edition},
                )
            if provider_value is None:
                provider_value = "ollama"
            if provider_value != "ollama":
                raise InvalidSettingsError(
                    "local mode requires the 'ollama' provider",
                    details={"provider": provider_value, "allowed": ["ollama"]},
                )
            if model_value is None:
                raise InvalidSettingsError("model is required for local mode")
            candidate_url = base_value or self._settings.ollama_base_url
            try:
                validated_url = validate_ollama_base_url(
                    candidate_url,
                    edition=edition,
                    allowed_hosts=self._settings.ollama_allowed_hosts_list,
                    resolver=self._resolver,
                )
            except SSRFError as exc:
                raise InvalidBaseUrlError(
                    f"Invalid Ollama base URL: {exc}",
                    details={"reason": exc.reason},
                ) from None
            entry = self._registry_entry_for("ollama", model_value)
            if entry is not None:
                self._reject_retired(entry)
                return _ValidatedTarget("local", "ollama", entry.id, validated_url, entry.tier)
            return _ValidatedTarget("local", "ollama", model_value, validated_url, "unverified")

        # mode == "api"
        if provider_value not in API_PROVIDERS:
            raise InvalidSettingsError(
                "api mode requires provider 'groq' or 'openai_compat'",
                details={"provider": provider_value, "allowed": list(API_PROVIDERS)},
            )
        if model_value is None:
            raise InvalidSettingsError("model is required for api mode")
        if provider_value == "groq":
            if base_value is not None:
                raise InvalidSettingsError("Groq uses a fixed base URL; do not set base_url")
            entry = self._registry_entry_for("groq", model_value)
            if entry is None:
                raise UnsupportedModelError(
                    f"model {model_value!r} is not available on Groq",
                    details={"provider": "groq", "model": model_value},
                )
            self._reject_retired(entry)
            return _ValidatedTarget("api", "groq", entry.id, None, entry.tier)

        # provider == "openai_compat"
        if edition != "self_host":
            raise LocalModeUnavailableError(
                "Custom OpenAI-compatible gateways are only available in self-host mode.",
                details={"edition": edition},
            )
        if base_value is None:
            raise InvalidSettingsError("base_url is required for provider 'openai_compat'")
        try:
            validated_url = validate_openai_compat_base_url(
                base_value,
                edition=edition,
                allowlist=self._settings.openai_compat_allowlist_list,
                resolver=self._resolver,
            )
        except SSRFError as exc:
            raise InvalidBaseUrlError(
                f"Invalid OpenAI-compatible base URL: {exc}",
                details={"reason": exc.reason},
            ) from None
        entry = self._registry_entry_for("openai_compat", model_value)
        if entry is not None:
            self._reject_retired(entry)
            return _ValidatedTarget("api", "openai_compat", entry.id, validated_url, entry.tier)
        return _ValidatedTarget("api", "openai_compat", model_value, validated_url, "unverified")

    @staticmethod
    def _reject_retired(entry: ModelEntry) -> None:
        if entry.status == "retired":
            replacement = entry.replacement_id or "another model"
            raise ModelUnavailableError(
                f"model {entry.id!r} is retired; use {replacement}",
                details={
                    "model": entry.id,
                    "replacement_id": entry.replacement_id,
                },
            )

    # ------------------------------------------------------ connection test

    async def test_connection(
        self, org_id: str, override: AITestInput | None = None
    ) -> dict[str, Any]:
        """Make one minimal live call and report success or a stable error."""
        with self._session_factory() as session:
            stored = session.scalar(
                select(ProviderConfig).where(
                    ProviderConfig.org_id == org_id,
                    ProviderConfig.is_fallback.is_(False),
                )
            )
            stored_mode = stored.mode if stored is not None else None
            stored_provider = stored.provider if stored is not None else None
            stored_model = stored.model_id if stored is not None else None
            stored_base_url = stored.base_url if stored is not None else None
            stored_key_enc = stored.api_key_enc if stored is not None else None

        override_provider = _clean(override.provider) if override is not None else None
        override_mode = _clean(override.mode) if override is not None else None
        provider_raw = override_provider or stored_provider
        same_provider = stored_provider is not None and (
            override_provider is None or stored_provider.lower() == override_provider.lower()
        )
        model_raw = (_clean(override.model) if override is not None else None) or (
            stored_model if same_provider else None
        )
        base_url_raw = (_clean(override.base_url) if override is not None else None) or (
            stored_base_url if same_provider else None
        )
        mode_raw: str | None
        if override_mode is not None:
            mode_raw = override_mode
        elif (
            stored is not None
            and stored_mode != "engine_only"
            and (
                override_provider is None
                or (stored_provider or "").lower() == override_provider.lower()
            )
        ):
            mode_raw = stored_mode
        else:
            provider_hint = (provider_raw or "").strip().lower()
            mode_raw = "local" if provider_hint == "ollama" else ("api" if provider_hint else None)

        if mode_raw is None or mode_raw.strip().lower() == "engine_only":
            raise ProviderTestError(
                "no_model_configured",
                "No AI model is configured; set a provider and model before testing.",
                details={"org_id": org_id},
            )

        target = self._resolve_target(
            mode=mode_raw,
            provider=provider_raw,
            model=model_raw,
            base_url=base_url_raw,
            is_fallback=False,
        )
        assert target.provider is not None and target.model is not None

        provided_key = None
        if override is not None:
            provided_key = _clean(override.api_key)
        api_key: str | None = None
        if target.mode == "api":
            if provided_key is not None:
                api_key = provided_key
            elif stored_provider == target.provider and stored_key_enc is not None:
                try:
                    api_key = decrypt_secret(stored_key_enc, self._settings.secret_key)
                except CryptoError as exc:
                    raise KeyUnreadableError(
                        "The stored API key cannot be decrypted; re-enter it.",
                        details={"reason": exc.code},
                    ) from None
            if target.provider == "groq" and not api_key:
                raise ProviderTestError(
                    "api_key_missing",
                    "No API key is stored for Groq; save a key before testing.",
                    details={"provider": "groq", "model": target.model},
                )

        adapter_target = AdapterTarget(
            provider=target.provider,
            model=target.model,
            base_url=target.base_url,
            api_key=api_key,
        )
        if api_key:
            register_secret(api_key)
        rendered = render_prompt(
            "connection_test",
            {"schema": json.dumps(_CONNECTION_TEST_SCHEMA, separators=(",", ":"), sort_keys=True)},
        )
        request = LLMRequest(
            model=target.model,
            messages=[
                ChatMessage(role="system", content=rendered.text),
                ChatMessage(role="user", content='Reply with {"ok": true}.'),
            ],
            json_schema=_CONNECTION_TEST_SCHEMA,
            max_output_tokens=64,
            temperature=0.0,
            schema_name="connection_test",
        )

        adapter: LLMProvider | None = None
        started = time.perf_counter()
        try:
            adapter = self._build_adapter(adapter_target)
            response = await adapter.complete(request)
        except LLMError as exc:
            raise self._provider_error(exc, target.provider, target.model) from None
        finally:
            if adapter is not None:
                await self._close_adapter(adapter)
        latency_ms = response.latency_ms or int((time.perf_counter() - started) * 1000)
        return {
            "ok": True,
            "provider": target.provider,
            "model": target.model,
            "latency_ms": latency_ms,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "finish_reason": response.finish_reason,
            "checked_at": utcnow().isoformat(),
        }

    # ------------------------------------------------------ smoke test

    async def run_smoke(self, org_id: str) -> dict[str, Any]:
        """Run the 10-case smoke check and store a ``model_checks`` row."""
        with self._session_factory() as session:
            stored = session.scalar(
                select(ProviderConfig).where(
                    ProviderConfig.org_id == org_id,
                    ProviderConfig.is_fallback.is_(False),
                )
            )
            stored_mode = stored.mode if stored is not None else None
            stored_provider = stored.provider if stored is not None else None
            stored_model = stored.model_id if stored is not None else None
            stored_base_url = stored.base_url if stored is not None else None
            stored_key_enc = stored.api_key_enc if stored is not None else None

        if stored is None or stored.mode == "engine_only" or stored.provider is None:
            raise InvalidSettingsError(
                "No AI model is configured; set a provider and model before running "
                "the smoke test.",
                details={"org_id": org_id},
            )
        target = self._resolve_target(
            mode=stored_mode,
            provider=stored_provider,
            model=stored_model,
            base_url=stored_base_url,
            is_fallback=False,
        )
        assert target.provider is not None and target.model is not None

        api_key: str | None = None
        if target.mode == "api":
            if stored_key_enc is not None:
                try:
                    api_key = decrypt_secret(stored_key_enc, self._settings.secret_key)
                except CryptoError as exc:
                    raise KeyUnreadableError(
                        "The stored API key cannot be decrypted; re-enter it.",
                        details={"reason": exc.code},
                    ) from None
            if target.provider == "groq" and not api_key:
                raise ProviderTestError(
                    "api_key_missing",
                    "No API key is stored for Groq; save a key before running the smoke test.",
                    details={"provider": "groq", "model": target.model},
                )

        adapter_target = AdapterTarget(
            provider=target.provider,
            model=target.model,
            base_url=target.base_url,
            api_key=api_key,
        )
        if api_key:
            register_secret(api_key)
        adapter: LLMProvider | None = None
        report: smoke_runner.SmokeReport | None = None
        started = time.perf_counter()
        try:
            adapter = self._build_adapter(adapter_target)
            report = await smoke_runner.run_smoke(
                adapter,
                model=target.model,
                provider_name=target.provider or "",
                max_output_tokens=1200,
                timeout_s=60.0 if target.provider == "ollama" else 30.0,
            )
        finally:
            if adapter is not None:
                await self._close_adapter(adapter)
        assert report is not None
        mapping = report.to_mapping(org_id=org_id)
        check_id = str(uuid.uuid4())
        with self._session_factory() as session:
            session.add(
                ModelCheck(
                    id=check_id,
                    org_id=org_id,
                    provider=target.provider or "unknown",
                    model_id=target.model,
                    kind="smoke",
                    gold_set_version=mapping["gold_set_version"],
                    passed=report.passed,
                    result_json=mapping,
                    created_at=utcnow(),
                )
            )
            row = session.scalar(
                select(ProviderConfig).where(
                    ProviderConfig.org_id == org_id,
                    ProviderConfig.is_fallback.is_(False),
                )
            )
            if row is not None:
                row.smoke_status = "passed" if report.passed else "failed"
                row.smoke_result_json = mapping
                row.updated_at = utcnow()
            session.commit()
        mapping["model_check_id"] = check_id
        mapping["smoke_status"] = "passed" if report.passed else "failed"
        mapping["duration_ms"] = int((time.perf_counter() - started) * 1000)
        return mapping

    def _build_adapter(self, target: AdapterTarget) -> LLMProvider:
        return build_adapter(
            target,
            settings=self._settings,
            registry=self._registry,
            adapter_factory=self._adapter_factory,
            resolver=self._resolver,
        )

    @staticmethod
    async def _close_adapter(adapter: LLMProvider) -> None:
        close = getattr(adapter, "aclose", None)
        if close is None:
            return
        outcome = close()
        if inspect.isawaitable(outcome):
            await outcome

    @staticmethod
    def _provider_error(exc: LLMError, provider: str, model: str) -> ProviderTestError:
        message = redact_text(exc.message) or f"provider connection test failed ({exc.code})"
        return ProviderTestError(
            exc.code,
            message,
            details={
                "provider": provider,
                "model": model,
                "retryable": exc.retryable,
                "retry_after_s": exc.retry_after_s,
                "daily_quota": exc.daily_quota,
            },
        )

    # ---------------------------------------------------------------- models

    async def list_models(self) -> dict[str, Any]:
        """Registry entries with tiers plus self-host local discovery results."""
        models = [self._model_entry_payload(entry) for entry in self._registry]
        if self._settings.edition != "self_host":
            local: dict[str, Any] = {"enabled": False, "reason": "hosted"}
        elif self._local_probe is not None:
            local = await self._local_probe()
        else:
            local = await self._probe_ollama()
        return {"models": models, "local": local}

    @staticmethod
    def _gate_payload(entry: ModelEntry) -> dict[str, Any] | None:
        gate = entry.gate_result
        if gate is None:
            return None
        return {
            "gold_set_version": gate.gold_set_version,
            "schema_valid": gate.schema_valid,
            "accuracy": gate.accuracy,
            "abstain": gate.abstain,
            "citation": gate.citation,
            "median_latency_ms": gate.median_latency_ms,
            "cost_per_100": gate.cost_per_100,
        }

    def _model_entry_payload(self, entry: ModelEntry) -> dict[str, Any]:
        floor = entry.floor_check()
        return {
            "id": entry.id,
            "display_name": entry.display_name,
            "provider": entry.provider,
            "api_model_id": entry.api_model_id,
            "ollama_tag": entry.ollama_tag,
            "params_total_b": entry.params_total_b,
            "params_active_b": entry.params_active_b,
            "context_tokens": entry.context_tokens,
            "tool_calling": entry.tool_calling,
            "structured_output": entry.structured_output,
            "licence": entry.licence,
            "licence_commercial_use": entry.licence_commercial_use,
            "price_in_usd_per_mtok": entry.price_in_usd_per_mtok,
            "price_out_usd_per_mtok": entry.price_out_usd_per_mtok,
            "download_gb": entry.download_gb,
            "hardware_note": entry.hardware_note,
            "tier": entry.tier,
            "verified_on": entry.verified_on,
            "gate_result": self._gate_payload(entry),
            "status": entry.status,
            "replacement_id": entry.replacement_id,
            "floor_ok": floor.ok,
            "floor_failures": list(floor.failures),
        }

    async def _probe_ollama(self) -> dict[str, Any]:
        base_url = self._settings.ollama_base_url
        adapter: OllamaAdapter | None = None
        try:
            adapter = OllamaAdapter(
                base_url,
                edition=self._settings.edition,
                allowed_hosts=self._settings.ollama_allowed_hosts_list,
                registry=self._registry,
                resolver=self._resolver,
            )
            names = await adapter.list_models()
            models: list[dict[str, Any]] = []
            for name in names[:20]:
                info: OllamaModelInfo | None = None
                try:
                    info = await adapter.show_model(name)
                except LLMError:
                    info = None
                models.append(self._local_model_payload(name, info))
            return {
                "enabled": True,
                "available": True,
                "runtime": "ollama",
                "base_url": base_url,
                "models": models,
            }
        except LLMError as exc:
            return {
                "enabled": True,
                "available": False,
                "runtime": "ollama",
                "base_url": base_url,
                "models": [],
                "error": {"code": exc.code, "message": redact_text(exc.message)},
            }
        finally:
            if adapter is not None:
                await adapter.aclose()

    def _local_model_payload(self, name: str, info: OllamaModelInfo | None) -> dict[str, Any]:
        entry: ModelEntry | None = None
        for candidate in self._registry:
            if candidate.provider != "ollama":
                continue
            if candidate.id == name or candidate.ollama_tag == name:
                entry = candidate
                break
        if entry is not None:
            floor = entry.floor_check()
            tier = entry.tier
            registry_id: str | None = entry.id
            params_total: float | None = (
                info.parameters_total_b
                if info is not None and info.parameters_total_b is not None
                else entry.params_total_b
            )
            context_tokens: int | None = (
                info.context_tokens
                if info is not None and info.context_tokens is not None
                else entry.context_tokens
            )
            tool_calling: bool | None = (
                info.tool_calling
                if info is not None and info.tool_calling is not None
                else entry.tool_calling
            )
        else:
            caps = ModelCapabilities(
                params_total_b=info.parameters_total_b if info is not None else None,
                params_active_b=None,
                context_tokens=info.context_tokens if info is not None else None,
                tool_calling=bool(info.tool_calling) if info is not None else False,
                structured_output="json_schema",
                licence_commercial_use=True,
            )
            floor = check_floor(caps)
            tier = "unverified" if floor.ok else "not_supported"
            registry_id = None
            params_total = info.parameters_total_b if info is not None else None
            context_tokens = info.context_tokens if info is not None else None
            tool_calling = info.tool_calling if info is not None else None
        return {
            "name": name,
            "parameter_size": info.parameter_size if info is not None else None,
            "parameters_total_b": params_total,
            "context_tokens": context_tokens,
            "tool_calling": tool_calling,
            "family": info.family if info is not None else None,
            "registry_id": registry_id,
            "tier": tier,
            "floor_ok": floor.ok,
            "floor_failures": list(floor.failures),
        }
