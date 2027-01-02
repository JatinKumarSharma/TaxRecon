"""Model registry loader, schema validation and floor check (plan 05 §10.2).

The registry is the authority for model capabilities and compatibility tiers.
Tiers are computed from the floor (doc 03 §3.1) and the recorded gate result
(doc 03 §10); a registry whose declared tier disagrees is rejected, so CI and
start-up fail on a supported entry without a passing gate or a retired entry
without a replacement.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

SCHEMA_VERSION = 1

MIN_TOTAL_PARAMS_B = 7.0
MIN_ACTIVE_PARAMS_B = 3.0
MIN_CONTEXT_TOKENS = 32_000

STRUCTURED_OUTPUT_MODES = frozenset({"json_schema", "json_object", "none"})
STRUCTURED_OUTPUT_FLOOR = frozenset({"json_schema", "json_object"})
TIERS = frozenset({"supported", "compatible_warning", "unverified", "not_supported"})
STATUSES = frozenset({"active", "retired"})
PROVIDERS = frozenset({"groq", "openai_compat", "ollama"})
KNOWN_ADAPTERS = PROVIDERS

# Doc 03 §10: bars a gate result must meet to be labelled supported.
GATE_BARS = {
    "schema_valid": 0.99,
    "accuracy": 0.85,
    "abstain": 0.80,
    "citation": 1.0,
}

FAIL_TOTAL_PARAMS = "params_total_below_7b"
FAIL_ACTIVE_PARAMS = "params_active_below_3b"
FAIL_CONTEXT = "context_below_32k"
FAIL_TOOLS = "tool_calling_missing"
FAIL_STRUCTURED = "structured_output_missing"
FAIL_LICENCE = "licence_not_commercial"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class RegistryError(ValueError):
    """Raised when ``registry/models.yaml`` is malformed or inconsistent."""


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """Capabilities the floor check evaluates (doc 03 §3.1)."""

    params_total_b: float | None
    params_active_b: float | None
    context_tokens: int | None
    tool_calling: bool
    structured_output: str
    licence_commercial_use: bool = True


@dataclass(frozen=True, slots=True)
class FloorCheck:
    """Result of the minimum-requirement check."""

    ok: bool
    failures: tuple[str, ...] = ()

    @property
    def detail(self) -> str:
        return ", ".join(self.failures)


def check_floor(caps: ModelCapabilities) -> FloorCheck:
    """Check the floor of doc 03 §3.1; return every failed requirement."""
    failures: list[str] = []
    if caps.params_total_b is None or caps.params_total_b < MIN_TOTAL_PARAMS_B:
        failures.append(FAIL_TOTAL_PARAMS)
    if caps.params_active_b is not None and caps.params_active_b < MIN_ACTIVE_PARAMS_B:
        failures.append(FAIL_ACTIVE_PARAMS)
    if caps.context_tokens is None or caps.context_tokens < MIN_CONTEXT_TOKENS:
        failures.append(FAIL_CONTEXT)
    if not caps.tool_calling:
        failures.append(FAIL_TOOLS)
    if caps.structured_output not in STRUCTURED_OUTPUT_FLOOR:
        failures.append(FAIL_STRUCTURED)
    if not caps.licence_commercial_use:
        failures.append(FAIL_LICENCE)
    return FloorCheck(ok=not failures, failures=tuple(failures))


@dataclass(frozen=True, slots=True)
class GateResult:
    """Recorded full-gate scores (doc 03 §10)."""

    gold_set_version: str
    schema_valid: float
    accuracy: float
    abstain: float
    citation: float
    median_latency_ms: float
    cost_per_100: float

    def meets_bar(self) -> bool:
        return (
            self.schema_valid >= GATE_BARS["schema_valid"]
            and self.accuracy >= GATE_BARS["accuracy"]
            and self.abstain >= GATE_BARS["abstain"]
            and self.citation >= GATE_BARS["citation"]
        )


@dataclass(frozen=True, slots=True)
class ModelEntry:
    """One registry entry (doc 03 §5, plan 05 §10.2)."""

    id: str
    display_name: str
    provider: str
    api_model_id: str | None
    ollama_tag: str | None
    params_total_b: float
    params_active_b: float | None
    context_tokens: int
    tool_calling: bool
    structured_output: str
    licence: str
    licence_commercial_use: bool
    price_in_usd_per_mtok: float | None
    price_out_usd_per_mtok: float | None
    download_gb: float | None
    hardware_note: str | None
    tier: str
    verified_on: str | None
    gate_result: GateResult | None
    status: str
    replacement_id: str | None

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            params_total_b=self.params_total_b,
            params_active_b=self.params_active_b,
            context_tokens=self.context_tokens,
            tool_calling=self.tool_calling,
            structured_output=self.structured_output,
            licence_commercial_use=self.licence_commercial_use,
        )

    def floor_check(self) -> FloorCheck:
        return check_floor(self.capabilities)

    def computed_tier(self) -> str:
        """Tier implied by the floor and gate record (doc 03 §4, §10)."""
        if not self.floor_check().ok:
            return "not_supported"
        if self.gate_result is not None:
            if self.gate_result.meets_bar():
                return "supported"
            return "compatible_warning"
        return "unverified"


@dataclass(frozen=True, slots=True)
class ModelRegistry:
    """Validated model registry."""

    schema_version: int
    models: tuple[ModelEntry, ...]

    def get(self, model_id: str) -> ModelEntry:
        entry = self.maybe_get(model_id)
        if entry is None:
            raise KeyError(model_id)
        return entry

    def maybe_get(self, model_id: str) -> ModelEntry | None:
        for entry in self.models:
            if entry.id == model_id:
                return entry
        return None

    def ids(self) -> tuple[str, ...]:
        return tuple(entry.id for entry in self.models)

    def active(self) -> tuple[ModelEntry, ...]:
        return tuple(entry for entry in self.models if entry.status == "active")

    def supported(self) -> tuple[ModelEntry, ...]:
        return tuple(
            entry for entry in self.models if entry.status == "active" and entry.tier == "supported"
        )

    def __iter__(self) -> Iterator[ModelEntry]:
        return iter(self.models)


def default_registry_path() -> Path:
    """Resolve ``registry/models.yaml`` from the source tree or installed package."""
    source = Path(__file__).resolve().parents[3] / "registry" / "models.yaml"
    if source.is_file():
        return source
    packaged = Path(__file__).resolve().parents[1] / "registry" / "models.yaml"
    if packaged.is_file():
        return packaged
    return source


def load_registry(path: Path | None = None) -> ModelRegistry:
    """Read and validate a registry YAML file."""
    resolved = path or default_registry_path()
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise RegistryError(f"cannot read model registry {resolved}: {exc}") from exc
    try:
        data: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RegistryError(f"invalid YAML in model registry {resolved}: {exc}") from exc
    return parse_registry(data)


@lru_cache(maxsize=1)
def get_registry() -> ModelRegistry:
    """Load the default registry once per process (fails start-up if invalid)."""
    return load_registry()


def parse_registry(data: object) -> ModelRegistry:
    """Validate raw registry data and compute/check every entry's tier."""
    if not isinstance(data, Mapping):
        raise RegistryError("registry root must be a mapping")
    version = _as_int(data.get("schema_version"), "schema_version")
    if version != SCHEMA_VERSION:
        raise RegistryError(
            f"schema_version: unsupported version {version} (expected {SCHEMA_VERSION})"
        )
    raw_models = data.get("models")
    if not isinstance(raw_models, list) or not raw_models:
        raise RegistryError("models: expected a non-empty list")
    entries: list[ModelEntry] = []
    for index, raw in enumerate(raw_models):
        if not isinstance(raw, Mapping):
            raise RegistryError(f"models[{index}]: expected a mapping")
        entries.append(_parse_entry(raw, f"models[{index}]"))

    by_id: dict[str, ModelEntry] = {}
    for entry in entries:
        if entry.id in by_id:
            raise RegistryError(f"duplicate model id {entry.id!r}")
        by_id[entry.id] = entry

    for entry in entries:
        _validate_entry_consistency(entry, by_id)

    return ModelRegistry(schema_version=version, models=tuple(entries))


