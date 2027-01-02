"""Agent building blocks: prompt loading, traces and output schemas (P3).

Evidence packs, deterministic pre-passes and the diagnosis agent arrive with
P3/P4. This package owns the shared pieces they build on: the versioned
prompt loader, the append-only ``agent_runs`` record writer and the fixed
diagnosis output schema.
"""

from taxrecon.agents.prompts import (
    PromptError,
    PromptManifest,
    PromptRecord,
    PromptTemplate,
    RenderedPrompt,
    extract_variables,
    load_manifest,
    load_prompt,
    render_prompt,
    render_template,
    sha256_text,
)
from taxrecon.agents.schemas import (
    DIAGNOSIS_INSUFFICIENT,
    DIAGNOSIS_LABELS,
    DIAGNOSIS_OUTPUT_SCHEMA,
    DIAGNOSIS_SCHEMA_NAME,
    DiagnosisLabel,
    DiagnosisOutput,
    diagnosis_output_schema,
    validate_diagnosis_output,
)
from taxrecon.agents.traces import AGENT_RUN_STATUSES, record_agent_run

__all__ = [
    "AGENT_RUN_STATUSES",
    "DIAGNOSIS_INSUFFICIENT",
    "DIAGNOSIS_LABELS",
    "DIAGNOSIS_OUTPUT_SCHEMA",
    "DIAGNOSIS_SCHEMA_NAME",
    "DiagnosisLabel",
    "DiagnosisOutput",
    "PromptError",
    "PromptManifest",
    "PromptRecord",
    "PromptTemplate",
    "RenderedPrompt",
    "diagnosis_output_schema",
    "extract_variables",
    "load_manifest",
    "load_prompt",
    "record_agent_run",
    "render_prompt",
    "render_template",
    "sha256_text",
    "validate_diagnosis_output",
]
