"""10-case smoke check for a candidate diagnosis model (P3-02, doc 03 §3.3).

The smoke run sends ten frozen diagnosis exceptions from the gold set through
the diagnosis prompt and scores the answers. It is the first thing a user runs
on their own key (and the deploy gate for a model), so it is cheap: ten small
calls, never more.

Pass criteria (doc 03 §10): schema-valid output in at least 9 of 10 cases and
at least 7 of 10 diagnoses correct. A failing model is shown as Compatible
with warning (doc 03 §4), never auto-promoted.

The ten cases span the main diagnosable causes and are pinned to named gold
cases with an explicit gold-cause -> doc 03 §9.1 taxonomy mapping; a gold-set
edit that breaks the mapping fails loudly (``gold_set_drift``) instead of
silently changing what the smoke test measures.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from taxrecon.agents.prompts import render_prompt
from taxrecon.agents.schemas import (
    DIAGNOSIS_LABELS,
    DIAGNOSIS_OUTPUT_SCHEMA,
    DiagnosisOutput,
    validate_diagnosis_output,
)
from taxrecon.engine.gstin import is_valid
from taxrecon.llm.base import (
    ChatMessage,
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
)

GOLD_SET_VERSION = "gold-v2"
GOLD_SET_REL_PATH = "evals/gold_set/gold-v2.jsonl"
SMOKE_PASS_SCHEMA_VALID = 9
SMOKE_PASS_ACCURATE = 7

#: Gold-v2 cause -> doc 03 §9.1 diagnosis taxonomy. The smoke set uses the
#: cleanest mappings and leaves ``sec_16_4_expired`` and ``tax_head_mismatch``
#: out (no taxonomy label exists for them; they would score against a guessed
#: stand-in). These mappings are re-verified against the loaded gold set.
GOLD_CAUSE_TO_LABEL: dict[str, str] = {
    "duplicate": "duplicate_entry",
    "invalid_gstin": "supplier_gstin_mismatch",
    "pos_or_branch_mismatch": "supplier_gstin_mismatch",
    "rcm": "rcm_entry",
    "sec_17_5_blocked": "blocked_credit_s17_5",
    "sec_16_4_expired": "timing_late_filing",
    "tax_head_mismatch": "value_or_rate_difference",
    "value_or_rate_variance": "value_or_rate_difference",
    "credit_note_unpaired": "one_sided_credit_note",
    "timing_not_filed": "supplier_not_filed",
    "insufficient_evidence": "insufficient_evidence",
}


class SmokeError(Exception):
    """Smoke infrastructure failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class SmokeCase:
    """One frozen smoke case: a named gold-v2 diagnosis exception."""

    gold_name: str
    expected: str


SMOKE_CASES: tuple[SmokeCase, ...] = (
    SmokeCase("diag_duplicate_register_exact", "duplicate_entry"),
    SmokeCase("diag_duplicate_2b_exact", "duplicate_entry"),
    SmokeCase("diag_invalid_gstin_register", "supplier_gstin_mismatch"),
    SmokeCase("diag_invalid_gstin_2b", "supplier_gstin_mismatch"),
    SmokeCase("diag_rcm_register_igst", "rcm_entry"),
    SmokeCase("diag_blocked_motor_vehicle", "blocked_credit_s17_5"),
    SmokeCase("diag_value_var_rate_change", "value_or_rate_difference"),
    SmokeCase("diag_cn_unpaired_register", "one_sided_credit_note"),
    SmokeCase("diag_timing_supplier_absent_s1", "supplier_not_filed"),
    SmokeCase("diag_insufficient_amendment_divergent", "insufficient_evidence"),
)

#: Statutory cheat sheet for the agent, matching the gold labelling rules.
SMOKE_RULES_SUMMARY = (
    "- Section 16(4): ITC for FY 2024-25 invoices is not available in GSTR-3B\n"
    "  filed after 30 Nov 2026 (claim window close).\n"
    "- Reverse-charge (RCM) invoices never qualify for ITC in the buyer's hands.\n"
    "- One-sided credit/debit notes (no counterpart) are never claimable.\n"
    "- Blocked credits (s17(5)) fail ITC eligibility.\n"
    "- Amendments supersede their original document; pair only exact own-keys.\n"
    "- Tax heads (IGST vs CGST+SGST/UTGST) may not swap without consistent\n"
    "  placement-of-supply evidence.\n"
    "- A head swap with same total on a same-PAN different-state GSTIN suggests\n"
    "  a place-of-supply or branch mismatch."
)