def _parse_entry(raw: Mapping[str, Any], where: str) -> ModelEntry:
    entry_id = _as_str(raw.get("id"), f"{where}.id")
    if not _ID_RE.match(entry_id):
        raise RegistryError(f"{where}.id: invalid id {entry_id!r}")
    display_name = _as_str(raw.get("display_name"), f"{where}.display_name")
    provider = _as_str(raw.get("provider"), f"{where}.provider")
    if provider not in PROVIDERS:
        raise RegistryError(f"{where}.provider: unsupported provider {provider!r}")
    api_model_id = _opt_str(raw.get("api_model_id"), f"{where}.api_model_id")
    ollama_tag = _opt_str(raw.get("ollama_tag"), f"{where}.ollama_tag")
    if provider == "ollama":
        if ollama_tag is None:
            raise RegistryError(f"{where}.ollama_tag: required for provider 'ollama'")
        if api_model_id is not None:
            raise RegistryError(f"{where}.api_model_id: not used with provider 'ollama'")
    else:
        if api_model_id is None:
            raise RegistryError(f"{where}.api_model_id: required for provider {provider!r}")
        if ollama_tag is not None:
            raise RegistryError(f"{where}.ollama_tag: not used with provider {provider!r}")

    params_total_b = _as_float(raw.get("params_total_b"), f"{where}.params_total_b")
    if params_total_b <= 0:
        raise RegistryError(f"{where}.params_total_b: must be positive")
    params_active_b = _opt_float(raw.get("params_active_b"), f"{where}.params_active_b")
    if params_active_b is not None and params_active_b <= 0:
        raise RegistryError(f"{where}.params_active_b: must be positive")
    context_tokens = _as_int(raw.get("context_tokens"), f"{where}.context_tokens")
    if context_tokens <= 0:
        raise RegistryError(f"{where}.context_tokens: must be positive")
    tool_calling = _as_bool(raw.get("tool_calling"), f"{where}.tool_calling")
    structured_output = _as_str(raw.get("structured_output"), f"{where}.structured_output")
    if structured_output not in STRUCTURED_OUTPUT_MODES:
        raise RegistryError(
            f"{where}.structured_output: must be one of {sorted(STRUCTURED_OUTPUT_MODES)}"
        )
    licence = _as_str(raw.get("licence"), f"{where}.licence")
    licence_commercial_use = _opt_bool(
        raw.get("licence_commercial_use"), f"{where}.licence_commercial_use", default=True
    )
    price_in = _opt_float(raw.get("price_in_usd_per_mtok"), f"{where}.price_in_usd_per_mtok")
    price_out = _opt_float(raw.get("price_out_usd_per_mtok"), f"{where}.price_out_usd_per_mtok")
    for label, value in (
        ("price_in_usd_per_mtok", price_in),
        ("price_out_usd_per_mtok", price_out),
    ):
        if value is not None and value < 0:
            raise RegistryError(f"{where}.{label}: must be non-negative")
    download_gb = _opt_float(raw.get("download_gb"), f"{where}.download_gb")
    if download_gb is not None and download_gb <= 0:
        raise RegistryError(f"{where}.download_gb: must be positive")
    hardware_note = _opt_str(raw.get("hardware_note"), f"{where}.hardware_note")

    tier = _as_str(raw.get("tier"), f"{where}.tier")
    if tier not in TIERS:
        raise RegistryError(f"{where}.tier: unknown tier {tier!r}")
    status = _as_str(raw.get("status"), f"{where}.status")
    if status not in STATUSES:
        raise RegistryError(f"{where}.status: unknown status {status!r}")
    verified_on = _opt_date(raw.get("verified_on"), f"{where}.verified_on")
    gate_result = _parse_gate(raw.get("gate_result"), f"{where}.gate_result")
    replacement_id = _opt_str(raw.get("replacement_id"), f"{where}.replacement_id")

    return ModelEntry(
        id=entry_id,
        display_name=display_name,
        provider=provider,
        api_model_id=api_model_id,
        ollama_tag=ollama_tag,
        params_total_b=params_total_b,
        params_active_b=params_active_b,
        context_tokens=context_tokens,
        tool_calling=tool_calling,
        structured_output=structured_output,
        licence=licence,
        licence_commercial_use=licence_commercial_use,
        price_in_usd_per_mtok=price_in,
        price_out_usd_per_mtok=price_out,
        download_gb=download_gb,
        hardware_note=hardware_note,
        tier=tier,
        verified_on=verified_on,
        gate_result=gate_result,
        status=status,
        replacement_id=replacement_id,
    )


