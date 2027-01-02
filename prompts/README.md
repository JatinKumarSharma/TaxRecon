# Prompt templates

Prompts are versioned files at `prompts/<agent>/v<N>.md` with named variables
written as `{{variable}}` (plan 05 §9.2; doc 03 §9). The loader lives in
`src/taxrecon/agents/prompts.py`.

## Rules

- Never edit a committed prompt file in place. A prompt change is a new file
  (`v1.md` to `v2.md`) with a new entry in `prompts/manifest.json`.
- `manifest.json` records the SHA-256 of each prompt file's exact bytes and
  the variables it declares. `tests/unit/test_agents_prompts.py` fails when a
  committed file's hash differs from the manifest, when a prompt file is not
  listed in the manifest, or when version numbers have gaps.
- `agent_runs.prompt_hash` hashes the rendered prompt text that was sent, not
  the template file; the manifest hash freezes the template itself.

## Adding a new prompt or version

1. Add `prompts/<agent>/v<N>.md` (the next sequential number for that agent)
   with `{{variable}}` placeholders for every runtime value.
2. Add an entry to `prompts/manifest.json` with `agent`, `version`, `file`,
   `sha256` (of the prompt file bytes) and the sorted `variables`.
3. Run `pytest tests/unit/test_agents_prompts.py`.
