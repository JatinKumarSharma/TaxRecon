"""Diagnosis prompt v1 and output schema tests (P3-01, doc 03 §9.1)."""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator
from jsonschema import ValidationError as JsonSchemaValidationError
from pydantic import ValidationError

from taxrecon.agents.prompts import PromptError, load_prompt, render_prompt
from taxrecon.agents.schemas import (
    DIAGNOSIS_LABELS,
    DIAGNOSIS_OUTPUT_SCHEMA,
    DIAGNOSIS_SCHEMA_NAME,
    diagnosis_output_schema,
    validate_diagnosis_output,
)

TAXONOMY = "\n".join(f"- {label}" for label in DIAGNOSIS_LABELS)
RULES_SUMMARY = (
    "- Section 16(4): ITC for FY 2024-25 invoices is not available in GSTR-3B\n"
    "  filed after 30 Nov 2026.\n"
    "- Reverse charge (RCM) invoices never qualify for ITC in the buyer's hands.\n"
    "- One-sided credit notes and blocked credits (s17(5)) fail ITC eligibility.\n"
    "- Amendments supersede their original document; pair only exact own-keys.\n"
)
EVIDENCE_TABLE = "\n".join(
    [
        "EV-1a2b3c4d | register | row 12 | INV-2026-0011 | 2026-07-31 | taxable 118000.00 | "
        "IGST 12987.00 |",
        "EV-9f8e7d6c | gstr2b | period 2026-10 | section 4 | INV-20260011 | 2026-07-31 | "
        "amendment B2BA |",
        "EV-55667788 | history | supplier same PAN different state | 2026-09: supplier did not "
        "file |",
    ]
)
PERIOD = "2026-10"
FIXTURE_RENDER = {
    "taxonomy": TAXONOMY,
    "rules_summary": RULES_SUMMARY,
    "evidence_table": EVIDENCE_TABLE,
    "period": PERIOD,
}

VALID_PAYLOAD = {
    "label": "invoice_number_format_variant",
    "confidence": 0.92,
    "explanation": (
        "The register shows INV-2026-0011 (EV-1a2b3c4d) while 2B shows the same document as "
        "INV-20260011 (EV-9f8e7d6c) from the same supplier; the number and the tax amount match "
        "after normalisation, so this is a number-format variant."
    ),
    "cited_evidence_ids": ["EV-1a2b3c4d", "EV-9f8e7d6c"],
}


def test_prompt_v1_declares_exactly_the_doc_variables() -> None:
    template = load_prompt("diagnosis")
    assert template.version == "v1"
    assert template.variables == ("evidence_table", "period", "rules_summary", "taxonomy")
    for variable in template.variables:
        assert "{{" + variable + "}}" in template.body
    assert len(DIAGNOSIS_LABELS) == 12
    assert "insufficient_evidence" in DIAGNOSIS_LABELS


def test_prompt_renders_with_fixture_evidence() -> None:
    rendered = render_prompt("diagnosis", FIXTURE_RENDER)
    assert PERIOD in rendered.text
    assert "INV-2026-0011" in rendered.text
    assert "EV-1a2b3c4d" in rendered.text
    assert "Section 16(4)" in rendered.text
    assert "invoice_number_format_variant" in rendered.text
    assert "{{evidence_table}}" not in rendered.text
    assert "{{taxonomy}}" not in rendered.text
    assert "{{period}}" not in rendered.text
    assert "{{rules_summary}}" not in rendered.text


def test_prompt_render_requires_all_four_variables() -> None:
    with pytest.raises(PromptError) as raised:
        render_prompt("diagnosis", {"taxonomy": TAXONOMY})
    assert raised.value.code == "prompt_render_error"


def test_schema_accepts_valid_payload() -> None:
    output = validate_diagnosis_output(VALID_PAYLOAD)
    assert output.label == "invoice_number_format_variant"
    assert output.confidence == 0.92
    assert output.cited_evidence_ids == ["EV-1a2b3c4d", "EV-9f8e7d6c"]


