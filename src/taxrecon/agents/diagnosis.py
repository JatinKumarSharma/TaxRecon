"""Diagnosis agent orchestration (plan 05 P4-04; doc 03 §2 A2, §8, §9).

One exception goes through the pipeline in order:

1. the deterministic pre-pass (P4-03) — when the evidence proves a cause the
   verdict is stored without a model call and never writes an ``agent_runs``
   row;
2. otherwise (or when an existing diagnosis is being re-run) the exception
   goes to the model: the versioned prompt (P3-01) renders the deterministic
   evidence pack (P4-02), the model answers through the router (P2-05) under
   the organisation's configured provider (BYOK route built from the stored
   ``provider_configs``, or the platform route when the operator enables it),
   the output is re-validated locally, repaired once on a schema-fixable
   failure, and every cited evidence id is checked against the supplied pack
   (the diagnosis is rejected when none survive).

Persistence: a valid output stores the label on the exception row
(``label_source='agent'``), keeps only the valid evidence ids, writes an
append-only ``agent_runs`` trace row and a ``diagnosed`` event. Any failure
parks the exception as ``diagnosis_status='failed'`` with the error code in
the timeline notes — never a guessed label, and never a label overwritten
(a previously stored ``label_source='human'`` is authoritative and is not
replaced).

Callers (the exceptions API, a future demo seeder) pass the organisation's resolved
route (the :class:`LLMRouter`) and the agent never picks a provider itself.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from taxrecon.agents.evidence import EvidencePack
from taxrecon.agents.prompts import render_prompt
from taxrecon.agents.schemas import (
    DIAGNOSIS_OUTPUT_SCHEMA,
    DiagnosisOutput,
    validate_diagnosis_output,
)
from taxrecon.agents.smoke import SMOKE_RULES_SUMMARY, taxonomy_text
from taxrecon.llm.base import (
    ChatMessage,
    LLMError,
    LLMRequest,
)
from taxrecon.llm.router import BillingMode, Caller, LLMCall, LLMRouter

__all__ = [
    "NO_VALID_CITATIONS",
    "REPAIR_ERROR_CODES",
    "AgentCallOutcome",
    "DiagnosisOutcome",
    "agent_run_kwargs",
    "call_diagnosis_agent",
    "diagnosis_request",
    "make_call",
    "parse_and_validate",
    "render_diagnosis",
    "strip_citations",
]

#: Output errors worth one re-ask (doc 03 §8: repair retry on invalid schema
#: output, then park). Provider errors are never repaired here.
REPAIR_ERROR_CODES = frozenset({"invalid_json", "schema_invalid"})

#: Error code used when every cited evidence id was stripped by the
#: deterministic citation validator (doc 03 §12: reject and park).
NO_VALID_CITATIONS = "no_valid_citations"


@dataclass(frozen=True, slots=True)
class DiagnosisOutcome:
    """What the API returns for one exception (also persisted as events)."""

    exception_id: str
    status: str  # diagnosed | failed | not_requested | closed
    source: str | None = None  # deterministic | agent | human
    label: str | None = None
    confidence: float | None = None
    explanation: str | None = None
    cited_evidence_ids: list[str] | None = None
    reason: str | None = None
    agent_run_id: str | None = None
    repaired: bool = False
    citations_stripped: int = 0
    evidence_elements: int | None = None
    evidence_truncated: bool | None = None
    decision: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        evidence: dict[str, Any] | None = None
        if self.evidence_elements is not None:
            evidence = {
                "elements": self.evidence_elements,
                "truncated": bool(self.evidence_truncated),
            }
        return {
            "exception_id": self.exception_id,
            "status": self.status,
            "source": self.source,
            "label": self.label,
            "confidence": self.confidence,
            "explanation": self.explanation,
            "cited_evidence_ids": self.cited_evidence_ids,
            "reason": self.reason,
            "agent_run_id": self.agent_run_id,
            "repaired": self.repaired,
            "citations_stripped": self.citations_stripped,
            "evidence": evidence,
            "decision": self.decision,
        }


@dataclass(slots=True)
class AgentCallOutcome:
    """The aggregated result of the (at most two) routed calls."""

    status: str  # ok | repaired | invalid_output | failed
    output: DiagnosisOutput | None
    cited_evidence_ids: list[str] = field(default_factory=list)
    citations_stripped: int = 0
    error_code: str | None = None
    raw_response: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_micro_usd: int = 0
    latency_ms: int = 0
    retry_count: int = 0
    served_by_fallback: bool = False


def diagnosis_request(
    rendered: Any,
    *,
    model: str,
    max_output_tokens: int = 1200,
    timeout_s: float = 30.0,
) -> LLMRequest:
    """The first diagnosis request for an exception (system + user messages)."""
    return LLMRequest(
        model=model,
        messages=[
            ChatMessage(role="system", content=rendered.text),
            ChatMessage(
                role="user",
                content="Diagnose the exception line marked <- EXCEPTION. "
                "Return only the JSON object.",
            ),
        ],
        json_schema=DIAGNOSIS_OUTPUT_SCHEMA,
        max_output_tokens=max(1, min(max_output_tokens, 2000)),
        temperature=0.0,
        timeout_s=timeout_s,
        schema_name="diagnosis",
    )


def repair_request(
    original: LLMRequest,
    previous_text: str,
    error: str,
    *,
    max_output_tokens: int,
) -> LLMRequest:
    """One re-ask with the validation error (doc 03 §8: repair once, then park)."""
    truncated = previous_text[:1500]
    return replace(
        original,
        messages=[
            *original.messages,
            ChatMessage(role="assistant", content=truncated),
            ChatMessage(
                role="user",
                content=(
                    f"Your previous response failed schema validation ({error}). "
                    "Return only the corrected JSON object with keys label, confidence, "
                    "explanation and cited_evidence_ids. Do not add commentary."
                ),
            ),
        ],
        max_output_tokens=max_output_tokens,
    )


def parse_and_validate(response: Any) -> tuple[DiagnosisOutput | None, str | None]:
    """Extract and locally re-validate the model's JSON object."""
    data = response.parsed if isinstance(getattr(response, "parsed", None), dict) else None
    if data is None:
        text = (getattr(response, "text", "") or "").strip()
        try:
            parsed: object = json.loads(text)
        except json.JSONDecodeError:
            return None, "invalid_json"
        if not isinstance(parsed, dict):
            return None, "invalid_json"
        data = parsed
    try:
        return validate_diagnosis_output(data), None
    except ValidationError:
        return None, "schema_invalid"


