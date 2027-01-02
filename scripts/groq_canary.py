"""Groq free-plan canary (plan 05 P2-03).

Usage from the repo root:

    python scripts/groq_canary.py

Reads ``GROQ_API_KEY`` (or ``PLATFORM_LLM_KEY``) from the environment. With no
key it prints a skipped report and exits 0; with a key it makes one minimal
JSON-schema call per active Groq registry candidate, records which models
answered, and reports the remaining free-plan limits parsed from Groq's
rate-limit response headers when present. The key is never printed.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from taxrecon.llm.adapters.groq import GroqAdapter  # noqa: E402
from taxrecon.llm.base import ChatMessage, LLMError, LLMRequest  # noqa: E402
from taxrecon.llm.registry import load_registry  # noqa: E402

CANARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}

KEY_ENV_NAMES = ("GROQ_API_KEY", "PLATFORM_LLM_KEY")


def api_key_from_env(env: Mapping[str, str] | None = None) -> tuple[str | None, str | None]:
    """Return ``(key, env_var_name)`` for the first configured Groq key."""
    source = os.environ if env is None else env
    for name in KEY_ENV_NAMES:
        value = (source.get(name) or "").strip()
        if value:
            return value, name
    return None, None


def _canary_request(model_id: str) -> LLMRequest:
    return LLMRequest(
        model=model_id,
        messages=[
            ChatMessage(role="system", content="Reply with JSON only, no prose."),
            ChatMessage(role="user", content='Return {"ok": true}.'),
        ],
        json_schema=CANARY_SCHEMA,
        max_output_tokens=128,
        temperature=0.0,
        timeout_s=30.0,
        schema_name="canary",
    )


async def run_canary(
    api_key: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Call every active Groq candidate once and return a key-free report."""
    registry = load_registry()
    candidates = [entry for entry in registry.active() if entry.provider == "groq"]
    adapter = GroqAdapter(
        api_key,
        registry=registry,
        transport=transport,
        client=client,
        timeout_s=30.0,
    )
    results: list[dict[str, Any]] = []
    try:
        for entry in candidates:
            record: dict[str, Any] = {
                "id": entry.id,
                "display_name": entry.display_name,
                "api_model_id": entry.api_model_id,
                "answered": False,
                "parsed": False,
                "input_tokens": None,
                "output_tokens": None,
                "latency_ms": None,
                "finish_reason": None,
                "error": None,
                "rate_limit": None,
            }
            try:
                response = await adapter.complete(_canary_request(entry.id))
            except LLMError as exc:
                record["error"] = {
                    "code": exc.code,
                    "message": adapter.redact(exc.message),
                    "retryable": exc.retryable,
                    "retry_after_s": exc.retry_after_s,
                    "daily_quota": exc.daily_quota,
                }
            else:
                record.update(
                    answered=True,
                    parsed=response.parsed is not None,
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                    latency_ms=response.latency_ms,
                    finish_reason=response.finish_reason,
                )
            if adapter.last_rate_limit is not None:
                record["rate_limit"] = adapter.last_rate_limit.as_dict()
            results.append(record)
    finally:
        await adapter.aclose()

    answered = [item["id"] for item in results if item["answered"]]
    unanswered = [item["id"] for item in results if not item["answered"]]
    if not results or not answered:
        status = "failed"
    elif unanswered:
        status = "partial"
    else:
        status = "ok"
    report: dict[str, Any] = {
        "status": status,
        "provider": "groq",
        "models": results,
        "answered_models": answered,
        "unanswered_models": unanswered,
    }
    return json.loads(adapter.redact(json.dumps(report, ensure_ascii=False)))


async def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint; exit 0 on ok/partial/skipped, 1 when no model answered."""
    _ = argv
    api_key, source_name = api_key_from_env()
    if not api_key:
        print(
            json.dumps(
                {
                    "status": "skipped",
                    "provider": "groq",
                    "reason": "GROQ_API_KEY / PLATFORM_LLM_KEY is not set",
                    "models": [],
                    "answered_models": [],
                    "unanswered_models": [],
                },
                ensure_ascii=False,
            )
        )
        return 0
    report = await run_canary(api_key)
    report["key_source"] = source_name
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["status"] in {"ok", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
