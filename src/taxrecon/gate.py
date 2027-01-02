"""Full model gate runner and report (P3-03, doc 03 §10, plan 05 §18.2).

The gate sends the frozen gold-v2 diagnosis cases (all 80 train cases) through
the diagnosis prompt on one model and measures the bars a model must meet to
be labelled supported:

- schema-valid output **after one repair retry** (doc 03 §8: re-ask once with
  the validation error, then park as ``diagnosis_failed``);
- top-1 diagnosis accuracy vs the gold label (gold causes are mapped to the
  doc 03 §9.1 taxonomy with the same mapping the smoke test uses);
- correct abstention (``insufficient_evidence``) on the insufficient-evidence
  cases;
- citation faithfulness (every cited ``EV-`` id exists in the supplied
  evidence) — a deterministic check, no model involved;
- median latency and estimated cost per 100 diagnoses (reported, no bar).

This module is packaged in the wheel so ``taxrecon-ops gate run --model <id>``
works from an installed build; it runs from a repository checkout (the gold
set and prompts live there). It never writes database rows and never sends the
key anywhere but the configured provider; the report carries codes and counts,
never prompts, raw responses or keys.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import statistics
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import taxrecon
from taxrecon.agents.prompts import render_prompt
from taxrecon.agents.schemas import DIAGNOSIS_OUTPUT_SCHEMA
from taxrecon.agents.smoke import (
    GOLD_CAUSE_TO_LABEL,
    GOLD_SET_REL_PATH,
    GOLD_SET_VERSION,
    SMOKE_RULES_SUMMARY,
    SmokeError,
    build_evidence_table,
    load_gold_diagnosis_cases,
    parse_diagnosis_output,
    taxonomy_text,
)
from taxrecon.llm.base import (
    ChatMessage,
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
)
from taxrecon.llm.registry import GATE_BARS

REPORTS_REL_DIR = "evals/reports/models"

#: Case-level codes recorded by the gate (stable machine vocabulary).
REPAIR_ERROR_CODES = frozenset({"invalid_json", "schema_invalid"})

_SAFE_COMPONENT = re.compile(r"[^a-z0-9._-]+")


class GateError(Exception):
    """Gate infrastructure failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def repo_root(start: Path | None = None) -> Path | None:
    """Locate the repository checkout (the folder holding the gold set)."""
    base = (start or Path(__file__).resolve()).resolve()
    search_from = (base, Path.cwd().resolve()) if start is None else (base,)
    for anchor in search_from:
        for candidate in (anchor, *anchor.parents):
            if (candidate / GOLD_SET_REL_PATH).is_file():
                return candidate
    return None


def gold_set_path(root: Path | None = None) -> Path:
    resolved_root = root or repo_root()
    if resolved_root is None:
        raise GateError(
            "gold_set_missing",
            f"gold set not found from {Path(__file__).resolve()} or {Path.cwd()}; "
            "the gate runs from a repository checkout",
        )
    path = resolved_root / GOLD_SET_REL_PATH
    if not path.is_file():  # pragma: no cover - repo_root already checked this
        raise GateError("gold_set_missing", f"gold set not found at {path}")
    return path


def gold_set_sha256(path: Path | None = None) -> str:
    resolved = path or gold_set_path()
    try:
        return hashlib.sha256(resolved.read_bytes()).hexdigest()
    except OSError as exc:
        raise GateError(
            "gold_set_missing", f"cannot read the gold set at {resolved}: {exc}"
        ) from exc


def load_gate_cases(path: Path | None = None) -> list[Mapping[str, Any]]:
    """Load the diagnosis train cases and verify the gold-cause mapping."""
    try:
        cases = load_gold_diagnosis_cases(path)
    except SmokeError as exc:
        raise GateError(exc.code, exc.message) from exc
    if not cases:
        raise GateError("gold_set_invalid", "the gold set carries no diagnosis cases")
    for case in cases:
        labels = case.get("labels")
        if not isinstance(labels, list) or not labels:
            raise GateError(
                "gold_set_invalid",
                f"gold case {case.get('name')!r} carries no per-line labels",
            )
        for label in labels:
            cause = str(label.get("cause", ""))
            if cause not in GOLD_CAUSE_TO_LABEL:
                raise GateError(
                    "gold_set_drift",
                    f"gold case {case.get('name')!r}: cause {cause!r} has no "
                    "taxonomy mapping; re-check GOLD_CAUSE_TO_LABEL against LABELLING.md",
                )
    return cases


