"""Diagnosis orchestration service (plan 05 P4-04; doc 03 §2 A2, §8, §9).

Resolves how the organisation reaches a model, then runs each exception
through :mod:`taxrecon.agents.diagnosis`:

* **BYOK** — the organisation's stored ``provider_configs`` (primary +
  optional fallback) become the router's ``diagnosis`` route; the monthly
  cap from the stored config bounds spend (``0`` = no cap).
* **Platform** — an organisation with no key of its own on a hosted edition
  reaches the operator's platform key (``PLATFORM_LLM_ENABLED=true`` and
  ``PLATFORM_LLM_KEY``/``GROQ_API_KEY`` in the environment) under the
  per-organisation monthly allowance and the global daily quota (doc 03
  §8.1); the key is read from the environment, never stored.
* **Neither** — engine-only: diagnosis is unavailable and the endpoint says
  so (``reason='no_model_configured'``); the deterministic pre-pass still
  labels everything it can without a model call.

Deterministic verdicts are stored without any model call and never write an
``agent_runs`` row. Model verdicts (valid or parked) write one ``agent_runs``
row per diagnosis and a matching ``exception_events`` timeline entry.
"""

from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.agents.diagnosis import (
    AgentCallOutcome,
    DiagnosisOutcome,
    agent_run_kwargs,
    call_diagnosis_agent,
    make_call,
    render_diagnosis,
)
from taxrecon.agents.evidence import EvidenceError, build_evidence_pack
from taxrecon.agents.smoke import GOLD_CAUSE_TO_LABEL
from taxrecon.agents.traces import record_agent_run
from taxrecon.api.errors import ExceptionNotFoundError, InvalidSettingsError, KeyUnreadableError
from taxrecon.config import Settings, get_settings
from taxrecon.db.engine import create_session_factory, make_engine, session_scope
from taxrecon.db.models import ExceptionRow, Org, ProviderConfig, utcnow
from taxrecon.llm.base import LLMProvider
from taxrecon.llm.budget import BudgetStore, PlatformQuotaPolicy
from taxrecon.llm.crypto import CryptoError, decrypt_secret
from taxrecon.llm.redact import register_secret
from taxrecon.llm.registry import ModelRegistry, get_registry
from taxrecon.llm.router import BillingMode, Caller, LLMRouter, Route, RouteTarget
from taxrecon.llm.ssrf import HostResolver
from taxrecon.rules.decision import compute_exception_decision
from taxrecon.rules.diagnosis_prepass import (
    PrepassDecision,
    PrepassError,
    prepass_for_exception,
)
from taxrecon.services.ai_settings import AdapterFactory, AdapterTarget, build_adapter
from taxrecon.services.exceptions import _snapshot, record_event
from taxrecon.services.snapshots import DEFAULT_ORG_ID, DEFAULT_ORG_NAME, DEFAULT_ORG_SLUG

logger = logging.getLogger(__name__)

__all__ = ["DiagnosisService"]

MAX_BATCH = 10
PLATFORM_KEY_ENV_NAMES = ("PLATFORM_LLM_KEY", "GROQ_API_KEY")


@dataclass(slots=True)
class _ResolvedRoute:
    billing_mode: BillingMode
    router: LLMRouter
    caller: Caller
    model: str
    provider_name: str
    monthly_cap_micro_usd: int
    providers: list[LLMProvider]


def _cap_to_micro_usd(value: Decimal | int | float | None) -> int:
    if value is None:
        return 0
    dollars = Decimal(str(value))
    if dollars <= 0:
        return 0
    return int(dollars * Decimal(1_000_000))


def _platform_key() -> str | None:
    for name in PLATFORM_KEY_ENV_NAMES:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return None