def strip_citations(output: DiagnosisOutput, evidence_ids: list[str]) -> tuple[list[str], int]:
    """Keep only ids that exist in the supplied pack (order-preserving dedup).

    Returns ``(valid_ids, stripped)`` where ``stripped`` counts hallucinated
    ids and duplicates alike. A refusal (``valid`` empty) is the caller's
    signal to reject the diagnosis.
    """
    supplied = set(evidence_ids)
    valid: list[str] = []
    seen: set[str] = set()
    for evidence_id in output.cited_evidence_ids:
        if evidence_id in supplied and evidence_id not in seen:
            seen.add(evidence_id)
            valid.append(evidence_id)
    stripped = len(output.cited_evidence_ids) - len(valid)
    return valid, stripped


async def call_diagnosis_agent(
    router: LLMRouter,
    call: LLMCall,
    *,
    evidence_ids: list[str],
    monotonic: Any = time.monotonic,
) -> AgentCallOutcome:
    """Call the model through the router, repair once, strip citations.

    Never raises for model-level failures: the caller parks the exception as
    ``failed`` instead. Transport/provider errors are returned with
    ``status='failed'`` and the provider's error code.
    """
    started = monotonic()

    def _outcome(
        status: str,
        output: DiagnosisOutput | None,
        *,
        error_code: str | None,
        cited: list[str],
        stripped: int,
        input_tokens: int,
        output_tokens: int,
        cost: int,
        latency_ms: int,
        retry_count: int,
        served_by_fallback: bool,
        raw_response: str | None = None,
    ) -> AgentCallOutcome:
        return AgentCallOutcome(
            status=status,
            output=output,
            cited_evidence_ids=cited,
            citations_stripped=stripped,
            error_code=error_code,
            raw_response=raw_response,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_micro_usd=cost,
            latency_ms=latency_ms,
            retry_count=retry_count,
            served_by_fallback=served_by_fallback,
        )

    try:
        routed = await router.complete(call)
    except LLMError as exc:
        latency_ms = int((monotonic() - started) * 1000)
        return _outcome(
            "failed",
            None,
            error_code=exc.code,
            cited=[],
            stripped=0,
            input_tokens=0,
            output_tokens=0,
            cost=0,
            latency_ms=latency_ms,
            retry_count=0,
            served_by_fallback=False,
        )

    latency_ms = routed.response.latency_ms or int((monotonic() - started) * 1000)
    input_tokens = routed.input_tokens
    output_tokens = routed.output_tokens
    cost = routed.cost_micro_usd
    retry_count = routed.retry_count
    served_by_fallback = routed.served_by_fallback
    raw_response = routed.response.text
    output, error = parse_and_validate(routed.response)
    status = "ok" if output is not None else "invalid_output"

    if output is None and error in REPAIR_ERROR_CODES:
        repair = repair_request(
            call.request,
            routed.response.text or "",
            error or "schema_invalid",
            max_output_tokens=call.request.max_output_tokens,
        )
        repair_call = LLMCall(
            kind=call.kind,
            request=repair,
            billing_mode=call.billing_mode,
            caller=call.caller,
            agent_run_id=call.agent_run_id,
            monthly_cap_micro_usd=call.monthly_cap_micro_usd,
        )
        repair_started = monotonic()
        try:
            repaired = await router.complete(repair_call)
        except LLMError as exc:
            latency_ms += int((monotonic() - repair_started) * 1000)
            return _outcome(
                "failed",
                None,
                error_code=exc.code,
                cited=[],
                stripped=0,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost=cost,
                latency_ms=latency_ms,
                retry_count=retry_count,
                served_by_fallback=served_by_fallback,
                raw_response=raw_response,
            )
        latency_ms += repaired.response.latency_ms or int((monotonic() - repair_started) * 1000)
        input_tokens += repaired.input_tokens
        output_tokens += repaired.output_tokens
        cost += repaired.cost_micro_usd
        retry_count += repaired.retry_count
        served_by_fallback = served_by_fallback or repaired.served_by_fallback
        raw_response = repaired.response.text
        output, error = parse_and_validate(repaired.response)
        status = "repaired" if output is not None else "invalid_output"

    if output is None:
        return _outcome(
            status,
            None,
            error_code=error,
            cited=[],
            stripped=0,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost=cost,
            latency_ms=latency_ms,
            retry_count=retry_count,
            served_by_fallback=served_by_fallback,
            raw_response=raw_response,
        )

    valid_ids, stripped = strip_citations(output, evidence_ids)
    if not valid_ids:
        return _outcome(
            "invalid_output",
            output,
            error_code=NO_VALID_CITATIONS,
            cited=[],
            stripped=stripped,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost=cost,
            latency_ms=latency_ms,
            retry_count=retry_count,
            served_by_fallback=served_by_fallback,
            raw_response=raw_response,
        )
    return _outcome(
        status,
        output,
        error_code=None,
        cited=valid_ids,
        stripped=stripped,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost=cost,
        latency_ms=latency_ms,
        retry_count=retry_count,
        served_by_fallback=served_by_fallback,
        raw_response=raw_response,
    )