@dataclass(frozen=True, slots=True)
class GateCaseResult:
    """One case's outcome; redacted by construction (codes, not messages)."""

    name: str
    gold_cause: str
    expected: str
    schema_valid: bool
    schema_valid_first: bool
    repaired: bool
    label: str | None
    correct: bool
    abstain: bool | None  # insufficient_evidence cases only
    citations_valid: int
    citations_total: int
    citation_ok: bool
    latency_ms: int
    input_tokens: int
    output_tokens: int
    prompt_hash: str
    error: str | None


@dataclass(frozen=True, slots=True)
class GateReport:
    """Aggregate gate verdict for the gold-v2 diagnosis train split."""

    provider: str
    model_id: str
    gold_set_version: str
    gold_set_sha256: str
    prompt_version: str
    engine_version: str
    checked_at: str
    date: str
    duration_ms: int
    total: int
    schema_valid_first_count: int
    schema_valid_count: int
    accuracy_count: int
    abstain_count: int
    abstain_total: int
    citation_count: int
    citations_stripped: int
    median_latency_ms: float
    cost_per_100: float
    cost_known: bool
    input_tokens: int
    output_tokens: int
    meets_bar: bool
    cases: tuple[GateCaseResult, ...]

    def gate_result(self) -> dict[str, Any]:
        """The exact ``gate_result`` block a registry entry carries (P3-04)."""
        return {
            "gold_set_version": self.gold_set_version,
            "schema_valid": _rate(self.schema_valid_count, self.total),
            "accuracy": _rate(self.accuracy_count, self.total),
            "abstain": _rate(self.abstain_count, self.abstain_total),
            "citation": _rate(self.citation_count, self.schema_valid_count),
            "median_latency_ms": self.median_latency_ms,
            "cost_per_100": self.cost_per_100,
        }

    def to_mapping(self) -> dict[str, Any]:
        gate = self.gate_result()
        return {
            "kind": "gate",
            "provider": self.provider,
            "model": self.model_id,
            "gold_set_version": self.gold_set_version,
            "gold_set_sha256": self.gold_set_sha256,
            "prompt_version": self.prompt_version,
            "engine_version": self.engine_version,
            "checked_at": self.checked_at,
            "date": self.date,
            "duration_ms": self.duration_ms,
            "total": self.total,
            "schema_valid_first_attempt": _rate(self.schema_valid_first_count, self.total),
            "schema_valid_first_count": self.schema_valid_first_count,
            "schema_valid": gate["schema_valid"],
            "schema_valid_count": self.schema_valid_count,
            "accuracy": gate["accuracy"],
            "accuracy_count": self.accuracy_count,
            "abstain": gate["abstain"],
            "abstain_count": self.abstain_count,
            "abstain_total": self.abstain_total,
            "citation": gate["citation"],
            "citation_count": self.citation_count,
            "citations_stripped": self.citations_stripped,
            "median_latency_ms": self.median_latency_ms,
            "cost_per_100": self.cost_per_100,
            "cost_known": self.cost_known,
            "cost_basis": (
                "registry price_in_usd_per_mtok/price_out_usd_per_mtok x provider-reported usage"
                if self.cost_known
                else "no price recorded in the registry for this model; 0.0 reported"
            ),
            "usage": {
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
            },
            "meets_bar": self.meets_bar,
            "gate_result": gate,
            "cases": [
                {
                    "name": case.name,
                    "gold_cause": case.gold_cause,
                    "expected": case.expected,
                    "schema_valid": case.schema_valid,
                    "schema_valid_first_attempt": case.schema_valid_first,
                    "repaired": case.repaired,
                    "label": case.label,
                    "correct": case.correct,
                    "abstain": case.abstain,
                    "citations_valid": case.citations_valid,
                    "citations_total": case.citations_total,
                    "citation_ok": case.citation_ok,
                    "latency_ms": case.latency_ms,
                    "input_tokens": case.input_tokens,
                    "output_tokens": case.output_tokens,
                    "prompt_hash": case.prompt_hash,
                    "error": case.error,
                }
                for case in self.cases
            ],
        }