@dataclass(frozen=True, slots=True)
class SmokeCaseResult:
    """One case's outcome; redacted by construction (codes, not messages)."""

    name: str
    expected: str
    schema_valid: bool
    citations_valid: int
    label: str | None
    correct: bool
    latency_ms: int
    prompt_hash: str
    error: str | None


@dataclass(frozen=True, slots=True)
class SmokeReport:
    """Aggregate verdict for the 10 cases (stored in ``model_checks``)."""

    provider: str
    model_id: str
    gold_set_version: str
    gold_set_sha256: str
    prompt_version: str
    total: int
    schema_valid: int
    correct: int
    citation_hits: int
    passed: bool
    checked_at: str
    duration_ms: int
    cases: tuple[SmokeCaseResult, ...]

    def to_mapping(
        self,
        *,
        org_id: str | None = None,
        model_check_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model_id,
            "model_check_id": model_check_id,
            "kind": "smoke",
            "org_id": org_id,
            "gold_set_version": self.gold_set_version,
            "gold_set_sha256": self.gold_set_sha256,
            "prompt_version": self.prompt_version,
            "total": self.total,
            "schema_valid": self.schema_valid,
            "correct": self.correct,
            "citation_hits": self.citation_hits,
            "passed": self.passed,
            "smoke_status": "passed" if self.passed else "failed",
            "checked_at": self.checked_at,
            "duration_ms": self.duration_ms,
            "cases": [
                {
                    "name": case.name,
                    "expected": case.expected,
                    "schema_valid": case.schema_valid,
                    "citations_valid": case.citations_valid,
                    "label": case.label,
                    "correct": case.correct,
                    "latency_ms": case.latency_ms,
                    "prompt_hash": case.prompt_hash,
                    "error": case.error,
                }
                for case in self.cases
            ],
        }


def gold_set_path() -> Path:
    """Resolve ``evals/gold_set/gold-v2.jsonl`` from the source tree."""
    path = Path(__file__).resolve().parents[3] / GOLD_SET_REL_PATH
    if not path.is_file():
        raise SmokeError(
            "gold_set_missing",
            f"gold set not found at {path}; the smoke test runs from a repository checkout",
        )
    return path


def gold_set_sha256(path: Path | None = None) -> str:
    return hashlib.sha256((path or gold_set_path()).read_bytes()).hexdigest()


