"""Gate runner and report tests (P3-03, doc 03 §10, plan 05 §18.2)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from taxrecon.agents.schemas import DIAGNOSIS_LABELS
from taxrecon.gate import (
    GateError,
    load_gate_cases,
    render_gate_case,
    report_filename,
    run_gate,
    safe_component,
    write_gate_report,
)
from taxrecon.llm.base import (
    LLMError,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from taxrecon.llm.registry import GateResult

ROOT = Path(__file__).resolve().parents[2]

EXPECTED_GATE_RESULT_KEYS = {
    "gold_set_version",
    "schema_valid",
    "accuracy",
    "abstain",
    "citation",
    "median_latency_ms",
    "cost_per_100",
}


def gate_lookup() -> dict[str, tuple[str, list[str], str]]:
    lookup: dict[str, tuple[str, list[str], str]] = {}
    for case in load_gate_cases():
        rendered, ev_ids, expected = render_gate_case(case)
        lookup[rendered.text] = (expected, list(ev_ids), str(case["name"]))
    return lookup


def _wrong_label(expected: str) -> str:
    return next(item for item in DIAGNOSIS_LABELS if item != expected)


def _insufficient_names() -> list[str]:
    return [
        str(case["name"])
        for case in load_gate_cases()
        if str(case["labels"][0]["cause"]) == "insufficient_evidence"
    ]


def _handler(
    *,
    wrong: frozenset[str] = frozenset(),
    invalid: frozenset[str] = frozenset(),
    repair_succeeds: bool = True,
    hallucinate: frozenset[str] = frozenset(),
    error_cases: frozenset[str] = frozenset(),
) -> Any:
    lookup = gate_lookup()
    calls: dict[str, int] = {}

    def handler(req: LLMRequest) -> LLMResponse:
        prompt = req.messages[0].content
        expected, ev_ids, name = lookup[prompt]
        calls[prompt] = calls.get(prompt, 0) + 1
        if name in error_cases:
            raise LLMError("timeout", "the provider timed out", retryable=True)
        is_repair = len(req.messages) > 2
        if name in invalid and (not is_repair or not repair_succeeds):
            return LLMResponse(
                text="definitely not json",
                parsed=None,
                input_tokens=25,
                output_tokens=10,
                finish_reason="stop",
                latency_ms=5,
            )
        label = expected
        if name in wrong:
            label = _wrong_label(expected)
        if name in hallucinate:
            cited = ["EV-deadbeef00"]
        else:
            cited = ev_ids[:2] if len(ev_ids) >= 2 else ev_ids
        payload = {
            "label": label,
            "confidence": 0.9,
            "explanation": "Evidence-cited diagnosis for the annotated exception.",
            "cited_evidence_ids": cited,
        }
        return LLMResponse(
            text=json.dumps(payload),
            parsed=payload,
            input_tokens=25,
            output_tokens=10,
            finish_reason="stop",
            latency_ms=5,
        )

    return handler


class GateFakeProvider:
    def __init__(self, behavior: Any) -> None:
        self.behavior = behavior
        self.name = "fake"
        self.requests: list[LLMRequest] = []

    async def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        outcome = self.behavior(req)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def list_models(self) -> list[str]:
        return ["fake-model"]

    async def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, reachable=True)


def _run(behavior: Any, **kwargs: Any):
    provider = GateFakeProvider(behavior)
    report = asyncio.run(
        run_gate(
            provider,
            model="fake-model",
            provider_name="fake",
            gold_path=None,
            **kwargs,
        )
    )
    return provider, report


def test_perfect_fake_meets_all_bars_and_carries_every_18_2_metric() -> None:
    _provider, report = _run(_handler(), price_in_usd_per_mtok=0.5, price_out_usd_per_mtok=1.5)
    assert report.meets_bar is True
    assert report.total == 80
    assert report.schema_valid_count == 80
    assert report.schema_valid_first_count == 80
    assert report.accuracy_count == 80
    assert report.abstain_count == 10
    assert report.abstain_total == 10
    assert report.citation_count == 80
    assert report.citations_stripped == 0
    assert report.cost_known is True
    assert report.cost_per_100 == pytest.approx(0.00275)
    assert report.median_latency_ms == 5.0
    assert report.input_tokens == 2000
    assert report.output_tokens == 800
    assert report.gold_set_version == "gold-v2"
    assert len(report.gold_set_sha256) == 64

    mapping = report.to_mapping()
    for metric in (
        "schema_valid",
        "accuracy",
        "abstain",
        "citation",
        "median_latency_ms",
        "cost_per_100",
        "gold_set_version",
        "date",
        "meets_bar",
        "total",
        "usage",
        "engine_version",
        "prompt_version",
        "checked_at",
    ):
        assert metric in mapping
    assert mapping["total"] == 80
    assert len(mapping["cases"]) == 80
    assert set(mapping["gate_result"]) == EXPECTED_GATE_RESULT_KEYS


def test_gate_result_block_round_trips_through_the_registry_contract() -> None:
    _provider, report = _run(_handler())
    gate = report.gate_result()
    assert set(gate) == EXPECTED_GATE_RESULT_KEYS
    parsed = GateResult(**gate)  # type: ignore[arg-type]
    assert parsed.meets_bar() is True


def test_report_is_written_to_the_models_folder_with_gold_version_and_date(
    tmp_path: Path,
) -> None:
    _provider, report = _run(_handler())
    written = write_gate_report(report, reports_dir=tmp_path)
    assert written.parent == tmp_path
    assert written.name == report_filename(report.provider, report.model_id, report.date)
    assert written.name.startswith("fake-fake-model-")
    assert written.suffix == ".json"
    payload = json.loads(written.read_text(encoding="utf-8"))
    assert payload["gold_set_version"] == "gold-v2"
    assert payload["date"] == report.date
    assert payload["meets_bar"] is True
    assert payload["gate_result"]["gold_set_version"] == "gold-v2"


def test_report_filename_sanitizes_provider_and_model() -> None:
    assert safe_component("Meta/Llama 3.1") == "meta-llama-3.1"
    assert report_filename("groq", "openai/gpt-oss-120b", "20270102") == (
        "groq-openai-gpt-oss-120b-20270102.json"
    )
    assert safe_component("///") == "model"


def test_below_bar_when_accuracy_fails() -> None:
    names = [str(case["name"]) for case in load_gate_cases()[:13]]
    _provider, report = _run(_handler(wrong=frozenset(names)))
    assert report.accuracy_count == 80 - 13
    assert report.meets_bar is False


def test_repair_retry_counts_toward_schema_valid() -> None:
    _provider, report = _run(_handler(invalid=frozenset({"diag_duplicate_register_exact"})))
    assert report.schema_valid_count == 80
    assert report.schema_valid_first_count == 79
    repaired = [case for case in report.cases if case.repaired]
    assert [case.name for case in repaired] == ["diag_duplicate_register_exact"]
    assert report.accuracy_count == 80


def test_repair_still_failing_drops_below_the_schema_bar() -> None:
    _provider, report = _run(
        _handler(invalid=frozenset({"diag_duplicate_register_exact"}), repair_succeeds=False)
    )
    assert report.schema_valid_count == 79
    assert report.gate_result()["schema_valid"] == pytest.approx(0.9875)
    assert report.meets_bar is False


def test_abstain_bar_boundary_is_80_percent() -> None:
    names = _insufficient_names()
    assert len(names) == 10
    _ok_provider, ok_report = _run(_handler(wrong=frozenset(names[:2])))
    assert ok_report.abstain_count == 8
    assert ok_report.gate_result()["abstain"] == pytest.approx(0.8)
    assert ok_report.meets_bar is True

    _low_provider, low_report = _run(_handler(wrong=frozenset(names[:3])))
    assert low_report.abstain_count == 7
    assert low_report.gate_result()["abstain"] == pytest.approx(0.7)
    assert low_report.meets_bar is False


def test_citation_bar_is_100_percent() -> None:
    _provider, report = _run(_handler(hallucinate=frozenset({"diag_duplicate_register_exact"})))
    assert report.citation_count == 79
    assert report.citations_stripped == 1
    assert report.gate_result()["citation"] == pytest.approx(0.9875)
    assert report.meets_bar is False


def test_provider_error_records_code_and_does_not_trigger_repair() -> None:
    provider, report = _run(_handler(error_cases=frozenset({"diag_duplicate_register_exact"})))
    assert report.schema_valid_count == 79
    errors = {case.name: case.error for case in report.cases if case.error}
    assert errors == {"diag_duplicate_register_exact": "timeout"}
    assert len(provider.requests) == 80  # no repair attempt for provider failures


def test_cost_is_reported_as_unknown_without_registry_prices() -> None:
    _provider, report = _run(_handler())
    assert report.cost_known is False
    assert report.cost_per_100 == 0.0
    assert "no price recorded" in report.to_mapping()["cost_basis"]


def test_gold_set_drift_aborts_the_gate(tmp_path: Path) -> None:
    drifted = tmp_path / "gold-drifted.jsonl"
    drifted.write_text(
        json.dumps(
            {
                "name": "diag_bogus",
                "kind": "diagnosis",
                "split": "train",
                "labels": [{"line": "r1", "cause": "bogus_cause"}],
                "register": [],
                "gstr2b": [],
                "expected_pairs": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    provider = GateFakeProvider(_handler())
    with pytest.raises(GateError) as raised:
        asyncio.run(run_gate(provider, model="fake-model", provider_name="fake", gold_path=drifted))
    assert raised.value.code == "gold_set_drift"


def test_cli_unknown_model_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    from taxrecon.cli import main

    rc = main(["gate", "run", "--model", f"no-such-model-{uuid4().hex[:8]}", "--no-write"])
    assert rc == 2
    assert "unknown_model" in capsys.readouterr().err


def test_cli_gate_run_writes_the_report_and_exits_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import taxrecon.cli as cli

    def fake_build(args: Any, entry: Any):
        return GateFakeProvider(_handler()), None

    monkeypatch.setattr(cli, "_build_adapter", fake_build)
    rc = cli.main(
        [
            "gate",
            "run",
            "--model",
            "gpt-oss-120b",
            "--reports-dir",
            str(tmp_path),
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    written = list(tmp_path.glob("groq-gpt-oss-120b-*.json"))
    assert len(written) == 1
    payload = json.loads(written[0].read_text(encoding="utf-8"))
    assert payload["model"] == "gpt-oss-120b"
    assert payload["provider"] == "groq"
    assert payload["meets_bar"] is True
    assert payload["gate_result"]["gold_set_version"] == "gold-v2"
    assert json.loads(out)["model"] == "gpt-oss-120b"


def test_cli_gate_run_exits_1_below_the_bars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import taxrecon.cli as cli

    wrong_names = {str(case["name"]) for case in load_gate_cases()[:13]}

    def fake_build(args: Any, entry: Any):
        return GateFakeProvider(_handler(wrong=frozenset(wrong_names))), None

    monkeypatch.setattr(cli, "_build_adapter", fake_build)
    rc = cli.main(["gate", "run", "--model", "gpt-oss-120b", "--reports-dir", str(tmp_path)])
    assert rc == 1


def test_run_gate_cli_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    spec = importlib.util.spec_from_file_location("run_gate", str(ROOT / "evals" / "run_gate.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["run_gate"] = module
    spec.loader.exec_module(module)
    with pytest.raises(SystemExit) as raised:
        module.main(["--help"])
    assert raised.value.code == 0
    out = capsys.readouterr().out
    assert "diagnosis gate" in out


def test_delay_between_cases_sleeps_between_but_not_after_the_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio as gate_asyncio

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(gate_asyncio, "sleep", fake_sleep)
    _provider, report = _run(_handler(), delay_between_cases=5.0)
    assert report.meets_bar is True
    assert len(sleeps) == report.total - 1
    assert all(seconds == 5.0 for seconds in sleeps)