def _rate(count: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return count / total


def render_gate_case(
    case: Mapping[str, Any],
    *,
    prompt_version: str = "v1",
) -> tuple[Any, list[str], str]:
    """Render the diagnosis prompt for one gate case; return (prompt, ids, expected)."""
    evidence_table, evidence_ids, _targets = build_evidence_table(case)
    gold_cause = str(case["labels"][0].get("cause", ""))
    expected = GOLD_CAUSE_TO_LABEL[gold_cause]
    rendered = render_prompt(
        "diagnosis",
        {
            "taxonomy": taxonomy_text(),
            "rules_summary": SMOKE_RULES_SUMMARY,
            "evidence_table": evidence_table,
            "period": str(case.get("period", "2026-05")),
        },
        version=prompt_version,
    )
    return rendered, evidence_ids, expected


def _repair_request(
    original: LLMRequest,
    previous_text: str,
    error: str,
    *,
    max_output_tokens: int,
) -> LLMRequest:
    truncated = previous_text[:1500]
    repair = ChatMessage(
        role="user",
        content=(
            f"Your previous response failed schema validation ({error}). "
            "Return only the corrected JSON object with keys label, confidence, "
            "explanation and cited_evidence_ids. Do not add commentary."
        ),
    )
    messages = [
        *original.messages,
        ChatMessage(role="assistant", content=truncated),
        repair,
    ]
    return LLMRequest(
        model=original.model,
        messages=messages,
        json_schema=original.json_schema,
        max_output_tokens=max_output_tokens,
        temperature=0.0,
        timeout_s=original.timeout_s,
        schema_name=original.schema_name,
    )


async def _complete(
    provider: LLMProvider, request: LLMRequest
) -> tuple[LLMResponse | None, LLMError | None]:
    try:
        return await provider.complete(request), None
    except LLMError as exc:
        return None, exc


async def run_gate(
    provider: LLMProvider,
    *,
    model: str,
    report_model: str | None = None,
    provider_name: str = "",
    price_in_usd_per_mtok: float | None = None,
    price_out_usd_per_mtok: float | None = None,
    max_output_tokens: int = 1200,
    timeout_s: float = 30.0,
    prompt_version: str = "v1",
    gold_path: Path | None = None,
    now: datetime | None = None,
    monotonic: Any = time.monotonic,
    delay_between_cases: float = 0.0,
) -> GateReport:
    """Run the full gate; never raises for case-level failures."""
    started_total = monotonic()
    checked_at_dt = now or datetime.now(UTC)
    checked_at = checked_at_dt.isoformat()
    date = checked_at_dt.strftime("%Y%m%d")
    path = gold_path or gold_set_path()
    cases = load_gate_cases(path)
    sha256 = gold_set_sha256(path)

    results: list[GateCaseResult] = []
    schema_valid_first = 0
    schema_valid = 0
    accuracy = 0
    abstain_count = 0
    abstain_total = 0
    citation_count = 0
    citations_stripped = 0
    input_tokens = 0
    output_tokens = 0
    total_cost = 0.0
    cost_known = price_in_usd_per_mtok is not None and price_out_usd_per_mtok is not None
    latencies: list[int] = []

    for case_index, case in enumerate(cases):
        rendered, evidence_ids, expected = render_gate_case(case, prompt_version=prompt_version)
        gold_cause = str(case["labels"][0].get("cause", ""))
        if expected == "insufficient_evidence":
            abstain_total += 1
        request = LLMRequest(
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
        started = monotonic()
        response, provider_error = await _complete(provider, request)
        attempt_ms = int((monotonic() - started) * 1000)
        case_in = response.input_tokens if response else 0
        case_out = response.output_tokens if response else 0

        output = None
        error: str | None = None
        repaired = False
        first_valid = False
        if response is not None:
            attempt_ms = response.latency_ms or attempt_ms
            output, error = parse_diagnosis_output(response)
            first_valid = output is not None
            if output is None and error in REPAIR_ERROR_CODES:
                repaired = True
                repair = _repair_request(
                    request,
                    response.text or "",
                    error,
                    max_output_tokens=request.max_output_tokens,
                )
                started_repair = monotonic()
                retry_response, retry_error = await _complete(provider, repair)
                attempt_ms += (
                    retry_response.latency_ms
                    if retry_response
                    else int((monotonic() - started_repair) * 1000)
                )
                if retry_response is not None:
                    case_in += retry_response.input_tokens
                    case_out += retry_response.output_tokens
                    output, error = parse_diagnosis_output(retry_response)
                else:
                    error = retry_error.code if retry_error else "provider_unavailable"
        else:
            error = provider_error.code if provider_error else "provider_unavailable"
        latency_ms = attempt_ms

        schema_ok = output is not None
        schema_valid_first += int(first_valid)
        schema_valid += int(schema_ok)
        supplied = set(evidence_ids)
        cited = output.cited_evidence_ids if output else []
        valid_ids = [id_ for id_ in cited if id_ in supplied]
        citation_ok = schema_ok and len(valid_ids) == len(cited)
        citations_stripped += int(schema_ok and not citation_ok)
        citation_count += int(citation_ok)
        label = output.label if output else None
        correct = bool(output) and label == expected
        accuracy += int(correct)
        abstain: bool | None = None
        if expected == "insufficient_evidence":
            abstain = schema_ok and label == "insufficient_evidence"
            abstain_count += int(abstain)
        input_tokens += case_in
        output_tokens += case_out
        if cost_known:
            assert price_in_usd_per_mtok is not None and price_out_usd_per_mtok is not None
            total_cost += (
                case_in * price_in_usd_per_mtok + case_out * price_out_usd_per_mtok
            ) / 1_000_000
        latencies.append(latency_ms)
        results.append(
            GateCaseResult(
                name=str(case.get("name", "")),
                gold_cause=gold_cause,
                expected=expected,
                schema_valid=schema_ok,
                schema_valid_first=first_valid,
                repaired=repaired,
                label=label,
                correct=correct,
                abstain=abstain,
                citations_valid=len(valid_ids),
                citations_total=len(cited),
                citation_ok=citation_ok,
                latency_ms=latency_ms,
                input_tokens=case_in,
                output_tokens=case_out,
                prompt_hash=rendered.prompt_hash,
                error=error,
            )
        )
        if delay_between_cases > 0 and case_index < len(cases) - 1:
            await asyncio.sleep(delay_between_cases)

    total = len(results)
    median_latency = float(statistics.median(latencies)) if latencies else 0.0
    cost_per_100 = (total_cost / total * 100) if (cost_known and total) else 0.0
    duration_ms = int((monotonic() - started_total) * 1000)
    # Compute meets_bar from the float rates to mirror registry GateResult.
    schema_rate = _rate(schema_valid, total)
    accuracy_rate = _rate(accuracy, total)
    abstain_rate = _rate(abstain_count, abstain_total)
    citation_rate = _rate(citation_count, schema_valid)
    meets_bar = (
        schema_rate >= GATE_BARS["schema_valid"]
        and accuracy_rate >= GATE_BARS["accuracy"]
        and abstain_rate >= GATE_BARS["abstain"]
        and citation_rate >= GATE_BARS["citation"]
    )
    return GateReport(
        provider=provider_name or getattr(provider, "name", "provider"),
        model_id=report_model or model,
        gold_set_version=GOLD_SET_VERSION,
        gold_set_sha256=sha256,
        prompt_version=prompt_version,
        engine_version=taxrecon.__version__,
        checked_at=checked_at,
        date=date,
        duration_ms=duration_ms,
        total=total,
        schema_valid_first_count=schema_valid_first,
        schema_valid_count=schema_valid,
        accuracy_count=accuracy,
        abstain_count=abstain_count,
        abstain_total=abstain_total,
        citation_count=citation_count,
        citations_stripped=citations_stripped,
        median_latency_ms=median_latency,
        cost_per_100=cost_per_100,
        cost_known=cost_known,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        meets_bar=meets_bar,
        cases=tuple(results),
    )


def safe_component(value: str) -> str:
    cleaned = _SAFE_COMPONENT.sub("-", value.lower()).strip("-.")
    return cleaned or "model"


def report_filename(provider: str, model: str, date: str) -> str:
    """``<provider>-<model>-<YYYYMMDD>.json`` with filesystem-safe components."""
    return f"{safe_component(provider)}-{safe_component(model)}-{date}.json"


def default_reports_dir(root: Path | None = None) -> Path:
    resolved_root = root or repo_root()
    if resolved_root is None:
        raise GateError(
            "gold_set_missing",
            "cannot locate the repository checkout for the reports folder; "
            "pass an explicit --reports-dir",
        )
    return resolved_root / REPORTS_REL_DIR


def write_report(mapping: Mapping[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mapping, indent=2) + "\n", encoding="utf-8")
    return path


def write_gate_report(
    report: GateReport,
    reports_dir: Path | None = None,
) -> Path:
    """Write the report to ``<reports_dir>/<provider>-<model>-<date>.json``."""
    directory = reports_dir or default_reports_dir()
    return write_report(
        report.to_mapping(),
        directory / report_filename(report.provider, report.model_id, report.date),
    )


__all__ = [
    "REPAIR_ERROR_CODES",
    "REPORTS_REL_DIR",
    "GateCaseResult",
    "GateError",
    "GateReport",
    "default_reports_dir",
    "gold_set_path",
    "gold_set_sha256",
    "load_gate_cases",
    "render_gate_case",
    "repo_root",
    "report_filename",
    "run_gate",
    "safe_component",
    "write_gate_report",
    "write_report",
]