def _parse_gate(raw: object, where: str) -> GateResult | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise RegistryError(f"{where}: expected a mapping or null")
    gold_set_version = _as_str(raw.get("gold_set_version"), f"{where}.gold_set_version")
    schema_valid = _rate(raw.get("schema_valid"), f"{where}.schema_valid")
    accuracy = _rate(raw.get("accuracy"), f"{where}.accuracy")
    abstain = _rate(raw.get("abstain"), f"{where}.abstain")
    citation = _rate(raw.get("citation"), f"{where}.citation")
    median_latency_ms = _as_non_negative_float(
        raw.get("median_latency_ms"), f"{where}.median_latency_ms"
    )
    cost_per_100 = _as_non_negative_float(raw.get("cost_per_100"), f"{where}.cost_per_100")
    return GateResult(
        gold_set_version=gold_set_version,
        schema_valid=schema_valid,
        accuracy=accuracy,
        abstain=abstain,
        citation=citation,
        median_latency_ms=median_latency_ms,
        cost_per_100=cost_per_100,
    )


def _validate_entry_consistency(entry: ModelEntry, by_id: Mapping[str, ModelEntry]) -> None:
    where = f"models[{entry.id}]"
    if entry.status == "retired":
        if entry.replacement_id is None:
            raise RegistryError(f"{where}: retired model requires replacement_id")
    elif entry.replacement_id is not None:
        raise RegistryError(f"{where}: replacement_id is only valid for retired models")
    if entry.replacement_id is not None:
        if entry.replacement_id == entry.id:
            raise RegistryError(f"{where}: replacement_id cannot point to itself")
        if entry.replacement_id not in by_id:
            raise RegistryError(f"{where}: replacement_id {entry.replacement_id!r} does not exist")
    if entry.gate_result is not None and entry.verified_on is None:
        raise RegistryError(f"{where}: gate_result requires verified_on")
    expected_tier = entry.computed_tier()
    if entry.tier != expected_tier:
        detail = ""
        if not entry.floor_check().ok:
            detail = f" (floor failures: {entry.floor_check().detail})"
        elif expected_tier == "supported" and entry.verified_on is None:
            detail = " (supported requires verified_on)"
        raise RegistryError(
            f"{where}: declared tier {entry.tier!r} does not match computed "
            f"tier {expected_tier!r}{detail}"
        )
    if entry.tier == "supported":
        if entry.gate_result is None or not entry.gate_result.meets_bar():
            raise RegistryError(f"{where}: supported requires a gate_result meeting the bars")
        if entry.verified_on is None:
            raise RegistryError(f"{where}: supported requires verified_on")