def load_gold_diagnosis_cases(path: Path | None = None) -> list[Mapping[str, Any]]:
    resolved = path or gold_set_path()
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise SmokeError(
            "gold_set_missing",
            f"cannot read the gold set at {resolved}: {exc}",
        ) from exc
    cases: list[Mapping[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SmokeError(
                "gold_set_invalid",
                f"{resolved} line {line_number}: {exc}",
            ) from exc
        if isinstance(case, dict) and case.get("kind") == "diagnosis":
            cases.append(case)
    return cases


@dataclass(frozen=True, slots=True)
class SelectedSmokeCase:
    spec: SmokeCase
    case: Mapping[str, Any]


def smoke_cases(path: Path | None = None) -> tuple[SelectedSmokeCase, ...]:
    """Select the frozen smoke cases from the gold set and check the mapping."""
    gold = {str(case["name"]): case for case in load_gold_diagnosis_cases(path)}
    selected: list[SelectedSmokeCase] = []
    for spec in SMOKE_CASES:
        case = gold.get(spec.gold_name)
        if case is None:
            raise SmokeError(
                "gold_set_missing_case",
                f"smoke case {spec.gold_name!r} is not in the gold set; "
                "re-record the smoke set against the current gold",
            )
        labels = case.get("labels")
        if not isinstance(labels, list) or not labels:
            raise SmokeError(
                "gold_set_invalid",
                f"smoke case {spec.gold_name!r} carries no per-line labels",
            )
        cause = labels[0].get("cause")
        expected = GOLD_CAUSE_TO_LABEL.get(str(cause))
        if expected != spec.expected:
            raise SmokeError(
                "gold_set_drift",
                f"smoke case {spec.gold_name!r}: gold cause {cause!r} maps to "
                f"{expected!r}, expected {spec.expected!r}; re-record the smoke set",
            )
        selected.append(SelectedSmokeCase(spec=spec, case=case))
    return tuple(selected)


def taxonomy_text() -> str:
    """The fixed label list shown to the model (doc 03 §9.1)."""
    return "\n".join(f"- {label}" for label in DIAGNOSIS_LABELS)


def _ev_id(side: str, line_id: str) -> str:
    digest = hashlib.sha256(f"{side}:{line_id}".encode()).hexdigest()
    return f"EV-{digest[:8]}"


def _money(paise: object) -> str:
    if isinstance(paise, bool):
        value = int(paise)
    elif isinstance(paise, int):
        value = paise
    elif isinstance(paise, float) or (
        isinstance(paise, str) and paise.strip().lstrip("-").isdigit()
    ):
        value = int(paise)
    else:
        value = 0
    return f"₹{value / 100:,.2f}"


def _render_line(side: str, line: Mapping[str, Any]) -> tuple[str, list[str]]:
    doc = str(line.get("doc_type", "invoice"))
    gstin = str(line.get("gstin", ""))
    check = "ok" if is_valid(gstin) else "fail"
    ev_id = _ev_id(side, str(line.get("line_id", "")))
    parts = [f"{ev_id} [{side}]"]
    parts.append(f"doc={doc}")
    parts.append(f"gstin={gstin}")
    parts.append(f"check={check}")
    if line.get("invoice_no"):
        parts.append(f"invoice_no={line['invoice_no']}")
    if line.get("invoice_date"):
        parts.append(f"date={line['invoice_date']}")
    if line.get("amendment_of"):
        parts.append(f"amendment_of={line['amendment_of']}")
    if line.get("is_rcm"):
        parts.append("is_rcm=true")
    if line.get("taxable_paise") is not None:
        parts.append(f"taxable={_money(line.get('taxable_paise'))}")
    for head in ("igst_paise", "cgst_paise", "sgst_paise", "cess_paise"):
        if line.get(head) is not None:
            parts.append(f"{head.replace('_paise', '')}={_money(line.get(head))}")
    if line.get("total_paise") is not None:
        parts.append(f"total={_money(line.get('total_paise'))}")
    if line.get("item_description"):
        parts.append(f"item_description={line['item_description']}")
    return " | ".join(parts), [_ev_id(side, str(line.get("line_id", "")))]


def build_evidence_table(case: Mapping[str, Any]) -> tuple[str, list[str], list[str]]:
    """Render the gold case as the evidence table; return (table, ids, targets)."""
    targets = [str(label.get("line")) for label in case.get("labels", [])]
    evidence_ids: list[str] = []
    lines: list[str] = []
    for side in ("register", "gstr2b"):
        for line in case.get(side, []):
            rendered, ids = _render_line(side, line)
            if any(
                str(label.get("line")) == str(line.get("line_id"))
                for label in case.get("labels", [])
            ):
                rendered += " <- EXCEPTION"
            lines.append(rendered)
            evidence_ids.extend(ids)
    if case.get("as_of_date"):
        as_of = f"EV-{hashlib.sha256(b'case:as_of_date').hexdigest()[:8]}"
        lines.append(f"{as_of} [case] as_of_date={case['as_of_date']}")
        evidence_ids.append(as_of)
    return "\n".join(lines), evidence_ids, targets


def render_smoke_case(
    selected: SelectedSmokeCase,
    *,
    prompt_version: str = "v1",
    gold_path: Path | None = None,
) -> tuple[Any, list[str], list[str]]:
    """Render the diagnosis prompt for one smoke case (taxonomy/rules/table)."""
    del gold_path  # reserved for tests; kept for signature stability
    case = selected.case
    evidence_table, evidence_ids, targets = build_evidence_table(case)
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
    return rendered, evidence_ids, targets


def parse_diagnosis_output(
    response: LLMResponse,
) -> tuple[DiagnosisOutput | None, str | None]:
    """Extract and locally re-validate the model's JSON object."""
    data = response.parsed if isinstance(response.parsed, dict) else None
    if data is None:
        text = (response.text or "").strip()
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


async def run_smoke(
    provider: LLMProvider,
    *,
    model: str,
    provider_name: str = "",
    max_output_tokens: int = 1200,
    timeout_s: float = 30.0,
    prompt_version: str = "v1",
    gold_path: Path | None = None,
    now: datetime | None = None,
    monotonic: Any = time.monotonic,
) -> SmokeReport:
    """Run the 10 frozen smoke cases; never raises for case-level failures."""
    started_total = monotonic()
    checked_at = (now or datetime.now(UTC)).isoformat()
    selected = smoke_cases(gold_path)
    results: list[SmokeCaseResult] = []
    schema_valid_ok = 0
    correct_ok = 0
    citation_hits = 0
    for item in selected:
        spec = item.spec
        rendered, evidence_ids, _targets = render_smoke_case(
            item, prompt_version=prompt_version, gold_path=gold_path
        )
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
        try:
            response = await provider.complete(request)
        except LLMError as exc:
            latency_ms = int((monotonic() - started) * 1000)
            results.append(
                SmokeCaseResult(
                    name=spec.gold_name,
                    expected=spec.expected,
                    schema_valid=False,
                    citations_valid=0,
                    label=None,
                    correct=False,
                    latency_ms=latency_ms,
                    prompt_hash=rendered.prompt_hash,
                    error=exc.code,
                )
            )
            continue
        latency_ms = response.latency_ms or int((monotonic() - started) * 1000)
        output, error = parse_diagnosis_output(response)
        schema_ok = output is not None
        schema_valid_ok += int(schema_ok)
        valid_ids = (
            {id_ for id_ in output.cited_evidence_ids if id_ in set(evidence_ids)}
            if output
            else set()
        )
        label = output.label if output else None
        correct = bool(output) and label == spec.expected
        correct_ok += int(correct)
        citation_hits += int(bool(valid_ids))
        results.append(
            SmokeCaseResult(
                name=spec.gold_name,
                expected=spec.expected,
                schema_valid=schema_ok,
                citations_valid=len(valid_ids),
                label=label,
                correct=correct,
                latency_ms=latency_ms,
                prompt_hash=rendered.prompt_hash,
                error=error,
            )
        )
    duration_ms = int((monotonic() - started_total) * 1000)
    return SmokeReport(
        provider=provider_name or getattr(provider, "name", "provider"),
        model_id=model,
        gold_set_version=GOLD_SET_VERSION,
        gold_set_sha256=gold_set_sha256(gold_path),
        prompt_version=prompt_version,
        total=len(selected),
        schema_valid=schema_valid_ok,
        correct=correct_ok,
        citation_hits=citation_hits,
        passed=(schema_valid_ok >= SMOKE_PASS_SCHEMA_VALID and correct_ok >= SMOKE_PASS_ACCURATE),
        checked_at=checked_at,
        duration_ms=duration_ms,
        cases=tuple(results),
    )


__all__ = [
    "GOLD_CAUSE_TO_LABEL",
    "GOLD_SET_VERSION",
    "SMOKE_CASES",
    "SMOKE_PASS_ACCURATE",
    "SMOKE_PASS_SCHEMA_VALID",
    "SMOKE_RULES_SUMMARY",
    "SelectedSmokeCase",
    "SmokeCase",
    "SmokeCaseResult",
    "SmokeError",
    "SmokeReport",
    "build_evidence_table",
    "gold_set_path",
    "gold_set_sha256",
    "load_gold_diagnosis_cases",
    "parse_diagnosis_output",
    "render_smoke_case",
    "run_smoke",
    "smoke_cases",
    "taxonomy_text",
]