class DiagnosisService:
    """Runs the diagnosis pipeline for one organisation's exceptions."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] | None = None,
        settings: Settings | None = None,
        *,
        registry: ModelRegistry | None = None,
        adapter_factory: AdapterFactory | None = None,
        resolver: HostResolver | None = None,
    ) -> None:
        if session_factory is None:
            resolved = settings or get_settings()
            engine = make_engine(resolved.database_url, data_dir=resolved.data_dir)
            session_factory = create_session_factory(engine)
        self._session_factory = session_factory
        self._settings = settings or get_settings()
        self._registry = registry or get_registry()
        self._adapter_factory = adapter_factory
        self._resolver = resolver
        self._budget = BudgetStore(
            self._session_factory,
            policy=PlatformQuotaPolicy.from_settings(self._settings),
        )

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def session_factory(self) -> sessionmaker[Session]:
        return self._session_factory

    def ensure_default_org(self) -> str:
        """Return the single local workspace used until accounts arrive in P6a."""
        from sqlalchemy.exc import IntegrityError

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

    # ------------------------------------------------------------------ route

    def _adapter(self, target: AdapterTarget) -> LLMProvider:
        return build_adapter(
            target,
            settings=self._settings,
            registry=self._registry,
            adapter_factory=self._adapter_factory,
            resolver=self._resolver,
        )

    def _stored_target(
        self, session: Session, org_id: str, *, is_fallback: bool
    ) -> tuple[ProviderConfig | None, AdapterTarget | None, list[LLMProvider]]:
        row = session.scalar(
            select(ProviderConfig).where(
                ProviderConfig.org_id == org_id,
                ProviderConfig.is_fallback.is_(is_fallback),
            )
        )
        if row is None or row.mode not in ("api", "local"):
            return row, None, []
        if not row.provider or not row.model_id:
            if is_fallback:
                logger.warning("fallback provider config for org %s is incomplete; ignored", org_id)
                return row, None, []
            raise InvalidSettingsError(
                "No AI model is configured; set a provider and model before diagnosing.",
                details={"org_id": org_id},
            )
        api_key: str | None = None
        if row.mode == "api":
            if row.api_key_enc:
                try:
                    api_key = decrypt_secret(row.api_key_enc, self._settings.secret_key)
                except CryptoError as exc:
                    if is_fallback:
                        logger.warning(
                            "fallback key for org %s cannot be decrypted (%s); ignored",
                            org_id,
                            exc.code,
                        )
                        return row, None, []
                    raise KeyUnreadableError(
                        "The stored API key cannot be decrypted; re-enter it.",
                        details={"reason": exc.code},
                    ) from None
            elif row.provider == "groq":
                if is_fallback:
                    return row, None, []
                raise InvalidSettingsError(
                    "No API key is stored for Groq; save a key before diagnosing.",
                    details={"provider": "groq", "model": row.model_id},
                )
        if api_key:
            register_secret(api_key)
        target = AdapterTarget(
            provider=row.provider,
            model=row.model_id,
            base_url=row.base_url,
            api_key=api_key,
        )
        adapters = [self._adapter(target)]
        return row, target, adapters

    def _resolve_route(self, session: Session, org_id: str) -> _ResolvedRoute | None:
        """BYOK route from the stored config, else the platform route, else None."""
        primary, target, adapters = self._stored_target(session, org_id, is_fallback=False)
        if target is not None and primary is not None:
            route_fallback = None
            try:
                _fallback, fallback_target, fallback_adapters = self._stored_target(
                    session, org_id, is_fallback=True
                )
            except Exception as exc:
                # The fallback is best-effort (doc 03 §2 A2): a fallback that is
                # unreadable or cannot be built is skipped, never fatal to the
                # organisation's own key working.
                logger.warning(
                    "fallback provider config for org %s could not be built (%s); ignored",
                    org_id,
                    exc,
                )
                fallback_target, fallback_adapters = None, []
            adapters.extend(fallback_adapters)
            if fallback_target is not None and fallback_adapters:
                route_fallback = RouteTarget(
                    provider=fallback_adapters[0],
                    model=fallback_target.model,
                    model_id=fallback_target.model,
                )
            router = LLMRouter(
                budget=self._budget,
                routes={
                    "diagnosis": Route(
                        primary=RouteTarget(
                            provider=adapters[0], model=target.model, model_id=target.model
                        ),
                        fallback=route_fallback,
                    )
                },
                registry=self._registry,
            )
            return _ResolvedRoute(
                billing_mode="byok",
                router=router,
                caller=Caller(org_id=org_id),
                model=target.model,
                provider_name=target.provider,
                monthly_cap_micro_usd=_cap_to_micro_usd(primary.monthly_cap_usd),
                providers=adapters,
            )

        # No key of its own: the platform route (doc 03 §8.1), when enabled.
        if not self._settings.platform_llm_enabled:
            return None
        key = _platform_key()
        provider = (self._settings.platform_llm_provider or "").strip().lower()
        if provider != "groq":
            logger.warning(
                "platform AI is enabled but provider %r is not supported; engine-only", provider
            )
            return None
        if not key:
            logger.warning(
                "platform AI is enabled but no PLATFORM_LLM_KEY/GROQ_API_KEY is set; engine-only"
            )
            return None
        register_secret(key)
        target = AdapterTarget(
            provider="groq",
            model=self._settings.platform_llm_model,
            base_url=None,
            api_key=key,
        )
        adapter = self._adapter(target)
        router = LLMRouter(
            budget=self._budget,
            platform_route=RouteTarget(
                provider=adapter,
                model=target.model,
                model_id=target.model,
            ),
            platform_enabled=True,
            registry=self._registry,
        )
        return _ResolvedRoute(
            billing_mode="platform",
            router=router,
            caller=Caller(org_id=org_id),
            model=target.model,
            provider_name="groq",
            monthly_cap_micro_usd=0,
            providers=[adapter],
        )

    # ------------------------------------------------------------- pipeline

    async def close(self, route: _ResolvedRoute | None) -> None:
        for provider in route.providers if route else []:
            close = getattr(provider, "aclose", None)
            if close is None:
                continue
            try:
                outcome = close()
                if hasattr(outcome, "__await__"):
                    await outcome
            except Exception:
                logger.warning("failed to close provider %r", getattr(provider, "name", "?"))

    def known_ids(self, session: Session, org_id: str, exception_ids: list[str]) -> None:
        rows = list(
            session.scalars(
                select(ExceptionRow).where(
                    ExceptionRow.org_id == org_id,
                    ExceptionRow.id.in_(exception_ids),
                )
            )
        )
        found = {row.id for row in rows}
        missing = [exception_id for exception_id in exception_ids if exception_id not in found]
        if missing:
            raise ExceptionNotFoundError(
                "Some exception ids do not exist in this organisation.",
                details={"exception_ids": missing},
            )

    async def diagnose_many(self, org_id: str, exception_ids: list[str]) -> list[DiagnosisOutcome]:
        """Diagnose a batch of exceptions (sequentially, one model call at a time)."""
        ids = list(dict.fromkeys(str(item).strip() for item in exception_ids if str(item).strip()))
        if not ids:
            return []
        with self._session_factory() as session:
            self.known_ids(session, org_id, ids)
            resolved = self._resolve_route(session, org_id)
        try:
            outcomes: list[DiagnosisOutcome] = []
            for exception_id in ids:
                outcomes.append(await self._diagnose_one(org_id, exception_id, resolved))
            return outcomes
        finally:
            await self.close(resolved)

    async def _diagnose_one(
        self,
        org_id: str,
        exception_id: str,
        resolved: _ResolvedRoute | None,
    ) -> DiagnosisOutcome:
        with self._session_factory() as session:
            row = session.scalar(
                select(ExceptionRow).where(
                    ExceptionRow.org_id == org_id,
                    ExceptionRow.id == exception_id,
                )
            )
            if row is None:
                raise ExceptionNotFoundError(
                    f"exception {exception_id!r} does not exist for this organisation",
                    details={"exception_id": exception_id},
                )
            if row.status == "closed":
                return DiagnosisOutcome(
                    exception_id=row.id,
                    status="closed",
                    reason="exception_closed",
                )
            if row.diagnosis_status == "diagnosed" and row.label_source == "human":
                return DiagnosisOutcome(
                    exception_id=row.id,
                    status="diagnosed",
                    source="human",
                    label=row.diagnosis_label,
                    confidence=row.diagnosis_confidence,
                    cited_evidence_ids=list(row.evidence_ids_json or []) or None,
                    reason="human_override",
                )
            period = row.last_seen_period
            try:
                prepass = prepass_for_exception(session, org_id, exception_id)
            except PrepassError as exc:
                if exc.code == "exception_not_found":
                    raise ExceptionNotFoundError(
                        str(exc), details={"exception_id": exception_id}
                    ) from None
                raise
            if prepass.diagnosed:
                return self._persist_deterministic(session, org_id, row, prepass)
            if resolved is None:
                return DiagnosisOutcome(
                    exception_id=row.id,
                    status="not_requested",
                    reason="no_model_configured",
                )
            # Build the evidence pack now; the model call happens after the
            # session closes so no transaction spans the network round-trip.
            try:
                pack = build_evidence_pack(session, org_id, exception_id)
            except EvidenceError as exc:
                if exc.code == "exception_not_found":
                    raise ExceptionNotFoundError(
                        "exception not found", details={"exception_id": exception_id}
                    ) from None
                raise
            rendered = render_diagnosis(pack, period=period)
            pack_meta = (pack.elements, pack.truncated, list(pack.evidence_ids))

        agent_run_id = str(uuid.uuid4())
        call = make_call(
            rendered,
            model=resolved.model,
            billing_mode=resolved.billing_mode,
            caller=resolved.caller,
            agent_run_id=agent_run_id,
            monthly_cap_micro_usd=resolved.monthly_cap_micro_usd,
            max_output_tokens=1200,
            timeout_s=30.0,
        )
        outcome = await call_diagnosis_agent(resolved.router, call, evidence_ids=list(pack_meta[2]))
        return self._persist_agent_verdict(
            org_id,
            exception_id,
            outcome,
            agent_run_id=agent_run_id,
            provider_name=resolved.provider_name,
            model_id=resolved.model,
            rendered=rendered,
            pack_meta=pack_meta,
        )

    # ---------------------------------------------------------- persistence

    def _apply_decision(self, session: Session, row: ExceptionRow) -> dict[str, Any]:
        """Compute and persist the decision card for one exception."""
        decision = compute_exception_decision(session, row)
        row.recommended_action = decision.recommended_action
        row.decision_notes_json = decision.notes_payload()
        row.interest_exposure_paise = decision.interest_exposure_paise
        row.deadlines_json = decision.deadlines
        return decision.to_card()

    def _persist_deterministic(
        self,
        session: Session,
        org_id: str,
        row: ExceptionRow,
        prepass: PrepassDecision,
    ) -> DiagnosisOutcome:
        # Store the doc 03 §9.1 taxonomy label (the same vocabulary the agent
        # path writes and the auto-close writes), mapped from the engine's
        # gold-cause verdict via the frozen gold mapping.
        label = GOLD_CAUSE_TO_LABEL.get(prepass.cause or "", prepass.cause)
        before = _snapshot(row)
        row.diagnosis_status = "diagnosed"
        row.diagnosis_label = label
        row.diagnosis_confidence = prepass.confidence
        row.label_source = "deterministic"
        row.evidence_ids_json = None
        row.updated_at = utcnow()
        decision_card = self._apply_decision(session, row)
        record_event(
            session,
            org_id,
            row.id,
            "diagnosed",
            before=before,
            after=_snapshot(row),
            actor_type="system",
            actor_id="diagnosis_prepass",
        )
        session.commit()
        return DiagnosisOutcome(
            exception_id=row.id,
            status="diagnosed",
            source="deterministic",
            label=label,
            confidence=prepass.confidence,
            decision=decision_card,
        )

    def _persist_agent_verdict(
        self,
        org_id: str,
        exception_id: str,
        outcome: AgentCallOutcome,
        *,
        agent_run_id: str,
        provider_name: str,
        model_id: str,
        rendered: Any,
        pack_meta: tuple[int, bool, list[str]],
    ) -> DiagnosisOutcome:
        elements, truncated, _ids = pack_meta
        with self._session_factory() as session:
            row = session.scalar(
                select(ExceptionRow).where(
                    ExceptionRow.org_id == org_id,
                    ExceptionRow.id == exception_id,
                )
            )
            if row is None:  # pragma: no cover - the row cannot vanish mid-request
                raise ExceptionNotFoundError(
                    "exception disappeared during diagnosis",
                    details={"exception_id": exception_id},
                )
            before = _snapshot(row)
            output = outcome.output
            if outcome.status in ("ok", "repaired") and output is not None:
                row.diagnosis_status = "diagnosed"
                row.diagnosis_label = output.label
                row.diagnosis_confidence = output.confidence
                row.label_source = "agent"
                row.evidence_ids_json = list(outcome.cited_evidence_ids)
                event = "diagnosed"
                after = dict(
                    _snapshot(row),
                    agent_run_id=agent_run_id,
                    repaired=outcome.status == "repaired",
                    citations_stripped=outcome.citations_stripped,
                )
                label: str | None = output.label
                confidence: float | None = output.confidence
                explanation: str | None = output.explanation
                valid_ids: list[str] = list(outcome.cited_evidence_ids)
                reason = None
            else:
                # Never a guessed label: the failure parks the exception and
                # records why; a previously stored label (agent/human) stays.
                row.diagnosis_status = "failed"
                event = "failed"
                after = dict(
                    _snapshot(row),
                    agent_run_id=agent_run_id,
                    notes=outcome.error_code,
                )
                label = None
                confidence = None
                explanation = None
                valid_ids = []
                reason = outcome.error_code
            row.updated_at = utcnow()
            decision_card = self._apply_decision(session, row)
            after = dict(after)
            after["recommended_action"] = row.recommended_action
            after["interest_exposure_paise"] = row.interest_exposure_paise
            record_agent_run(
                session,
                prompt=rendered,
                provider=provider_name,
                model_id=model_id,
                exception_id=exception_id,
                agent="diagnosis",
                raw_response=outcome.raw_response,
                run_id=agent_run_id,
                **agent_run_kwargs(outcome, org_id=org_id),
            )
            record_event(
                session,
                org_id,
                row.id,
                event,
                before=before,
                after=after,
                actor_type="agent",
                actor_id=agent_run_id,
            )
            session.commit()
        diagnosed = event == "diagnosed"
        return DiagnosisOutcome(
            exception_id=exception_id,
            status="diagnosed" if diagnosed else "failed",
            source="agent" if diagnosed else None,
            label=label,
            confidence=confidence,
            explanation=explanation,
            cited_evidence_ids=valid_ids or None,
            reason=reason,
            agent_run_id=agent_run_id,
            repaired=outcome.status == "repaired",
            citations_stripped=outcome.citations_stripped,
            evidence_elements=elements,
            evidence_truncated=truncated,
            decision=decision_card,
        )
