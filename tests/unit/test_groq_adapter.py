"""Mocked tests for the Groq adapter and free-plan canary (plan 05 P2-03)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from taxrecon.llm.adapters.groq import (
    DEFAULT_BASE_URL,
    GroqAdapter,
    is_daily_quota_error,
    parse_duration,
    seconds_until_utc_midnight,
)
from taxrecon.llm.base import ChatMessage, LLMError, LLMProvider, LLMRequest
from taxrecon.llm.registry import ModelRegistry, load_registry

KEY = "gsk_test_groq_provider_key_123456781234"
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"label": {"type": "string"}},
    "required": ["label"],
    "additionalProperties": False,
}
REQ = LLMRequest(
    model="gpt-oss-120b",
    messages=[
        ChatMessage(role="system", content="You are TaxRecon."),
        ChatMessage(role="user", content="Diagnose this exception."),
    ],
    json_schema=SCHEMA,
    max_output_tokens=700,
    temperature=0.0,
    timeout_s=30.0,
    schema_name="diagnosis",
)


def _ok_payload(content: str = '{"label": "timing_not_filed"}') -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "model": "openai/gpt-oss-120b",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
    }


def _rate_headers(**overrides: str) -> dict[str, str]:
    headers = {
        "x-ratelimit-limit-requests": "10",
        "x-ratelimit-remaining-requests": "9",
        "x-ratelimit-reset-requests": "6s",
        "x-ratelimit-limit-tokens": "8000",
        "x-ratelimit-remaining-tokens": "7500",
        "x-ratelimit-reset-tokens": "1.5s",
    }
    headers.update(overrides)
    return headers


async def _complete(
    handler: Any,
    req: LLMRequest = REQ,
    *,
    registry: ModelRegistry | None = None,
    key: str = KEY,
) -> Any:
    async with GroqAdapter(
        key, transport=httpx.MockTransport(handler), registry=registry
    ) as adapter:
        response = await adapter.complete(req)
        return response, adapter.last_rate_limit


def _error_for(
    handler: Any,
    req: LLMRequest = REQ,
    *,
    registry: ModelRegistry | None = None,
    key: str = KEY,
) -> LLMError:
    with pytest.raises(LLMError) as raised:
        asyncio.run(_complete(handler, req, registry=registry, key=key))
    return raised.value


def test_success_request_shape_usage_and_parsing() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["content_type"] = request.headers.get("content-type")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=_ok_payload(),
            headers=_rate_headers(),
        )

    response, info = asyncio.run(_complete(handler))
    assert captured["method"] == "POST"
    assert captured["url"] == f"{DEFAULT_BASE_URL}/chat/completions"
    assert captured["auth"] == f"Bearer {KEY}"
    assert captured["content_type"] == "application/json"
    body = captured["body"]
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["messages"] == [
        {"role": "system", "content": "You are TaxRecon."},
        {"role": "user", "content": "Diagnose this exception."},
    ]
    assert body["temperature"] == 0.0
    assert body["max_completion_tokens"] == 700
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "diagnosis", "schema": SCHEMA, "strict": True},
    }
    assert response.text == '{"label": "timing_not_filed"}'
    assert response.parsed == {"label": "timing_not_filed"}
    assert response.input_tokens == 120
    assert response.output_tokens == 30
    assert response.finish_reason == "stop"
    assert isinstance(response.latency_ms, int)
    assert response.latency_ms >= 0
    assert response.raw == _ok_payload()
    assert info is not None
    assert info.requests_limit == 10
    assert info.requests_remaining == 9
    assert info.requests_reset_s == 6.0
    assert info.tokens_limit == 8000
    assert info.tokens_remaining == 7500
    assert info.tokens_reset_s == 1.5
    assert info.quota_remaining() == {"requests": 9, "tokens": 7500}


def test_adapter_is_provider_and_accepts_api_model_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] == "openai/gpt-oss-20b"
        return httpx.Response(200, json=_ok_payload('{"label": "duplicate"}'))

    async def scenario() -> None:
        adapter = GroqAdapter(KEY, transport=httpx.MockTransport(handler))
        try:
            assert isinstance(adapter, LLMProvider)
            req = replace(REQ, model="openai/gpt-oss-20b")
            response = await adapter.complete(req)
            assert response.parsed == {"label": "duplicate"}
        finally:
            await adapter.aclose()

    asyncio.run(scenario())


def test_json_object_mode_and_no_schema() -> None:
    base_entry = load_registry().get("gpt-oss-120b")
    registry = ModelRegistry(
        schema_version=1,
        models=(replace(base_entry, structured_output="json_object"),),
    )
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=_ok_payload())

    async def scenario() -> None:
        async with GroqAdapter(
            KEY, transport=httpx.MockTransport(handler), registry=registry
        ) as adapter:
            await adapter.complete(REQ)
            await adapter.complete(replace(REQ, json_schema=None))

    asyncio.run(scenario())
    assert bodies[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in bodies[1]


def test_unknown_ollama_or_retired_model_is_not_sent() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_ok_payload())

    for model in ("does-not-exist", "qwen3-8b"):
        err = _error_for(handler, replace(REQ, model=model))
        assert err.code == "model_unavailable"
        assert err.retryable is False
    entry = load_registry().get("gpt-oss-120b")
    retired = ModelRegistry(
        schema_version=1,
        models=(replace(entry, status="retired", replacement_id="gpt-oss-20b"),),
    )
    err = _error_for(handler, registry=retired)
    assert err.code == "model_unavailable"
    assert "retired" in err.message
    assert "gpt-oss-20b" in err.message
    assert called is False


@pytest.mark.parametrize("status", [401, 403])
def test_invalid_key_is_not_retryable_and_never_leaks_key(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={
                "error": {
                    "message": f"Invalid API Key {KEY}",
                    "type": "invalid_request_error",
                    "code": "invalid_api_key",
                }
            },
        )

    err = _error_for(handler)
    assert err.code == "invalid_key"
    assert err.retryable is False
    assert err.daily_quota is False
    assert KEY not in str(err)
    assert KEY not in err.message
    assert "HTTP " + str(status) in err.message


def test_404_model_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": {"message": "model not found", "code": "model_not_found"}},
        )

    err = _error_for(handler)
    assert err.code == "model_unavailable"
    assert err.retryable is False


def test_429_rate_limited_honours_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "error": {
                    "message": "Rate limit reached on tokens per minute (TPM): Limit 8000",
                    "type": "tokens",
                    "code": "rate_limit_exceeded",
                }
            },
            headers={"retry-after": "7", **_rate_headers(**{"x-ratelimit-remaining-tokens": "0"})},
        )

    err = _error_for(handler)
    assert err.code == "rate_limited"
    assert err.retryable is True
    assert err.retry_after_s == 7.0
    assert err.daily_quota is False


def test_429_rate_limited_falls_back_to_reset_header_duration() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"message": "Rate limit reached on tokens per minute (TPM)"}},
            headers=_rate_headers(
                **{
                    "x-ratelimit-remaining-tokens": "0",
                    "x-ratelimit-reset-tokens": "1m30s",
                }
            ),
        )

    err = _error_for(handler)
    assert err.code == "rate_limited"
    assert err.retryable is True
    assert err.retry_after_s == 90.0


def test_daily_quota_429_opens_until_utc_midnight(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed_now = datetime(2027, 1, 2, 23, 30, tzinfo=UTC)
    monkeypatch.setattr("taxrecon.llm.adapters.groq._utcnow", lambda: fixed_now)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "error": {
                    "message": f"Rate limit reached for {KEY} on requests per day (RPD): "
                    "Limit 100, Used 100, Requested 1. Please try again in 30m.",
                    "type": "requests",
                    "code": "rate_limit_exceeded",
                }
            },
            headers=_rate_headers(**{"retry-after": "1800"}),
        )

    err = _error_for(handler)
    assert err.code == "quota_exhausted"
    assert err.retryable is False
    assert err.daily_quota is True
    assert err.retry_after_s == 1800.0
    assert "00:00 UTC" in err.message
    assert KEY not in str(err)


def test_daily_quota_detection_and_duration_parsing() -> None:
    assert is_daily_quota_error("on requests per day (RPD): Limit 100")
    assert is_daily_quota_error("on tokens per day (TPD): Limit 200000")
    assert is_daily_quota_error("daily quota exceeded")
    assert not is_daily_quota_error("on tokens per minute (TPM): Limit 8000")
    assert not is_daily_quota_error("on requests per minute (RPM): Limit 10")
    assert not is_daily_quota_error("")
    assert parse_duration("7") == 7.0
    assert parse_duration("7.5s") == 7.5
    assert parse_duration("2m59.56s") == 179.56
    assert parse_duration("1h2m3s") == 3723.0
    assert parse_duration("500ms") == 0.5
    assert parse_duration("30m") == 1800.0
    assert parse_duration("not-a-duration") is None
    assert parse_duration(None) is None
    assert seconds_until_utc_midnight(datetime(2027, 1, 2, 23, 30, tzinfo=UTC)) == 1800.0
    assert seconds_until_utc_midnight(datetime(2027, 1, 2, 0, 0, tzinfo=UTC)) == 86400.0


@pytest.mark.parametrize("status", [500, 503])
def test_5xx_is_retryable_and_redacted(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={"error": {"message": f"upstream failure while using {KEY}"}},
        )

    err = _error_for(handler)
    assert err.code == "provider_unavailable"
    assert err.retryable is True
    assert KEY not in str(err)


def test_timeout_and_network_error_are_retryable() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    err = _error_for(timeout_handler, replace(REQ, timeout_s=12.5))
    assert err.code == "timeout"
    assert err.retryable is True
    assert "12.5s" in err.message

    def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    err = _error_for(network_handler)
    assert err.code == "network_error"
    assert err.retryable is True


def test_malformed_or_invalid_responses() -> None:
    def non_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>gateway</html>")

    assert _error_for(non_json).code == "invalid_response"

    def no_choices(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "x", "choices": []})

    assert _error_for(no_choices).code == "invalid_response"

    def missing_content(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": None}}],
                "usage": {},
            },
        )

    assert _error_for(missing_content).code == "invalid_response"

    def plain_text_content(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_payload("not json at all"))

    response, info = asyncio.run(_complete(plain_text_content))
    assert response.text == "not json at all"
    assert response.parsed is None
    assert response.input_tokens == 120
    assert response.output_tokens == 30
    assert info is not None


def test_usage_falls_back_to_x_groq_nested_usage() -> None:
    payload = _ok_payload()
    payload.pop("usage")
    payload["x_groq"] = {"usage": {"prompt_tokens": 80, "completion_tokens": 20}}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    response, _ = asyncio.run(_complete(handler))
    assert response.input_tokens == 80
    assert response.output_tokens == 20


def test_list_models_and_health() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/openai/v1/models"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"id": "openai/gpt-oss-120b"}, {"id": "openai/gpt-oss-20b"}],
            },
            headers=_rate_headers(**{"x-ratelimit-remaining-requests": "8"}),
        )

    async def scenario() -> None:
        async with GroqAdapter(KEY, transport=httpx.MockTransport(handler)) as adapter:
            assert await adapter.list_models() == [
                "openai/gpt-oss-120b",
                "openai/gpt-oss-20b",
            ]
            health = await adapter.health()
            assert health.ok is True
            assert health.reachable is True
            assert health.key_valid is True
            assert health.quota_remaining == {"requests": 8, "tokens": 7500}

    asyncio.run(scenario())


def test_health_reports_invalid_key_and_unreachable() -> None:
    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    async def check_401() -> None:
        async with GroqAdapter(KEY, transport=httpx.MockTransport(unauthorized)) as adapter:
            health = await adapter.health()
            assert health.ok is False
            assert health.reachable is True
            assert health.key_valid is False
            assert health.detail == "invalid_key"
            with pytest.raises(LLMError) as raised:
                await adapter.list_models()
            assert raised.value.code == "invalid_key"

    asyncio.run(check_401())

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    async def check_offline() -> None:
        async with GroqAdapter(KEY, transport=httpx.MockTransport(offline)) as adapter:
            health = await adapter.health()
            assert health.ok is False
            assert health.reachable is False
            assert health.key_valid is None
            assert health.detail == "network_error"

    asyncio.run(check_offline())


def test_health_reports_daily_quota_429(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed_now = datetime(2027, 1, 2, 22, 0, tzinfo=UTC)
    monkeypatch.setattr("taxrecon.llm.adapters.groq._utcnow", lambda: fixed_now)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"message": "tokens per day (TPD) limit reached"}},
            headers={"retry-after": "7200"},
        )

    async def scenario() -> None:
        async with GroqAdapter(KEY, transport=httpx.MockTransport(handler)) as adapter:
            health = await adapter.health()
            assert health.ok is False
            assert health.reachable is True
            assert health.key_valid is True
            assert health.detail == "quota_exhausted"
            assert health.retry_after_s == 7200.0

    asyncio.run(scenario())


def _load_canary_module() -> Any:
    script = Path(__file__).resolve().parents[2] / "scripts" / "groq_canary.py"
    spec = importlib.util.spec_from_file_location("groq_canary_test_module", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_canary_reports_answered_models_and_rate_limits() -> None:
    module = _load_canary_module()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] in {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}
        return httpx.Response(
            200,
            json=_ok_payload('{"ok": true}'),
            headers=_rate_headers(
                **{
                    "x-ratelimit-remaining-requests": "39",
                    "x-ratelimit-remaining-tokens": "7000",
                }
            ),
        )

    key = "gsk_canary_test_key_1234567890abcd"
    report = asyncio.run(module.run_canary(key, transport=httpx.MockTransport(handler)))
    assert report["status"] == "ok"
    assert report["answered_models"] == ["gpt-oss-120b", "gpt-oss-20b"]
    assert report["unanswered_models"] == []
    assert len(report["models"]) == 2
    for model in report["models"]:
        assert model["answered"] is True
        assert model["parsed"] is True
        assert model["error"] is None
        assert model["rate_limit"]["requests_remaining"] == 39
        assert model["rate_limit"]["tokens_remaining"] == 7000
    assert key not in json.dumps(report)


def test_canary_reports_partial_and_failed() -> None:
    module = _load_canary_module()

    def partial_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["model"] == "openai/gpt-oss-20b":
            return httpx.Response(404, json={"error": {"message": "model not found"}})
        return httpx.Response(200, json=_ok_payload('{"ok": true}'))

    key = "gsk_canary_partial_key_1234567890"
    report = asyncio.run(module.run_canary(key, transport=httpx.MockTransport(partial_handler)))
    assert report["status"] == "partial"
    assert report["answered_models"] == ["gpt-oss-120b"]
    assert report["unanswered_models"] == ["gpt-oss-20b"]
    failed = next(item for item in report["models"] if item["id"] == "gpt-oss-20b")
    assert failed["error"]["code"] == "model_unavailable"
    assert key not in json.dumps(report)

    def invalid_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": f"bad key {key}"}})

    report = asyncio.run(module.run_canary(key, transport=httpx.MockTransport(invalid_handler)))
    assert report["status"] == "failed"
    assert report["answered_models"] == []
    assert key not in json.dumps(report)


def test_canary_skips_without_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _load_canary_module()
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("PLATFORM_LLM_KEY", raising=False)
    code = asyncio.run(module.main([]))
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "skipped"
    assert out["models"] == []
    assert "GROQ_API_KEY" in out["reason"]


def test_canary_key_env_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_canary_module()
    assert module.api_key_from_env({}) == (None, None)
    assert module.api_key_from_env({"PLATFORM_LLM_KEY": " pkey "}) == ("pkey", "PLATFORM_LLM_KEY")
    assert module.api_key_from_env({"PLATFORM_LLM_KEY": "pkey", "GROQ_API_KEY": "gkey"}) == (
        "gkey",
        "GROQ_API_KEY",
    )
