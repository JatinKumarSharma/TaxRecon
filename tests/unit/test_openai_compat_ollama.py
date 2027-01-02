"""Mocked tests for the OpenAI-compatible and Ollama adapters (plan 05 P2-04)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import httpx
import pytest

from taxrecon.llm.adapters.ollama import (
    DEFAULT_BASE_URL,
    OllamaAdapter,
    OllamaModelInfo,
    parse_parameter_size,
)
from taxrecon.llm.adapters.openai_compat import OpenAICompatAdapter
from taxrecon.llm.base import ChatMessage, LLMError, LLMProvider, LLMRequest
from taxrecon.llm.registry import ModelRegistry, load_registry

OPENAI_BASE = "http://127.0.0.1:1234/v1"
OPENAI_KEY = "sk_test_openai_compat_key_1234567890"
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"label": {"type": "string"}},
    "required": ["label"],
    "additionalProperties": False,
}
REQ = LLMRequest(
    model="local-model",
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


def _openai_payload(content: str = '{"label": "duplicate"}') -> dict[str, Any]:
    return {
        "id": "chatcmpl-local",
        "model": "local-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 77, "completion_tokens": 21, "total_tokens": 98},
    }


def _ollama_payload(content: str = '{"label": "duplicate"}') -> dict[str, Any]:
    return {
        "model": "qwen3:8b",
        "created_at": "2027-01-02T00:00:00Z",
        "message": {"role": "assistant", "content": content},
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 45,
        "eval_count": 12,
    }


async def _openai_response(
    handler: Any,
    req: LLMRequest = REQ,
    *,
    base_url: str = OPENAI_BASE,
    key: str | None = OPENAI_KEY,
    **kwargs: Any,
) -> tuple[Any, dict[str, Any]]:
    captured: dict[str, Any] = {}

    def wrapped(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content) if request.content else None
        return handler(request)

    async with OpenAICompatAdapter(
        base_url,
        key,
        edition="self_host",
        transport=httpx.MockTransport(wrapped),
        **kwargs,
    ) as adapter:
        response = await adapter.complete(req)
        return response, captured


def _openai_error(
    handler: Any,
    req: LLMRequest = REQ,
    *,
    base_url: str = OPENAI_BASE,
    **kwargs: Any,
) -> LLMError:
    with pytest.raises(LLMError) as raised:
        asyncio.run(_openai_response(handler, req, base_url=base_url, **kwargs))
    return raised.value


async def _ollama_response(
    handler: Any,
    req: LLMRequest = REQ,
    *,
    base_url: str = DEFAULT_BASE_URL,
    **kwargs: Any,
) -> tuple[Any, dict[str, Any]]:
    captured: dict[str, Any] = {}

    def wrapped(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content) if request.content else None
        return handler(request)

    async with OllamaAdapter(
        base_url,
        edition="self_host",
        transport=httpx.MockTransport(wrapped),
        **kwargs,
    ) as adapter:
        response = await adapter.complete(req)
        return response, captured


def _ollama_error(
    handler: Any,
    req: LLMRequest = REQ,
    *,
    base_url: str = DEFAULT_BASE_URL,
    **kwargs: Any,
) -> LLMError:
    with pytest.raises(LLMError) as raised:
        asyncio.run(_ollama_response(handler, req, base_url=base_url, **kwargs))
    return raised.value


# --- OpenAI-compatible adapter -------------------------------------------------


def test_openai_compat_success_request_shape_and_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_openai_payload())

    response, captured = asyncio.run(_openai_response(handler))
    assert captured["url"] == f"{OPENAI_BASE}/chat/completions"
    assert captured["auth"] == f"Bearer {OPENAI_KEY}"
    assert captured["headers"]["content-type"] == "application/json"
    body = captured["body"]
    assert body["model"] == "local-model"
    assert body["messages"] == [
        {"role": "system", "content": "You are TaxRecon."},
        {"role": "user", "content": "Diagnose this exception."},
    ]
    assert body["temperature"] == 0.0
    assert body["max_tokens"] == 700
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "diagnosis", "schema": SCHEMA, "strict": True},
    }
    assert response.text == '{"label": "duplicate"}'
    assert response.parsed == {"label": "duplicate"}
    assert response.input_tokens == 77
    assert response.output_tokens == 21
    assert response.finish_reason == "stop"
    assert isinstance(response.latency_ms, int)
    assert response.latency_ms >= 0
    assert response.raw == _openai_payload()


@pytest.mark.parametrize(
    ("base_url", "expected_url"),
    [
        ("http://127.0.0.1:1234", "http://127.0.0.1:1234/v1/chat/completions"),
        ("http://127.0.0.1:1234/", "http://127.0.0.1:1234/v1/chat/completions"),
        ("http://127.0.0.1:1234/v1/", "http://127.0.0.1:1234/v1/chat/completions"),
        ("http://127.0.0.1:1234/proxy/v1", "http://127.0.0.1:1234/proxy/v1/chat/completions"),
    ],
)
def test_openai_compat_base_url_normalisation(base_url: str, expected_url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == expected_url
        return httpx.Response(200, json=_openai_payload())

    response, captured = asyncio.run(_openai_response(handler, base_url=base_url))
    assert response.parsed == {"label": "duplicate"}
    assert captured["url"] == expected_url


def test_openai_compat_optional_key_and_repr() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        return httpx.Response(200, json=_openai_payload())

    response, captured = asyncio.run(_openai_response(handler, key=None))
    assert response.parsed == {"label": "duplicate"}
    assert captured["auth"] is None
    adapter = OpenAICompatAdapter(OPENAI_BASE, OPENAI_KEY, edition="self_host")
    assert OPENAI_KEY not in repr(adapter)
    assert "base_url" in repr(adapter)
    asyncio.run(adapter.aclose())
    assert isinstance(adapter, LLMProvider)
    assert adapter.name == "openai_compat"


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ("json_object", {"type": "json_object"}),
        ("none", None),
    ],
)
def test_openai_compat_structured_output_modes(override: str, expected: Any) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=_openai_payload())

    response, _ = asyncio.run(_openai_response(handler, structured_output=override))
    assert response.parsed == {"label": "duplicate"}
    if expected is None:
        assert "response_format" not in bodies[0]
    else:
        assert bodies[0]["response_format"] == expected

    with pytest.raises(ValueError):
        OpenAICompatAdapter(OPENAI_BASE, edition="self_host", structured_output="bogus")


def test_openai_compat_guard_rejections_and_allowlist() -> None:
    with pytest.raises(LLMError) as raised:
        OpenAICompatAdapter("http://8.8.8.8/v1", edition="self_host")
    assert raised.value.code == "invalid_base_url"
    assert raised.value.retryable is False

    with pytest.raises(LLMError) as raised:
        OpenAICompatAdapter("http://127.0.0.1:1234/v1", edition="hosted")
    assert raised.value.code == "invalid_base_url"

    with pytest.raises(LLMError) as raised:
        OpenAICompatAdapter("file:///etc/passwd", edition="self_host")
    assert raised.value.code == "invalid_base_url"

    async def scenario() -> None:
        async with OpenAICompatAdapter(
            "http://8.8.8.8:8000/v1",
            OPENAI_KEY,
            edition="self_host",
            allowlist=("8.8.8.8",),
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=_openai_payload())
            ),
        ) as adapter:
            assert str(adapter._base_url) == "http://8.8.8.8:8000/v1"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "code", "retryable", "retry_after"),
    [
        (401, "invalid_key", False, None),
        (403, "invalid_key", False, None),
        (402, "quota_exhausted", False, None),
        (404, "model_unavailable", False, None),
        (429, "rate_limited", True, 5.0),
        (500, "provider_unavailable", True, None),
        (503, "provider_unavailable", True, None),
        (400, "invalid_request", False, None),
    ],
)
def test_openai_compat_error_mapping_and_redaction(
    status: int, code: str, retryable: bool, retry_after: float | None
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"retry-after": "5"} if status == 429 else {}
        return httpx.Response(
            status,
            json={
                "error": {
                    "message": f"provider failure with key {OPENAI_KEY}",
                    "type": "test",
                }
            },
            headers=headers,
        )

    error = _openai_error(handler)
    assert error.code == code
    assert error.retryable is retryable
    assert error.retry_after_s == retry_after
    assert OPENAI_KEY not in str(error)
    assert OPENAI_KEY not in error.message


def test_openai_compat_timeout_and_network_errors() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    error = _openai_error(timeout_handler, replace(REQ, timeout_s=12.5))
    assert error.code == "timeout"
    assert error.retryable is True
    assert "12.5s" in error.message

    def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    error = _openai_error(network_handler)
    assert error.code == "network_error"
    assert error.retryable is True
    assert OPENAI_KEY not in error.message


def test_openai_compat_malformed_responses() -> None:
    def non_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>gateway</html>")

    assert _openai_error(non_json).code == "invalid_response"

    def no_choices(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "x", "choices": []})

    assert _openai_error(no_choices).code == "invalid_response"

    def missing_content(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": None}}]},
        )

    assert _openai_error(missing_content).code == "invalid_response"

    def plain_text(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_openai_payload("not json at all"))

    response, _ = asyncio.run(_openai_response(plain_text))
    assert response.text == "not json at all"
    assert response.parsed is None
    assert response.input_tokens == 77


def test_openai_compat_list_models_and_health() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/models"
        assert request.headers.get("authorization") == f"Bearer {OPENAI_KEY}"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"id": "local-model"}, {"id": "other-model"}],
            },
        )

    async def scenario() -> None:
        async with OpenAICompatAdapter(
            OPENAI_BASE,
            OPENAI_KEY,
            edition="self_host",
            transport=httpx.MockTransport(handler),
        ) as adapter:
            assert await adapter.list_models() == ["local-model", "other-model"]
            health = await adapter.health()
            assert health.ok is True
            assert health.reachable is True
            assert health.key_valid is True
            assert health.detail == "2 models available"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "detail", "key_valid", "retry_after"),
    [
        (401, "invalid_key", False, None),
        (403, "invalid_key", False, None),
        (402, "quota_exhausted", True, None),
        (429, "rate_limited", True, 3.0),
        (500, "provider_unavailable", None, None),
    ],
)
def test_openai_compat_health_error_states(
    status: int, detail: str, key_valid: bool | None, retry_after: float | None
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"retry-after": "3"} if status == 429 else {}
        return httpx.Response(status, json={"error": {"message": "failed"}}, headers=headers)

    async def scenario() -> None:
        async with OpenAICompatAdapter(
            OPENAI_BASE,
            OPENAI_KEY,
            edition="self_host",
            transport=httpx.MockTransport(handler),
        ) as adapter:
            health = await adapter.health()
            assert health.ok is False
            assert health.reachable is True
            assert health.key_valid is key_valid
            assert health.detail == detail
            assert health.retry_after_s == retry_after

    asyncio.run(scenario())


def test_openai_compat_health_offline_and_malformed_list() -> None:
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    def bad_list(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": "not-a-list"})

    async def scenario() -> None:
        async with OpenAICompatAdapter(
            OPENAI_BASE,
            OPENAI_KEY,
            edition="self_host",
            transport=httpx.MockTransport(offline),
        ) as adapter:
            health = await adapter.health()
            assert health.ok is False
            assert health.reachable is False
            assert health.detail == "network_error"
            with pytest.raises(LLMError) as raised:
                await adapter.list_models()
            assert raised.value.code == "network_error"

        async with OpenAICompatAdapter(
            OPENAI_BASE,
            OPENAI_KEY,
            edition="self_host",
            transport=httpx.MockTransport(bad_list),
        ) as adapter:
            with pytest.raises(LLMError) as raised:
                await adapter.list_models()
            assert raised.value.code == "invalid_response"

    asyncio.run(scenario())


# --- Ollama adapter ------------------------------------------------------------


def test_ollama_chat_request_shape_registry_mapping_and_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ollama_payload())

    response, captured = asyncio.run(_ollama_response(handler, replace(REQ, model="qwen3-8b")))
    assert captured["url"] == f"{DEFAULT_BASE_URL}/api/chat"
    body = captured["body"]
    assert body["model"] == "qwen3:8b"
    assert body["messages"] == [
        {"role": "system", "content": "You are TaxRecon."},
        {"role": "user", "content": "Diagnose this exception."},
    ]
    assert body["stream"] is False
    assert body["format"] == SCHEMA
    assert body["options"] == {"temperature": 0.0, "num_predict": 700}
    assert response.text == '{"label": "duplicate"}'
    assert response.parsed == {"label": "duplicate"}
    assert response.input_tokens == 45
    assert response.output_tokens == 12
    assert response.finish_reason == "stop"
    assert isinstance(response.latency_ms, int)
    assert response.raw == _ollama_payload()


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("qwen3-8b", "qwen3:8b"),
        ("qwen3:8b", "qwen3:8b"),
        ("custom:latest", "custom:latest"),
    ],
)
def test_ollama_model_resolution(requested: str, expected: str) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=_ollama_payload())

    response, _ = asyncio.run(_ollama_response(handler, replace(REQ, model=requested)))
    assert response.parsed == {"label": "duplicate"}
    assert bodies[0]["model"] == expected


def test_ollama_structured_modes_and_retired_model() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=_ollama_payload())

    asyncio.run(_ollama_response(handler, structured_output="json_object"))
    assert bodies[-1]["format"] == "json"
    asyncio.run(_ollama_response(handler, structured_output="none"))
    assert "format" not in bodies[-1]
    with pytest.raises(ValueError):
        OllamaAdapter(edition="self_host", structured_output="bogus")

    base = load_registry().get("qwen3-8b")
    retired = ModelRegistry(
        schema_version=1,
        models=(replace(base, status="retired", replacement_id="qwen3.5-9b"),),
    )
    called = False

    def should_not_call(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_ollama_payload())

    error = _ollama_error(
        should_not_call,
        replace(REQ, model="qwen3-8b"),
        registry=retired,
    )
    assert error.code == "model_unavailable"
    assert error.retryable is False
    assert "qwen3.5-9b" in error.message
    assert called is False


def test_ollama_guard_rejections_and_allowed_hosts() -> None:
    with pytest.raises(LLMError) as raised:
        OllamaAdapter("http://8.8.8.8:11434", edition="self_host")
    assert raised.value.code == "invalid_base_url"
    assert raised.value.retryable is False

    with pytest.raises(LLMError) as raised:
        OllamaAdapter("http://127.0.0.1:11434", edition="hosted")
    assert raised.value.code == "invalid_base_url"

    async def scenario() -> None:
        async with OllamaAdapter(
            "http://ollama:11434",
            edition="self_host",
            allowed_hosts=("ollama",),
            resolver=lambda host, port: ["172.18.0.2"],
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=_ollama_payload())
            ),
        ) as adapter:
            assert adapter._base_url == "http://ollama:11434"
            response = await adapter.complete(replace(REQ, model="qwen3:8b"))
            assert response.parsed == {"label": "duplicate"}

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "code", "retryable", "retry_after"),
    [
        (401, "invalid_key", False, None),
        (403, "invalid_key", False, None),
        (402, "quota_exhausted", False, None),
        (404, "model_unavailable", False, None),
        (429, "rate_limited", True, 4.0),
        (500, "provider_unavailable", True, None),
        (400, "invalid_request", False, None),
    ],
)
def test_ollama_error_mapping(
    status: int, code: str, retryable: bool, retry_after: float | None
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"retry-after": "4"} if status == 429 else {}
        return httpx.Response(
            status,
            json={"error": f"error body with {OPENAI_KEY}"},
            headers=headers,
        )

    error = _ollama_error(handler)
    assert error.code == code
    assert error.retryable is retryable
    assert error.retry_after_s == retry_after
    assert OPENAI_KEY not in error.message


def test_ollama_timeout_network_and_malformed_responses() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    error = _ollama_error(timeout_handler, replace(REQ, timeout_s=12.5))
    assert error.code == "timeout"
    assert error.retryable is True
    assert "12.5s" in error.message

    def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    assert _ollama_error(network_handler).code == "network_error"

    def non_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json")

    assert _ollama_error(non_json).code == "invalid_response"

    def no_message(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"done": True})

    assert _ollama_error(no_message).code == "invalid_response"

    def missing_content(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"role": "assistant", "content": None}})

    assert _ollama_error(missing_content).code == "invalid_response"


def test_ollama_list_models_health_and_show_model() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "qwen3:8b", "model": "qwen3:8b"},
                        {"name": "llama3.1:8b", "model": "llama3.1:8b"},
                        {"name": "qwen3:8b"},
                        {"bad": True},
                    ]
                },
            )
        if request.method == "POST" and request.url.path == "/api/show":
            body = json.loads(request.content)
            if body == {"model": "missing-model"}:
                return httpx.Response(404, json={"error": "model not found"})
            assert body == {"model": "qwen3:8b"}
            return httpx.Response(
                200,
                json={
                    "details": {"parameter_size": "8.0B", "family": "qwen3"},
                    "model_info": {
                        "general.architecture": "qwen3",
                        "qwen3.context_length": 131072,
                    },
                    "capabilities": ["completion", "tools"],
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    async def scenario() -> None:
        async with OllamaAdapter(
            edition="self_host",
            transport=httpx.MockTransport(handler),
        ) as adapter:
            assert isinstance(adapter, LLMProvider)
            assert adapter.name == "ollama"
            assert await adapter.list_models() == ["qwen3:8b", "llama3.1:8b"]
            health = await adapter.health()
            assert health.ok is True
            assert health.reachable is True
            assert health.key_valid is None
            assert health.detail == "2 models available"
            info = await adapter.show_model("qwen3-8b")
            assert info == OllamaModelInfo(
                name="qwen3:8b",
                parameter_size="8.0B",
                parameters_total_b=8.0,
                context_tokens=131072,
                tool_calling=True,
                family="qwen3",
            )
            with pytest.raises(LLMError) as raised:
                await adapter.show_model("missing-model")
            assert raised.value.code == "model_unavailable"

    asyncio.run(scenario())


def test_ollama_show_model_fallback_metadata_and_parameter_size() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "details": {"parameter_size": "1.5B"},
                    "model_info": {"llama.context_length": 65536},
                },
            )
        return httpx.Response(
            200,
            json={"models": [{"name": "llama3.1:8b"}]},
        )

    async def scenario() -> None:
        async with OllamaAdapter(
            edition="self_host", transport=httpx.MockTransport(handler)
        ) as adapter:
            info = await adapter.show_model("llama3.1:8b")
            assert info.parameter_size == "1.5B"
            assert info.parameters_total_b == 1.5
            assert info.context_tokens == 65536
            assert info.tool_calling is None
            assert info.family is None
            assert "base_url" in repr(adapter)

    asyncio.run(scenario())
    assert parse_parameter_size("8.0B") == 8.0
    assert parse_parameter_size("500M") == 0.5
    assert parse_parameter_size("not-a-size") is None
    assert parse_parameter_size(None) is None


def test_ollama_health_offline_and_error_states() -> None:
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    def rate_limited(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "slow"}, headers={"retry-after": "6"})

    async def scenario() -> None:
        async with OllamaAdapter(
            edition="self_host", transport=httpx.MockTransport(offline)
        ) as adapter:
            health = await adapter.health()
            assert health.ok is False
            assert health.reachable is False
            assert health.detail == "network_error"
            with pytest.raises(LLMError) as raised:
                await adapter.show_model("qwen3:8b")
            assert raised.value.code == "network_error"

        async with OllamaAdapter(
            edition="self_host", transport=httpx.MockTransport(unauthorized)
        ) as adapter:
            health = await adapter.health()
            assert health.ok is False
            assert health.reachable is True
            assert health.key_valid is False
            assert health.detail == "invalid_key"

        async with OllamaAdapter(
            edition="self_host", transport=httpx.MockTransport(rate_limited)
        ) as adapter:
            health = await adapter.health()
            assert health.ok is False
            assert health.detail == "rate_limited"
            assert health.retry_after_s == 6.0

    asyncio.run(scenario())
