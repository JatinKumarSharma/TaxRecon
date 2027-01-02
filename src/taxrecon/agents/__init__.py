"""Agent building blocks: prompt loading and trace records (P2-07).

Evidence packs, deterministic pre-passes and the diagnosis agent arrive with
P3/P4. This package owns the two pieces they share: the versioned prompt
loader and the append-only ``agent_runs`` record writer.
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
from taxrecon.agents.traces import AGENT_RUN_STATUSES, record_agent_run

__all__ = [
    "AGENT_RUN_STATUSES",
    "PromptError",
    "PromptManifest",
    "PromptRecord",
    "PromptTemplate",
    "RenderedPrompt",
    "extract_variables",
    "load_manifest",
    "load_prompt",
    "record_agent_run",
    "render_prompt",
    "render_template",
    "sha256_text",
]