@pytest.mark.parametrize(
    "payload",
    [
        {**VALID_PAYLOAD, "label": "invoice_number_typo_variant"},  # free-form label
        {**VALID_PAYLOAD, "label": "Supplier Not Filed"},  # wrong case
        {**VALID_PAYLOAD, "label": ""},  # missing label value
        {**VALID_PAYLOAD, "cited_evidence_ids": []},  # missing citation
        {**VALID_PAYLOAD, "cited_evidence_ids": [f"EV-{i:08x}" for i in range(9)]},  # 9 citations
        {**VALID_PAYLOAD, "confidence": -0.1},
        {**VALID_PAYLOAD, "confidence": 1.1},
        {**VALID_PAYLOAD, "explanation": "x" * 601},
        {"label": "timing_late_filing"},  # missing required keys
        {**VALID_PAYLOAD, "unexpected": "field"},  # additionalProperties must be rejected
    ],
)
def test_schema_rejects_invalid_payloads(payload: dict) -> None:
    with pytest.raises(ValidationError):
        validate_diagnosis_output(payload)
    with pytest.raises(JsonSchemaValidationError):
        Draft202012Validator(DIAGNOSIS_OUTPUT_SCHEMA).validate(payload)


def test_schema_enforcement_rules() -> None:
    properties = DIAGNOSIS_OUTPUT_SCHEMA["properties"]
    assert DIAGNOSIS_OUTPUT_SCHEMA["additionalProperties"] is False
    assert DIAGNOSIS_OUTPUT_SCHEMA["required"] == [
        "label",
        "confidence",
        "explanation",
        "cited_evidence_ids",
    ]
    assert set(properties["label"]["enum"]) == set(DIAGNOSIS_LABELS)
    assert properties["confidence"]["minimum"] == 0
    assert properties["confidence"]["maximum"] == 1
    assert properties["explanation"]["maxLength"] == 600
    assert properties["cited_evidence_ids"]["minItems"] == 1
    assert properties["cited_evidence_ids"]["maxItems"] == 8


def test_schema_name_is_stable() -> None:
    assert DIAGNOSIS_SCHEMA_NAME == "diagnosis"


def test_diagnosis_output_schema_returns_a_fresh_copy() -> None:
    copy_a = diagnosis_output_schema()
    copy_b = diagnosis_output_schema()
    assert copy_a == DIAGNOSIS_OUTPUT_SCHEMA
    assert copy_a is not DIAGNOSIS_OUTPUT_SCHEMA
    copy_a["properties"]["label"]["enum"].append("tampered")
    assert "tampered" not in copy_b["properties"]["label"]["enum"]


def test_all_prompt_manifest_hashes_are_frozen() -> None:
    # Sanity check that the two committed prompts are exactly the bytes we intend.
    import hashlib
    from pathlib import Path

    prompts_dir = Path(__file__).resolve().parents[2] / "prompts"
    assert (
        hashlib.sha256((prompts_dir / "diagnosis" / "v1.md").read_bytes()).hexdigest()
        == "e6397d79c0b6c51ccf246448ee6988fe8a9396ea50f0399048c313a5802010c1"
    )
    assert (
        hashlib.sha256((prompts_dir / "connection_test" / "v1.md").read_bytes()).hexdigest()
        == "214fc839b57929cc9ff80cadaf207b9c1a1ebfa929972c509dea6a04e3c38143"
    )


def test_concurrent_render_is_deterministic() -> None:
    one = render_prompt("diagnosis", FIXTURE_RENDER)
    two = render_prompt("diagnosis", FIXTURE_RENDER)
    assert one.text == two.text
    assert one.prompt_hash == two.prompt_hash


def test_model_validate_serialises_only_expected_keys() -> None:
    output = validate_diagnosis_output(VALID_PAYLOAD)
    dumped = output.model_dump()
    assert set(dumped) == {"label", "confidence", "explanation", "cited_evidence_ids"}
    json.dumps(dumped)