def render_diagnosis(
    pack: EvidencePack,
    *,
    period: str,
    prompt_version: str = "v1",
    rules_summary: str | None = None,
) -> Any:
    """Render the versioned diagnosis prompt for one evidence pack.

    ``rules_summary`` defaults to the same statutory sheet the P3-02 smoke set
    and the P3-03 gate use, so the production prompt and the gate measure the
    same behaviour. It is not a legal source; the decision layer (P4-05) cites
    the Act where it computes amounts.
    """
    rules = rules_summary if rules_summary is not None else SMOKE_RULES_SUMMARY
    return render_prompt(
        "diagnosis",
        {
            "taxonomy": taxonomy_text(),
            "rules_summary": rules,
            "evidence_table": pack.table,
            "period": period,
        },
        version=prompt_version,
    )


def make_call(
    rendered: Any,
    *,
    model: str,
    billing_mode: BillingMode,
    caller: Caller,
    agent_run_id: str | UUID,
    monthly_cap_micro_usd: int = 0,
    max_output_tokens: int = 1200,
    timeout_s: float = 30.0,
) -> LLMCall:
    """Build the routed call for one rendered prompt."""
    return LLMCall(
        kind="diagnosis",
        request=diagnosis_request(
            rendered,
            model=model,
            max_output_tokens=max_output_tokens,
            timeout_s=timeout_s,
        ),
        billing_mode=billing_mode,
        caller=caller,
        agent_run_id=str(agent_run_id),
        monthly_cap_micro_usd=monthly_cap_micro_usd,
    )


def agent_run_kwargs(outcome: AgentCallOutcome, *, org_id: str) -> dict[str, Any]:
    """Common trace kwargs from an aggregated call outcome."""
    status = {
        "ok": "ok",
        "repaired": "repaired",
        "invalid_output": "invalid_output",
        "failed": "failed",
    }[outcome.status]
    return {
        "status": status,
        "org_id": org_id,
        "input_tokens": outcome.input_tokens,
        "output_tokens": outcome.output_tokens,
        "cost_micro_usd": outcome.cost_micro_usd,
        "latency_ms": outcome.latency_ms,
        "retry_count": outcome.retry_count,
        "served_by_fallback": outcome.served_by_fallback,
    }