def _as_str(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RegistryError(f"{where}: expected a non-empty string")
    return value.strip()


def _opt_str(value: object, where: str) -> str | None:
    if value is None:
        return None
    return _as_str(value, where)


def _as_bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise RegistryError(f"{where}: expected a boolean")
    return value


def _opt_bool(value: object, where: str, *, default: bool) -> bool:
    if value is None:
        return default
    return _as_bool(value, where)


def _as_float(value: object, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RegistryError(f"{where}: expected a number")
    return float(value)


def _opt_float(value: object, where: str) -> float | None:
    if value is None:
        return None
    return _as_float(value, where)


def _as_int(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RegistryError(f"{where}: expected an integer")
    return value


def _as_non_negative_float(value: object, where: str) -> float:
    number = _as_float(value, where)
    if number < 0:
        raise RegistryError(f"{where}: must be non-negative")
    return number


def _rate(value: object, where: str) -> float:
    number = _as_float(value, where)
    if number < 0.0 or number > 1.0:
        raise RegistryError(f"{where}: expected a rate between 0 and 1")
    return number


def _opt_date(value: object, where: str) -> str | None:
    if value is None:
        return None
    text = _as_str(value, where)
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise RegistryError(f"{where}: expected an ISO date (YYYY-MM-DD)") from exc
    return text
