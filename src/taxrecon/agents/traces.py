"""Append-only ``agent_runs`` trace rows (plan 05 P2-07; doc 03 §9).

Callers build a :class:`~taxrecon.agents.prompts.RenderedPrompt` first, then
hand it to :func:`record_agent_run` after the call has finished (or when it is
parked before the provider is contacted). The row is flushed onto the caller's
session but not committed, so it lands in the same transaction as the rest of
the call's outcome (exception update, ``usage_ledger`` row, audit entry).

Secrets are scrubbed by the shared redactor before anything is stored, and
``prompt_hash`` is recomputed from the stored text so the trace invariant
"hash == sha256(rendered_prompt)" always holds byte for byte.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Final

from sqlalchemy.orm import Session

from taxrecon.agents.prompts import RenderedPrompt, sha256_text
from taxrecon.db.models import AgentRun
from taxrecon.llm.redact import redact_text

AGENT_RUN_STATUSES: Final[frozenset[str]] = frozenset(
    {"ok", "repaired", "invalid_output", "failed", "parked"}
)


def record_agent_run(
    session: Session,
    *,
    prompt: RenderedPrompt,
    provider: str,
    model_id: str,
    status: str,
    agent: str | None = None,
    org_id: str | None = None,
    guest_session_id: str | None = None,
    exception_id: str | None = None,
    raw_response: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cost_micro_usd: int = 0,
    latency_ms: int | None = None,
    retry_count: int = 0,
    served_by_fallback: bool = False,
    run_id: str | None = None,
    created_at: datetime | None = None,
) -> AgentRun:
    """Create and flush an append-only trace row; the caller commits.

    ``agent`` defaults to the prompt's agent. ``status`` must be one of
    ``AGENT_RUN_STATUSES``. The caller decides when to commit so the trace can
    share the outcome's transaction; the row is flushed here so it gets an id
    usable by ``usage_ledger.agent_run_id`` in the same transaction.
    """
    normalized_status = status.strip().lower()
    if normalized_status not in AGENT_RUN_STATUSES:
        raise ValueError(f"status must be one of {sorted(AGENT_RUN_STATUSES)}, got {status!r}")
    agent_name = (agent if agent is not None else prompt.agent).strip()
    if not agent_name:
        raise ValueError("agent must not be empty")
    provider_name = provider.strip()
    model_name = model_id.strip()
    if not provider_name:
        raise ValueError("provider must not be empty")
    if not model_name:
        raise ValueError("model_id must not be empty")
    for label, value in (
        ("input_tokens", input_tokens),
        ("output_tokens", output_tokens),
        ("cost_micro_usd", cost_micro_usd),
        ("retry_count", retry_count),
    ):
        if int(value) != value or value < 0:
            raise ValueError(f"{label} must be a non-negative integer, got {value!r}")
    if latency_ms is not None and (int(latency_ms) != latency_ms or latency_ms < 0):
        raise ValueError(f"latency_ms must be a non-negative integer or null, got {latency_ms!r}")

    stored_prompt = redact_text(prompt.text)
    stored_response = redact_text(raw_response) if raw_response is not None else None
    row = AgentRun(
        id=run_id or str(uuid.uuid4()),
        org_id=_clean(org_id),
        guest_session_id=_clean(guest_session_id),
        exception_id=_clean(exception_id),
        agent=agent_name,
        provider=provider_name,
        model_id=model_name,
        prompt_template=prompt.agent,
        prompt_version=prompt.version,
        prompt_hash=sha256_text(stored_prompt),
        rendered_prompt=stored_prompt,
        raw_response=stored_response,
        status=normalized_status,
        input_tokens=int(input_tokens),
        output_tokens=int(output_tokens),
        cost_micro_usd=int(cost_micro_usd),
        latency_ms=int(latency_ms) if latency_ms is not None else None,
        retry_count=int(retry_count),
        served_by_fallback=bool(served_by_fallback),
        created_at=created_at or datetime.now(UTC),
    )
    session.add(row)
    session.flush()
    return row


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None
