"""Diagnosis agent output schemas (doc 03 §9.1).

``DIAGNOSIS_OUTPUT_SCHEMA`` is the exact JSON schema sent to providers that
support structured output; ``DiagnosisOutput`` is the local re-validation that
every path applies after parsing, so a provider can never widen the contract
(on failure the caller strips citations or rejects the output). The enum is
fixed: free-form labels are not valid output. ``cited_evidence_ids`` must
reference ids that exist in the supplied evidence; validating membership is
the diagnosis pipeline's job (P4-04), not this schema's.
"""

from __future__ import annotations

import copy
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DIAGNOSIS_LABELS: tuple[str, ...] = (
    "invoice_number_format_variant",
    "invoice_number_shortened",
    "supplier_gstin_mismatch",
    "supplier_not_filed",
    "timing_late_filing",
    "value_or_rate_difference",
    "one_sided_credit_note",
    "duplicate_entry",
    "rcm_entry",
    "blocked_credit_s17_5",
    "amendment_not_paired",
    "insufficient_evidence",
)

DIAGNOSIS_INSUFFICIENT = "insufficient_evidence"

DiagnosisLabel = Literal[
    "invoice_number_format_variant",
    "invoice_number_shortened",
    "supplier_gstin_mismatch",
    "supplier_not_filed",
    "timing_late_filing",
    "value_or_rate_difference",
    "one_sided_credit_note",
    "duplicate_entry",
    "rcm_entry",
    "blocked_credit_s17_5",
    "amendment_not_paired",
    "insufficient_evidence",
]

#: Canonical JSON schema for structured-output providers (doc 03 §9.1).
DIAGNOSIS_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["label", "confidence", "explanation", "cited_evidence_ids"],
    "properties": {
        "label": {"enum": list(DIAGNOSIS_LABELS)},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "explanation": {"type": "string", "maxLength": 600},
        "cited_evidence_ids": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 8,
        },
    },
}

DIAGNOSIS_SCHEMA_NAME = "diagnosis"


class DiagnosisOutput(BaseModel):
    """Local re-validation of a diagnosis response (doc 03 §9.1)."""

    model_config = ConfigDict(extra="forbid")

    label: DiagnosisLabel
    confidence: Annotated[float, Field(ge=0.0, le=1.0)]
    explanation: Annotated[str, Field(max_length=600)]
    cited_evidence_ids: Annotated[list[str], Field(min_length=1, max_length=8)]


def diagnosis_output_schema() -> dict[str, Any]:
    """A copy of the provider-facing schema (callers may mutate freely)."""
    return copy.deepcopy(DIAGNOSIS_OUTPUT_SCHEMA)


def validate_diagnosis_output(data: object) -> DiagnosisOutput:
    """Local re-validation; raises ``pydantic.ValidationError`` on any breach."""
    return DiagnosisOutput.model_validate(data)
