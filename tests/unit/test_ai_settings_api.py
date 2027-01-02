"""AI settings API tests: encryption, write-only keys, roles, test codes (P2-06)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.agents.prompts import render_prompt
from taxrecon.api.deps import Principal, get_current_principal
from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import Org, PlatformQuota, ProviderConfig, UsageLedger
from taxrecon.llm.adapters.ollama import OllamaModelInfo
from taxrecon.llm.base import LLMError, LLMProvider, LLMRequest, LLMResponse, ProviderHealth
from taxrecon.llm.crypto import decrypt_secret, generate_secret_key
from taxrecon.llm.registry import ModelRegistry, get_registry
from taxrecon.main import create_app
from taxrecon.services.ai_settings import (
    _CONNECTION_TEST_SCHEMA,
    AdapterTarget,
    AISettingsService,
)
from taxrecon.services.snapshots import DEFAULT_ORG_ID

ROOT = Path(__file__).resolve().parents[2]
SECRET_KEY = generate_secret_key()
API_KEY = "gsk_test_secret_provider_key_7f2a"


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


class FakeAdapter:
    def __init__(self, factory: FakeFactory, target: AdapterTarget) -> None:
        self._factory = factory
        self.target = target
        self.name = target.provider

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self._factory.calls.append(self.target)
        self._factory.requests.append(request)
        outcome = self._factory.outcomes.pop(0) if self._factory.outcomes else self._factory.default
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def list_models(self) -> list[str]:
        return []

    async def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, reachable=True)

    async def aclose(self) -> None:
        self._factory.closed += 1


class FakeFactory:
    def __init__(self) -> None:
        self.targets: list[AdapterTarget] = []
        self.calls: list[AdapterTarget] = []
        self.requests: list[LLMRequest] = []
        self.outcomes: list[LLMResponse | LLMError] = []
        self.default: LLMResponse | LLMError = LLMResponse(
            text='{"ok": true}',
            parsed={"ok": True},
            input_tokens=5,
            output_tokens=3,
            finish_reason="stop",
            latency_ms=42,
        )
        self.closed = 0

    def __call__(self, target: AdapterTarget) -> LLMProvider:
        self.targets.append(target)
        return FakeAdapter(self, target)


class FakeProbe:
    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self.result = result or {
            "enabled": True,
            "available": True,
            "runtime": "ollama",
            "base_url": "http://127.0.0.1:11434",
            "models": [{"name": "qwen3:8b", "tier": "unverified"}],
        }
        self.calls = 0

    async def __call__(self) -> dict[str, Any]:
        self.calls += 1
        return self.result


class Env:
    def __init__(
        self,
        *,
        app: Any,
        client: TestClient,
        service: AISettingsService,
        adapter_factory: FakeFactory,
        session_factory: sessionmaker[Session],
        settings: Settings,
        local_probe: FakeProbe | None,
    ) -> None:
        self.app = app
        self.client = client
        self.service = service
        self.factory = adapter_factory
        self.session_factory = session_factory
        self.settings = settings
        self.local_probe = local_probe

    def as_role(self, role: str, *, org_id: str | None = None) -> None:
        self.app.dependency_overrides[get_current_principal] = lambda: Principal(
            role=role, org_id=org_id
        )


@contextmanager
def _env(
    tmp_path: Path,
    *,
    edition: str = "self_host",
    secret_key: str = SECRET_KEY,
    local_probe: FakeProbe | None = None,
    registry: ModelRegistry | None = None,
    **overrides: Any,
) -> Iterator[Env]:
    db_path = tmp_path / f"ai-{uuid.uuid4().hex}.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    command.upgrade(_alembic_config(url), "head")
    engine = make_engine(url)
    factory = create_session_factory(engine)
    values: dict[str, Any] = {
        "data_dir": tmp_path / "data",
        "database_url": url,
        "secret_key": secret_key,
        "edition": edition,
        "platform_llm_enabled": True,
        "platform_llm_provider": "groq",
        "platform_llm_model": "gpt-oss-120b",
        "platform_daily_calls": 60,
        "platform_daily_tokens": 180_000,
        "platform_per_org_monthly": 10,
        "platform_per_guest_daily": 1,
        "platform_exceptions_per_request": 2,
        "platform_rpm": 8,
        "platform_max_inflight": 3,
        "platform_max_output_tokens": 700,
    }
    values.update(overrides)
    settings = Settings(_env_file=None, **values)  # type: ignore[arg-type]
    adapter_factory = FakeFactory()
    service = AISettingsService(
        factory,
        settings,
        registry=registry,
        adapter_factory=adapter_factory,
        local_probe=local_probe,
    )
    app = create_app()
    app.state.ai_settings_service = service
    with TestClient(app) as client:
        env = Env(
            app=app,
            client=client,
            service=service,
            adapter_factory=adapter_factory,
            session_factory=factory,
            settings=settings,
            local_probe=local_probe,
        )
        try:
            yield env
        finally:
            app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture
def self_host(tmp_path: Path) -> Iterator[Env]:
    with _env(tmp_path) as env:
        yield env


def _put(client: TestClient, **body: Any) -> Any:
    return client.put("/api/v1/settings/ai", json=body)


def _rows(env: Env, org_id: str = DEFAULT_ORG_ID) -> list[ProviderConfig]:
    with env.session_factory() as session:
        return list(session.scalars(select(ProviderConfig).where(ProviderConfig.org_id == org_id)))


def test_default_settings_are_engine_only_and_include_platform_allowance(
    self_host: Env,
) -> None:
    response = self_host.client.get("/api/v1/settings/ai")
    assert response.status_code == 200
    body = response.json()
    assert body["org_id"] == DEFAULT_ORG_ID
    assert body["edition"] == "self_host"
    assert body["mode"] == "engine_only"
    assert body["provider"] is None
    assert body["model"] is None
    assert body["base_url"] is None
    assert body["has_key"] is False
    assert body["key_hint"] is None
    assert body["tier"] is None
    assert body["smoke_status"] is None
    assert body["smoke_result"] is None
    assert body["monthly_cap_usd"] == 0.0
    assert body["fallback"] is None
    assert body["usage"]["calls"] == 0
    assert body["usage"]["spend_usd"] == 0.0
    assert body["platform"]["enabled"] is True
    assert body["platform"]["provider"] == "groq"
    assert body["platform"]["model"] == "gpt-oss-120b"
    allowance = body["platform"]["allowance"]
    assert allowance == {
        "daily_calls": 60,
        "daily_tokens": 180_000,
        "per_org_monthly": 10,
        "per_guest_daily": 1,
        "rpm": 8,
        "max_inflight": 3,
        "max_output_tokens": 700,
    }
    assert body["platform"]["today"]["calls_used"] == 0
    assert body["platform"]["org_month"]["calls_used"] == 0


def test_viewer_is_forbidden_and_admin_is_allowed(self_host: Env) -> None:
    self_host.as_role("viewer")
    calls = [
        self_host.client.get("/api/v1/settings/ai"),
        _put(self_host.client, mode="engine_only"),
        self_host.client.delete("/api/v1/settings/ai/key"),
        self_host.client.post("/api/v1/settings/ai/test", json={}),
        self_host.client.get("/api/v1/settings/ai/models"),
        self_host.client.get("/api/v1/settings/ai", headers={"X-Role": "owner"}),
    ]
    for response in calls:
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
    assert _rows(self_host) == []

    self_host.as_role("admin")
    assert self_host.client.get("/api/v1/settings/ai").status_code == 200
    put = _put(self_host.client, mode="engine_only")
    assert put.status_code == 200
    assert put.json()["mode"] == "engine_only"

    self_host.as_role("preparer")
    assert self_host.client.get("/api/v1/settings/ai").status_code == 403


def test_owner_sets_groq_key_encrypted_and_key_is_never_returned(
    self_host: Env,
) -> None:
    response = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
        monthly_cap_usd=12.5,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "api"
    assert body["provider"] == "groq"
    assert body["model"] == "gpt-oss-120b"
    assert body["tier"] == "compatible_warning"  # P3-04 measured, 2027-01-02 (report committed)
    assert body["has_key"] is True
    assert body["key_hint"] == "\u20267f2a"
    assert body["monthly_cap_usd"] == 12.5
    assert "api_key" not in body
    assert "api_key_enc" not in body
    assert API_KEY not in response.text

    rows = _rows(self_host)
    assert len(rows) == 1
    row = rows[0]
    assert row.mode == "api"
    assert row.provider == "groq"
    assert row.model_id == "gpt-oss-120b"
    assert row.api_key_enc is not None
    assert row.api_key_enc.startswith("v1.")
    assert API_KEY not in row.api_key_enc
    assert decrypt_secret(row.api_key_enc, SECRET_KEY) == API_KEY
    assert row.key_hint == "\u20267f2a"

    get = self_host.client.get("/api/v1/settings/ai")
    assert get.status_code == 200
    assert get.json()["key_hint"] == "\u20267f2a"
    assert "api_key" not in get.json()
    assert API_KEY not in get.text

    # A PUT without a key keeps the stored key and the masked hint.
    keep = _put(self_host.client, mode="api", provider="groq", model="gpt-oss-120b")
    assert keep.status_code == 200
    assert keep.json()["has_key"] is True
    assert keep.json()["key_hint"] == "\u20267f2a"
    assert keep.json()["monthly_cap_usd"] == 12.5
    assert API_KEY not in keep.text
    assert decrypt_secret(_rows(self_host)[0].api_key_enc or "", SECRET_KEY) == API_KEY

    replacement = "gsk_replacement_secret_key_99ab"
    replaced = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-20b",
        api_key=replacement,
    )
    assert replaced.status_code == 200
    assert replaced.json()["key_hint"] == "\u202699ab"
    assert replacement not in replaced.text
    assert API_KEY not in replaced.text
    assert decrypt_secret(_rows(self_host)[0].api_key_enc or "", SECRET_KEY) == replacement

    deleted = self_host.client.delete("/api/v1/settings/ai/key")
    assert deleted.status_code == 200
    assert deleted.json()["has_key"] is False
    assert deleted.json()["key_hint"] is None
    assert deleted.json()["mode"] == "api"
    assert deleted.json()["model"] == "gpt-oss-20b"
    assert replacement not in deleted.text
    row = _rows(self_host)[0]
    assert row.api_key_enc is None
    assert row.key_hint is None

    # The key is not carried across a provider change either.
    _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-20b",
        api_key=replacement,
    )
    switched = _put(
        self_host.client,
        mode="api",
        provider="openai_compat",
        model="gateway-model",
        base_url="http://127.0.0.1:8080/v1",
    )
    assert switched.status_code == 200
    assert switched.json()["has_key"] is False
    assert switched.json()["key_hint"] is None
    assert switched.json()["base_url"] == "http://127.0.0.1:8080/v1"


def test_engine_only_clears_provider_and_preserves_the_spend_cap(
    self_host: Env,
) -> None:
    # An unknown Groq id is rejected before anything is stored.
    bad = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-4",
        api_key=API_KEY,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "unsupported_model"
    assert _rows(self_host) == []

    configured = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
        monthly_cap_usd=7.5,
    )
    assert configured.status_code == 200

    cleared = _put(self_host.client, mode="engine_only")
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["mode"] == "engine_only"
    assert body["provider"] is None
    assert body["model"] is None
    assert body["has_key"] is False
    assert body["key_hint"] is None
    assert body["monthly_cap_usd"] == 7.5
    assert body["fallback"] is None
    rows = _rows(self_host)
    assert len(rows) == 1
    assert rows[0].mode == "engine_only"
    assert rows[0].provider is None
    assert rows[0].api_key_enc is None


def test_fallback_provider_is_encrypted_and_removed_with_the_keys(
    self_host: Env,
) -> None:
    fallback_key = "sk-fallback-local-key-5678"
    response = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
        monthly_cap_usd=5,
        fallback={
            "provider": "openai_compat",
            "model": "my-gateway-model",
            "base_url": "http://127.0.0.1:8080/v1/",
            "api_key": fallback_key,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["fallback"]["mode"] == "api"
    assert body["fallback"]["provider"] == "openai_compat"
    assert body["fallback"]["model"] == "my-gateway-model"
    assert body["fallback"]["base_url"] == "http://127.0.0.1:8080/v1"
    assert body["fallback"]["has_key"] is True
    assert body["fallback"]["key_hint"] == "\u20265678"
    assert body["fallback"]["tier"] == "unverified"
    assert API_KEY not in response.text
    assert fallback_key not in response.text

    rows = {row.is_fallback: row for row in _rows(self_host)}
    assert set(rows) == {False, True}
    assert rows[False].api_key_enc is not None
    assert decrypt_secret(rows[False].api_key_enc, SECRET_KEY) == API_KEY
    assert rows[True].api_key_enc is not None
    assert decrypt_secret(rows[True].api_key_enc, SECRET_KEY) == fallback_key
    assert fallback_key not in rows[True].api_key_enc

    # An empty (or missing) fallback on a later PUT clears the fallback row.
    without_fallback = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
    )
    assert without_fallback.status_code == 200
    assert without_fallback.json()["fallback"] is None
    assert without_fallback.json()["has_key"] is True
    assert {row.is_fallback for row in _rows(self_host)} == {False}
    assert API_KEY not in without_fallback.text


def test_self_host_local_mode_and_validation(self_host: Env) -> None:
    local = _put(
        self_host.client,
        mode="local",
        model="qwen3:8b",
        monthly_cap_usd=0,
    )
    assert local.status_code == 200
    body = local.json()
    assert body["mode"] == "local"
    assert body["provider"] == "ollama"
    assert body["model"] == "qwen3-8b"
    assert body["base_url"] == "http://127.0.0.1:11434"
    assert body["tier"] == "unverified"
    assert body["has_key"] is False

    unknown_tag = _put(self_host.client, mode="local", model="custom-local:3b")
    assert unknown_tag.status_code == 200
    assert unknown_tag.json()["model"] == "custom-local:3b"
    assert unknown_tag.json()["tier"] == "unverified"

    bad_ollama_url = _put(
        self_host.client,
        mode="local",
        model="qwen3:8b",
        base_url="http://10.0.0.5:11434",
    )
    assert bad_ollama_url.status_code == 422
    assert bad_ollama_url.json()["error"]["code"] == "invalid_base_url"

    bad_gateway_url = _put(
        self_host.client,
        mode="api",
        provider="openai_compat",
        model="gateway-model",
        base_url="http://169.254.169.254/latest",
    )
    assert bad_gateway_url.status_code == 422
    assert bad_gateway_url.json()["error"]["code"] == "invalid_base_url"

    cases: list[tuple[dict[str, Any], str]] = [
        (
            {"mode": "api", "provider": "groq", "model": "gpt-oss-120b", "base_url": "http://x"},
            "invalid_settings",
        ),
        ({"mode": "api", "provider": "groq"}, "invalid_settings"),
        ({"mode": "api", "provider": "mistral", "model": "x"}, "invalid_settings"),
        (
            {"mode": "api", "provider": "groq", "model": "gpt-oss-120b", "monthly_cap_usd": -1},
            "invalid_settings",
        ),
        ({"mode": "local", "provider": "groq", "model": "qwen3:8b"}, "invalid_settings"),
        (
            {
                "mode": "api",
                "provider": "groq",
                "model": "gpt-oss-120b",
                "fallback": {"mode": "engine_only"},
            },
            "invalid_settings",
        ),
    ]
    for payload, code in cases:
        result = _put(self_host.client, **payload)
        assert result.status_code == 422, payload
        assert result.json()["error"]["code"] == code, payload

    # Validation errors never echo a submitted write-only key.
    missing_mode = self_host.client.put(
        "/api/v1/settings/ai",
        json={"provider": "groq", "api_key": API_KEY},
    )
    assert missing_mode.status_code == 422
    assert missing_mode.json()["error"]["code"] == "validation_error"
    assert API_KEY not in missing_mode.text

    extra = self_host.client.put(
        "/api/v1/settings/ai",
        json={"mode": "engine_only", "api_key": API_KEY, "unexpected": 1},
    )
    assert extra.status_code == 422
    assert extra.json()["error"]["code"] == "validation_error"
    assert API_KEY not in extra.text


def test_hosted_edition_refuses_local_and_custom_models(tmp_path: Path) -> None:
    probe = FakeProbe()
    with _env(tmp_path, edition="hosted", local_probe=probe) as env:
        initial = env.client.get("/api/v1/settings/ai")
        assert initial.status_code == 200
        assert initial.json()["edition"] == "hosted"
        assert initial.json()["monthly_cap_usd"] == 5.0

        local = _put(env.client, mode="local", model="qwen3:8b")
        assert local.status_code == 422
        assert local.json()["error"]["code"] == "local_mode_unavailable"

        custom = _put(
            env.client,
            mode="api",
            provider="openai_compat",
            model="gateway-model",
            base_url="http://127.0.0.1:8080/v1",
        )
        assert custom.status_code == 422
        assert custom.json()["error"]["code"] == "local_mode_unavailable"

        fallback_local = _put(
            env.client,
            mode="api",
            provider="groq",
            model="gpt-oss-120b",
            api_key=API_KEY,
            fallback={"provider": "ollama", "model": "qwen3:8b"},
        )
        assert fallback_local.status_code == 422
        assert fallback_local.json()["error"]["code"] == "local_mode_unavailable"

        test_local = env.client.post(
            "/api/v1/settings/ai/test",
            json={"provider": "ollama", "model": "qwen3:8b"},
        )
        assert test_local.status_code == 422
        assert test_local.json()["error"]["code"] == "local_mode_unavailable"

        saved = _put(env.client, mode="api", provider="groq", model="gpt-oss-120b")
        assert saved.status_code == 200
        assert saved.json()["monthly_cap_usd"] == 5.0
        uncapped = _put(
            env.client,
            mode="api",
            provider="groq",
            model="gpt-oss-120b",
            monthly_cap_usd=0,
        )
        assert uncapped.status_code == 200
        assert uncapped.json()["monthly_cap_usd"] == 0.0

        models = env.client.get("/api/v1/settings/ai/models")
        assert models.status_code == 200
        assert models.json()["local"] == {"enabled": False, "reason": "hosted"}
        assert probe.calls == 0


def test_retired_model_is_rejected(tmp_path: Path) -> None:
    base = get_registry()
    old = base.get("gpt-oss-20b")
    replacement = base.get("gpt-oss-120b")
    retired = replace(old, status="retired", replacement_id=replacement.id)
    registry = ModelRegistry(
        schema_version=base.schema_version,
        models=(retired, replacement),
    )
    with _env(tmp_path, registry=registry) as env:
        response = _put(
            env.client,
            mode="api",
            provider="groq",
            model="gpt-oss-20b",
            api_key=API_KEY,
        )
        assert response.status_code == 422
        error = response.json()["error"]
        assert error["code"] == "model_unavailable"
        assert error["details"]["replacement_id"] == replacement.id


def test_owner_tests_connection_success_and_overrides(self_host: Env) -> None:
    # No configuration yet: a test needs a provider/model.
    missing = self_host.client.post("/api/v1/settings/ai/test", json={})
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "no_model_configured"

    saved = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
    )
    assert saved.status_code == 200

    success = self_host.client.post("/api/v1/settings/ai/test")
    assert success.status_code == 200
    body = success.json()
    assert body["ok"] is True
    assert body["provider"] == "groq"
    assert body["model"] == "gpt-oss-120b"
    assert body["latency_ms"] == 42
    assert body["input_tokens"] == 5
    assert body["output_tokens"] == 3
    assert body["finish_reason"] == "stop"
    assert body["checked_at"]
    assert API_KEY not in success.text
    assert len(self_host.factory.calls) == 1
    target = self_host.factory.calls[0]
    assert target.provider == "groq"
    assert target.model == "gpt-oss-120b"
    assert target.api_key == API_KEY
    assert self_host.factory.closed == 1
    request = self_host.factory.requests[0]
    assert request.max_output_tokens == 64
    assert request.schema_name == "connection_test"
    assert request.json_schema is not None
    assert request.json_schema["required"] == ["ok"]
    system_message = request.messages[0]
    assert system_message.role == "system"
    expected_prompt = render_prompt(
        "connection_test",
        {"schema": json.dumps(_CONNECTION_TEST_SCHEMA, separators=(",", ":"), sort_keys=True)},
    )
    assert system_message.content == expected_prompt.text
    assert "{{schema}}" not in system_message.content

    # An override tests a different key/model without changing what is stored.
    override_key = "gsk_override_test_key_01cd"
    override = self_host.client.post(
        "/api/v1/settings/ai/test",
        json={"model": "gpt-oss-20b", "api_key": override_key},
    )
    assert override.status_code == 200
    assert override.json()["model"] == "gpt-oss-20b"
    assert override_key not in override.text
    assert self_host.factory.calls[-1].api_key == override_key
    assert self_host.factory.calls[-1].model == "gpt-oss-20b"
    stored = self_host.client.get("/api/v1/settings/ai").json()
    assert stored["model"] == "gpt-oss-120b"
    assert stored["key_hint"] == "\u20267f2a"

    # Testing an unsaved provider does not persist anything.
    unsaved = self_host.client.post(
        "/api/v1/settings/ai/test",
        json={"provider": "groq", "model": "gpt-oss-20b", "api_key": override_key},
    )
    assert unsaved.status_code == 200
    assert self_host.client.get("/api/v1/settings/ai").json()["model"] == "gpt-oss-120b"

    # A local test resolves the registry tag to the canonical model id.
    local = self_host.client.post(
        "/api/v1/settings/ai/test",
        json={"provider": "ollama", "model": "qwen3:8b"},
    )
    assert local.status_code == 200
    local_target = self_host.factory.calls[-1]
    assert local_target.provider == "ollama"
    assert local_target.model == "qwen3-8b"
    assert local_target.api_key is None

    # Missing key for Groq is reported before any adapter is called.
    calls_before = len(self_host.factory.calls)
    self_host.client.delete("/api/v1/settings/ai/key")
    no_key = self_host.client.post("/api/v1/settings/ai/test")
    assert no_key.status_code == 422
    assert no_key.json()["error"]["code"] == "api_key_missing"
    assert len(self_host.factory.calls) == calls_before


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("invalid_key", 422),
        ("quota_exhausted", 429),
        ("model_unavailable", 422),
        ("network_error", 503),
        ("timeout", 504),
        ("rate_limited", 429),
        ("provider_unavailable", 503),
        ("invalid_request", 422),
        ("invalid_response", 422),
        ("invalid_base_url", 422),
        ("unsupported_model", 422),
    ],
)
def test_provider_test_errors_are_distinct_and_redacted(
    self_host: Env, code: str, status: int
) -> None:
    saved = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
    )
    assert saved.status_code == 200
    leaked = f"provider said rejected credential {API_KEY} at upstream"
    self_host.factory.outcomes = [LLMError(code, leaked)]
    response = self_host.client.post("/api/v1/settings/ai/test")
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    assert error["details"]["provider"] == "groq"
    assert error["details"]["model"] == "gpt-oss-120b"
    assert API_KEY not in response.text
    assert "***" in error["message"]
    assert self_host.factory.closed == 1


def test_distinct_test_error_codes_cover_invalid_key_quota_and_unreachable(
    self_host: Env,
) -> None:
    _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
    )
    seen: dict[str, int] = {}
    for code in ("invalid_key", "quota_exhausted", "network_error", "timeout"):
        self_host.factory.outcomes = [LLMError(code, f"simulated {code}")]
        response = self_host.client.post("/api/v1/settings/ai/test")
        assert response.json()["error"]["code"] == code
        seen[code] = response.status_code
    assert seen["invalid_key"] == 422
    assert seen["quota_exhausted"] == 429
    assert seen["network_error"] == 503
    assert seen["timeout"] == 504
    assert len(set(seen)) == 4


def test_unreadable_stored_key_reports_key_unreadable(self_host: Env) -> None:
    _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
    )
    wrong_secret = generate_secret_key()
    wrong_settings = Settings(
        _env_file=None,
        data_dir=self_host.settings.data_dir,
        database_url=self_host.settings.database_url,
        secret_key=wrong_secret,
    )
    wrong_service = AISettingsService(
        self_host.session_factory,
        wrong_settings,
        adapter_factory=self_host.factory,
    )
    self_host.app.state.ai_settings_service = wrong_service
    response = self_host.client.post("/api/v1/settings/ai/test")
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "key_unreadable"
    assert API_KEY not in response.text
    assert self_host.factory.calls == []


def test_models_endpoint_lists_registry_entries_and_local_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Use the default probe with a fake Ollama adapter (no network).
    class FakeOllama:
        closed = 0

        def __init__(self, base_url: str, **kwargs: Any) -> None:
            self.base_url = base_url

        async def list_models(self) -> list[str]:
            return ["qwen3:8b", "custom-local:3b"]

        async def show_model(self, name: str) -> OllamaModelInfo:
            if name == "qwen3:8b":
                return OllamaModelInfo(
                    name=name,
                    parameter_size="8.0B",
                    parameters_total_b=8.0,
                    context_tokens=131_072,
                    tool_calling=True,
                    family="qwen3",
                )
            return OllamaModelInfo(
                name=name,
                parameter_size="3.0B",
                parameters_total_b=3.0,
                context_tokens=8_192,
                tool_calling=False,
                family="custom",
            )

        async def aclose(self) -> None:
            type(self).closed += 1

    monkeypatch.setattr("taxrecon.services.ai_settings.OllamaAdapter", FakeOllama)
    with _env(tmp_path) as env:
        models = env.client.get("/api/v1/settings/ai/models")
        assert models.status_code == 200
        body = models.json()
        ids = {entry["id"] for entry in body["models"]}
        assert {"gpt-oss-120b", "gpt-oss-20b"} <= ids
        assert {"qwen3.5-9b", "qwen3-8b", "qwen2.5-7b", "mistral-nemo-12b"} <= ids
        assert len(body["models"]) >= 8
        for entry in body["models"]:
            assert entry["tier"] in {
                "supported",
                "compatible_warning",
                "unverified",
                "not_supported",
            }
            assert "floor_ok" in entry
            assert "floor_failures" in entry
            assert "display_name" in entry
            assert "price_in_usd_per_mtok" in entry
            assert "verified_on" in entry
        local = body["local"]
        assert local["enabled"] is True
        assert local["available"] is True
        assert local["runtime"] == "ollama"
        assert local["base_url"] == "http://127.0.0.1:11434"
        assert [m["name"] for m in local["models"]] == ["qwen3:8b", "custom-local:3b"]
        known = local["models"][0]
        assert known["registry_id"] == "qwen3-8b"
        assert known["tier"] == "unverified"
        assert known["floor_ok"] is True
        unknown = local["models"][1]
        assert unknown["registry_id"] is None
        assert unknown["tier"] == "not_supported"
        assert unknown["floor_ok"] is False
        assert "params_total_below_7b" in unknown["floor_failures"]
        assert "tool_calling_missing" in unknown["floor_failures"]
        assert FakeOllama.closed == 1


def test_models_endpoint_reports_unavailable_local_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class OfflineOllama:
        closed = 0

        def __init__(self, base_url: str, **kwargs: Any) -> None:
            pass

        async def list_models(self) -> list[str]:
            raise LLMError("network_error", "Ollama is not running")

        async def aclose(self) -> None:
            type(self).closed += 1

    monkeypatch.setattr("taxrecon.services.ai_settings.OllamaAdapter", OfflineOllama)
    with _env(tmp_path) as env:
        response = env.client.get("/api/v1/settings/ai/models")
        assert response.status_code == 200
        local = response.json()["local"]
        assert local["enabled"] is True
        assert local["available"] is False
        assert local["models"] == []
        assert local["error"]["code"] == "network_error"
        assert OfflineOllama.closed == 1


def test_models_endpoint_uses_injected_local_probe(tmp_path: Path) -> None:
    probe = FakeProbe(
        {
            "enabled": True,
            "available": True,
            "runtime": "ollama",
            "base_url": "http://127.0.0.1:11434",
            "models": [{"name": "qwen3:8b", "tier": "unverified"}],
        }
    )
    with _env(tmp_path, local_probe=probe) as env:
        response = env.client.get("/api/v1/settings/ai/models")
        assert response.status_code == 200
        assert response.json()["local"]["models"][0]["name"] == "qwen3:8b"
        assert probe.calls == 1


def test_usage_and_platform_allowance_reflect_ledger_and_quota(
    self_host: Env,
) -> None:
    org_id = self_host.service.ensure_default_org()
    saved = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
        monthly_cap_usd=2.5,
    )
    assert saved.status_code == 200
    now = datetime.now(UTC)
    previous = now - timedelta(days=40)
    with self_host.session_factory() as session:
        session.add_all(
            [
                UsageLedger(
                    id="ledger-1",
                    org_id=org_id,
                    actor_key=f"org:{org_id}",
                    kind="diagnosis",
                    provider="groq",
                    model_id="gpt-oss-120b",
                    input_tokens=1000,
                    output_tokens=500,
                    cost_micro_usd=1_250_000,
                    occurred_at=now,
                ),
                UsageLedger(
                    id="ledger-2",
                    org_id=org_id,
                    actor_key=f"org:{org_id}",
                    kind="diagnosis",
                    provider="groq",
                    model_id="gpt-oss-120b",
                    input_tokens=2000,
                    output_tokens=1000,
                    cost_micro_usd=1_250_000,
                    occurred_at=now,
                ),
                UsageLedger(
                    id="ledger-old",
                    org_id=org_id,
                    actor_key=f"org:{org_id}",
                    kind="diagnosis",
                    provider="groq",
                    model_id="gpt-oss-120b",
                    input_tokens=9999,
                    output_tokens=9999,
                    cost_micro_usd=9_999_999,
                    occurred_at=previous,
                ),
                UsageLedger(
                    id="ledger-guest",
                    org_id=None,
                    guest_session_id="guest-1",
                    actor_key="guest:guest-1",
                    kind="diagnosis",
                    provider="groq",
                    model_id="gpt-oss-120b",
                    input_tokens=10,
                    output_tokens=5,
                    cost_micro_usd=100,
                    occurred_at=now,
                ),
                PlatformQuota(
                    quota_date=now.date(),
                    calls_reserved=1,
                    calls_used=7,
                    tokens_reserved=500,
                    tokens_used=12_345,
                    pending_json=[],
                    updated_at=now,
                ),
            ]
        )
        session.commit()

    response = self_host.client.get("/api/v1/settings/ai")
    assert response.status_code == 200
    body = response.json()
    assert body["usage"]["month"] == now.strftime("%Y-%m")
    assert body["usage"]["calls"] == 2
    assert body["usage"]["input_tokens"] == 3000
    assert body["usage"]["output_tokens"] == 1500
    assert body["usage"]["spend_micro_usd"] == 2_500_000
    assert body["usage"]["spend_usd"] == 2.5
    assert body["usage"]["monthly_cap_micro_usd"] == 2_500_000
    assert body["usage"]["cap_reached"] is True
    assert body["platform"]["today"] == {
        "date": now.date().isoformat(),
        "calls_used": 7,
        "calls_reserved": 1,
        "tokens_used": 12_345,
        "tokens_reserved": 500,
        "pending": 0,
    }
    assert body["platform"]["org_month"] == {
        "month": now.strftime("%Y-%m"),
        "calls_used": 2,
    }


def test_settings_are_scoped_per_organisation(self_host: Env) -> None:
    other_org = "org-other"
    with self_host.session_factory() as session:
        session.add(
            Org(
                id=other_org,
                name="Other Org",
                slug="other-org",
                kind="customer",
            )
        )
        session.commit()
    self_host.as_role("owner", org_id=other_org)
    saved = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
    )
    assert saved.status_code == 200
    assert saved.json()["org_id"] == other_org

    self_host.as_role("owner")
    default_settings = self_host.client.get("/api/v1/settings/ai").json()
    assert default_settings["org_id"] == DEFAULT_ORG_ID
    assert default_settings["mode"] == "engine_only"
    assert default_settings["has_key"] is False

    self_host.as_role("owner", org_id=other_org)
    other_settings = self_host.client.get("/api/v1/settings/ai").json()
    assert other_settings["mode"] == "api"
    assert other_settings["key_hint"] == "\u20267f2a"
    assert len(_rows(self_host, other_org)) == 1
    assert len(_rows(self_host, DEFAULT_ORG_ID)) == 0


def test_response_never_contains_write_only_key_in_json_dumps(self_host: Env) -> None:
    response = _put(
        self_host.client,
        mode="api",
        provider="groq",
        model="gpt-oss-120b",
        api_key=API_KEY,
    )
    payload = json.loads(response.text)
    assert API_KEY not in json.dumps(payload)
    assert "api_key" not in payload
    assert "api_key_enc" not in payload
