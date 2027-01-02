"""Provider interface, registry validation and floor check (plan 05 P2-01)."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from taxrecon.llm.base import (
    ChatMessage,
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from taxrecon.llm.registry import (
    FAIL_ACTIVE_PARAMS,
    FAIL_CONTEXT,
    FAIL_LICENCE,
    FAIL_STRUCTURED,
    FAIL_TOOLS,
    FAIL_TOTAL_PARAMS,
    GATE_BARS,
    ModelCapabilities,
    RegistryError,
    check_floor,
    default_registry_path,
    get_registry,
    load_registry,
    parse_registry,
)


class _FakeProvider:
    name = "fake"

    async def complete(self, req: LLMRequest) -> LLMResponse:
        return LLMResponse(text="ok", input_tokens=3, output_tokens=1, finish_reason="stop")

    async def list_models(self) -> list[str]:
        return ["fake-model"]

    async def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, reachable=True, key_valid=True)


def test_provider_interface_dataclasses_and_protocol() -> None:
    req = LLMRequest(
        model="fake-model",
        messages=[ChatMessage(role="system", content="You are TaxRecon.")],
        json_schema={"type": "object"},
        max_output_tokens=700,
        temperature=0.0,
        timeout_s=30.0,
    )
    assert req.messages[0].role == "system"
    assert req.max_output_tokens == 700

    provider = _FakeProvider()
    assert isinstance(provider, LLMProvider)
    response = asyncio.run(provider.complete(req))
    assert response.text == "ok"
    assert response.input_tokens == 3
    assert asyncio.run(provider.list_models()) == ["fake-model"]
    assert asyncio.run(provider.health()).ok

    health = ProviderHealth(
        ok=False,
        reachable=True,
        key_valid=False,
        quota_remaining={"requests": 0},
        detail="invalid key",
        retry_after_s=12.5,
    )
    assert health.quota_remaining == {"requests": 0}

    err = LLMError("rate_limited", "slow down", retryable=True, retry_after_s=5.0)
    assert err.code == "rate_limited"
    assert err.retryable is True
    assert err.retry_after_s == 5.0


@pytest.mark.parametrize(
    ("overrides", "failure"),
    [
        ({"params_total_b": 6.99}, FAIL_TOTAL_PARAMS),
        ({"params_total_b": None}, FAIL_TOTAL_PARAMS),
        ({"params_total_b": 20.0, "params_active_b": 2.99}, FAIL_ACTIVE_PARAMS),
        ({"context_tokens": 31_999}, FAIL_CONTEXT),
        ({"context_tokens": None}, FAIL_CONTEXT),
        ({"tool_calling": False}, FAIL_TOOLS),
        ({"structured_output": "none"}, FAIL_STRUCTURED),
        ({"structured_output": "free_form"}, FAIL_STRUCTURED),
        ({"licence_commercial_use": False}, FAIL_LICENCE),
    ],
)
def test_floor_check_rejects_below_requirements(overrides: dict[str, Any], failure: str) -> None:
    values: dict[str, Any] = {
        "params_total_b": 8.0,
        "params_active_b": None,
        "context_tokens": 128_000,
        "tool_calling": True,
        "structured_output": "json_schema",
    }
    values.update(overrides)
    result = check_floor(ModelCapabilities(**values))
    assert not result.ok
    assert failure in result.failures
    assert failure in result.detail


@pytest.mark.parametrize(
    "values",
    [
        {
            "params_total_b": 7.0,
            "params_active_b": None,
            "context_tokens": 32_000,
            "tool_calling": True,
            "structured_output": "json_schema",
        },
        {
            "params_total_b": 20.0,
            "params_active_b": 3.0,
            "context_tokens": 128_000,
            "tool_calling": True,
            "structured_output": "json_object",
        },
    ],
)
def test_floor_check_accepts_boundary_values(values: dict[str, Any]) -> None:
    result = check_floor(ModelCapabilities(**values))
    assert result.ok
    assert result.failures == ()


def test_floor_check_reports_every_failure_at_once() -> None:
    result = check_floor(
        ModelCapabilities(
            params_total_b=3.0,
            params_active_b=2.0,
            context_tokens=8_000,
            tool_calling=False,
            structured_output="none",
            licence_commercial_use=False,
        )
    )
    assert not result.ok
    assert set(result.failures) == {
        FAIL_TOTAL_PARAMS,
        FAIL_ACTIVE_PARAMS,
        FAIL_CONTEXT,
        FAIL_TOOLS,
        FAIL_STRUCTURED,
        FAIL_LICENCE,
    }


def test_committed_registry_validates_gate_outcomes() -> None:
    path = default_registry_path()
    assert path.name == "models.yaml"
    registry = load_registry()
    assert registry.schema_version == 1
    ids = set(registry.ids())
    assert {"gpt-oss-120b", "gpt-oss-20b"} <= ids
    assert {"qwen3.5-9b", "qwen3-8b", "qwen2.5-7b", "mistral-nemo-12b"} <= ids
    groq = [entry for entry in registry if entry.provider == "groq"]
    assert {entry.id for entry in groq} == {"gpt-oss-120b", "gpt-oss-20b"}
    assert all(entry.floor_check().ok for entry in registry)
    # P3-04 (2027-01-02): both Groq candidates were gated on the gold-v2 train
    # diagnosis cases and fell below the bars (accuracy 0.625 / 0.5, abstain
    # 0.3 / 0.1; 20b also schema_valid 0.9125), so they are recorded as
    # compatible_warning with verified_on + gate_result. Ollama candidates
    # stay unverified.
    assert all(entry.tier == "compatible_warning" for entry in groq)
    assert all(entry.gate_result is not None for entry in groq)
    assert all(entry.verified_on == "2027-01-02" for entry in groq)
    by_id = {entry.id: entry for entry in registry}
    assert by_id["gpt-oss-120b"].gate_result is not None
    assert by_id["gpt-oss-120b"].gate_result.accuracy == pytest.approx(0.625)
    assert by_id["gpt-oss-20b"].gate_result is not None
    assert by_id["gpt-oss-20b"].gate_result.schema_valid == pytest.approx(0.9125)
    assert all(entry.tier == "unverified" for entry in registry if entry.provider != "groq")
    assert all(
        entry.gate_result is None and entry.verified_on is None
        for entry in registry
        if entry.provider != "groq"
    )
    assert registry.get("gpt-oss-120b").api_model_id == "openai/gpt-oss-120b"
    with pytest.raises(KeyError):
        registry.get("missing-model")
    assert get_registry() is get_registry()


def _entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "test-model",
        "display_name": "Test Model",
        "provider": "groq",
        "api_model_id": "vendor/test-model",
        "ollama_tag": None,
        "params_total_b": 20.0,
        "params_active_b": None,
        "context_tokens": 131_072,
        "tool_calling": True,
        "structured_output": "json_schema",
        "licence": "Apache-2.0",
        "licence_commercial_use": True,
        "price_in_usd_per_mtok": 0.0,
        "price_out_usd_per_mtok": 0.0,
        "download_gb": None,
        "hardware_note": None,
        "tier": "unverified",
        "verified_on": None,
        "gate_result": None,
        "status": "active",
        "replacement_id": None,
    }
    entry.update(overrides)
    return entry


def _registry(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": 1, "models": list(entries) or [_entry()]}


def _gate(**overrides: Any) -> dict[str, Any]:
    gate: dict[str, Any] = {
        "gold_set_version": "gold-v2",
        "schema_valid": GATE_BARS["schema_valid"],
        "accuracy": GATE_BARS["accuracy"],
        "abstain": GATE_BARS["abstain"],
        "citation": GATE_BARS["citation"],
        "median_latency_ms": 1200.0,
        "cost_per_100": 0.0,
    }
    gate.update(overrides)
    return gate


def test_parse_registry_accepts_supported_and_compatible_entries() -> None:
    supported = parse_registry(
        _registry(
            _entry(
                tier="supported",
                verified_on="2027-01-01",
                gate_result=_gate(),
            )
        )
    )
    entry = supported.get("test-model")
    assert entry.tier == "supported"
    assert entry.computed_tier() == "supported"
    assert entry.gate_result is not None and entry.gate_result.meets_bar()

    below = parse_registry(
        _registry(
            _entry(
                tier="compatible_warning",
                verified_on="2027-01-01",
                gate_result=_gate(accuracy=0.84),
            )
        )
    )
    assert below.get("test-model").computed_tier() == "compatible_warning"


def test_supported_requires_passing_gate_and_date() -> None:
    with pytest.raises(RegistryError, match="declared tier"):
        parse_registry(_registry(_entry(tier="supported", verified_on="2027-01-01")))
    with pytest.raises(RegistryError, match="declared tier"):
        parse_registry(
            _registry(
                _entry(
                    tier="supported",
                    verified_on="2027-01-01",
                    gate_result=_gate(schema_valid=0.98),
                )
            )
        )
    with pytest.raises(RegistryError, match="gate_result requires verified_on"):
        parse_registry(_registry(_entry(tier="unverified", verified_on=None, gate_result=_gate())))
    with pytest.raises(RegistryError, match="declared tier"):
        parse_registry(_registry(_entry(tier="compatible_warning", gate_result=None)))


def test_floor_failure_requires_not_supported_tier() -> None:
    with pytest.raises(RegistryError, match="declared tier"):
        parse_registry(_registry(_entry(params_total_b=6.9, tier="unverified")))
    registry = parse_registry(_registry(_entry(params_total_b=6.9, tier="not_supported")))
    entry = registry.get("test-model")
    assert not entry.floor_check().ok
    assert FAIL_TOTAL_PARAMS in entry.floor_check().failures


def test_retired_requires_existing_replacement() -> None:
    with pytest.raises(RegistryError, match="replacement_id"):
        parse_registry(_registry(_entry(status="retired")))
    with pytest.raises(RegistryError, match="does not exist"):
        parse_registry(
            _registry(
                _entry(id="old", status="retired", replacement_id="missing"),
                _entry(id="new"),
            )
        )
    with pytest.raises(RegistryError, match="itself"):
        parse_registry(_registry(_entry(id="old", status="retired", replacement_id="old")))
    with pytest.raises(RegistryError, match="retired models"):
        parse_registry(
            _registry(
                _entry(id="one", replacement_id="two"),
                _entry(id="two"),
            )
        )
    registry = parse_registry(
        _registry(
            _entry(id="old", status="retired", replacement_id="new"),
            _entry(id="new"),
        )
    )
    assert registry.get("old").replacement_id == "new"


def test_duplicate_and_malformed_entries_are_rejected() -> None:
    with pytest.raises(RegistryError, match="duplicate model id"):
        parse_registry(_registry(_entry(), _entry()))
    with pytest.raises(RegistryError, match="root must be a mapping"):
        parse_registry([])
    with pytest.raises(RegistryError, match="schema_version"):
        parse_registry({"schema_version": 2, "models": [_entry()]})
    with pytest.raises(RegistryError, match="non-empty list"):
        parse_registry({"schema_version": 1, "models": []})
    with pytest.raises(RegistryError, match="non-empty string"):
        parse_registry(_registry(_entry(id="")))
    with pytest.raises(RegistryError, match="invalid id"):
        parse_registry(_registry(_entry(id="Bad Id")))
    with pytest.raises(RegistryError, match="unsupported provider"):
        parse_registry(_registry(_entry(provider="unknown")))
    with pytest.raises(RegistryError, match="ollama_tag"):
        parse_registry(_registry(_entry(provider="ollama")))
    with pytest.raises(RegistryError, match="api_model_id"):
        parse_registry(_registry(_entry(provider="ollama", ollama_tag="m:7b", api_model_id="x")))
    with pytest.raises(RegistryError, match="expected a boolean"):
        parse_registry(_registry(_entry(tool_calling="yes")))
    with pytest.raises(RegistryError, match="expected an integer"):
        parse_registry(_registry(_entry(context_tokens=128.0)))
    with pytest.raises(RegistryError, match="expected a number"):
        parse_registry(_registry(_entry(params_total_b=True)))
    with pytest.raises(RegistryError, match="unknown tier"):
        parse_registry(_registry(_entry(tier="great")))
    with pytest.raises(RegistryError, match="unknown status"):
        parse_registry(_registry(_entry(status="deleted")))
    with pytest.raises(RegistryError, match="structured_output"):
        parse_registry(_registry(_entry(structured_output="xml")))
    with pytest.raises(RegistryError, match="ISO date"):
        parse_registry(_registry(_entry(verified_on="2027-13-40")))
    with pytest.raises(RegistryError, match="expected a rate"):
        parse_registry(
            _registry(_entry(gate_result=_gate(schema_valid=1.2), verified_on="2027-01-01"))
        )


def test_ollama_entry_requires_only_ollama_tag() -> None:
    registry = parse_registry(
        _registry(
            _entry(
                id="local-model",
                provider="ollama",
                api_model_id=None,
                ollama_tag="qwen3:8b",
                price_in_usd_per_mtok=None,
                price_out_usd_per_mtok=None,
                download_gb=5.0,
            )
        )
    )
    entry = registry.get("local-model")
    assert entry.ollama_tag == "qwen3:8b"
    assert entry.api_model_id is None


def test_load_registry_file_errors_and_custom_path(tmp_path: Path) -> None:
    good = tmp_path / "models.yaml"
    good.write_text(yaml.safe_dump(_registry()), encoding="utf-8")
    assert load_registry(good).ids() == ("test-model",)

    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 1\nmodels: [\n", encoding="utf-8")
    with pytest.raises(RegistryError, match="invalid YAML"):
        load_registry(bad)

    with pytest.raises(RegistryError, match="cannot read"):
        load_registry(tmp_path / "missing.yaml")


ROOT = Path(__file__).resolve().parents[2]


def _load_validate_registry() -> Any:
    spec = importlib.util.spec_from_file_location(
        "validate_registry", str(ROOT / "evals" / "validate_registry.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["validate_registry"] = module
    spec.loader.exec_module(module)
    return module


def test_validate_registry_script_accepts_the_committed_registry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_validate_registry()
    assert module.main([]) == 0
    out = capsys.readouterr().out
    assert "REGISTRY OK" in out
    assert "models" in out


def test_validate_registry_script_rejects_supported_without_gate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad = tmp_path / "bad-supported.yaml"
    bad.write_text(
        yaml.safe_dump(_registry(_entry(tier="supported", verified_on="2027-01-02"))),
        encoding="utf-8",
    )
    module = _load_validate_registry()
    assert module.main(["--path", str(bad)]) == 1
    assert "REGISTRY INVALID" in capsys.readouterr().err


def test_validate_registry_script_rejects_retired_without_replacement(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad = tmp_path / "bad-retired.yaml"
    bad.write_text(
        yaml.safe_dump(_registry(_entry(status="retired"))),
        encoding="utf-8",
    )
    module = _load_validate_registry()
    assert module.main(["--path", str(bad)]) == 1
    assert "REGISTRY INVALID" in capsys.readouterr().err
