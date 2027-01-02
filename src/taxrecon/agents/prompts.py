"""Versioned prompt templates with named variables and hashes (plan 05 P2-07).

Prompts live in ``prompts/<agent>/v<N>.md`` as UTF-8 text with named
placeholders ``{{variable}}``. A committed prompt file is immutable: the
SHA-256 of every template is recorded in ``prompts/manifest.json`` and checked
by the loader and by the prompt test. Changing a prompt means adding
``v<N+1>.md`` and a manifest entry; editing an existing version in place fails.

``render_prompt`` returns the rendered text (scrubbed through
:func:`taxrecon.llm.redact.redact_text`) and a SHA-256 ``prompt_hash`` that is
exactly the hash of the text that will be stored in ``agent_runs`` and sent to
the provider, so ``agent_runs.prompt_hash`` always matches
``agent_runs.rendered_prompt`` byte for byte. The manifest hash freezes the
template itself; ``agent_runs.prompt_hash`` identifies what was actually sent.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from taxrecon.llm.redact import redact_text

MANIFEST_SCHEMA_VERSION = 1
MANIFEST_FILENAME = "manifest.json"
PROMPT_FILE_RE = re.compile(r"^v([1-9][0-9]*)\.md$")
AGENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_VERSION_RE = re.compile(r"^v[1-9][0-9]*$")
_VARIABLE_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class PromptError(Exception):
    """Prompt loading, integrity or rendering failure with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class PromptTemplate:
    """A validated prompt file bound to its immutable bytes."""

    agent: str
    version: str
    body: str
    template_hash: str
    variables: tuple[str, ...]
    path: Path


@dataclass(frozen=True, slots=True)
class RenderedPrompt:
    """The exact text to send, with the hash the trace will store."""

    agent: str
    version: str
    template_hash: str
    text: str
    prompt_hash: str


@dataclass(frozen=True, slots=True)
class PromptRecord:
    """One ``prompts/manifest.json`` entry (agent, version, hash, variables)."""

    agent: str
    version: str
    file: str
    sha256: str
    variables: tuple[str, ...]

    @property
    def version_number(self) -> int:
        return int(self.version[1:])


@dataclass(frozen=True, slots=True)
class PromptManifest:
    """Validated view of ``prompts/manifest.json``."""

    prompts: tuple[PromptRecord, ...]

    def records_for(self, agent: str) -> tuple[PromptRecord, ...]:
        return tuple(record for record in self.prompts if record.agent == agent)

    def find(self, agent: str, version: str) -> PromptRecord | None:
        for record in self.prompts:
            if record.agent == agent and record.version == version:
                return record
        return None

    def agents(self) -> tuple[str, ...]:
        return tuple(sorted({record.agent for record in self.prompts}))


def default_prompts_dir() -> Path:
    """Resolve ``prompts/`` from the source tree or the installed package."""
    source = Path(__file__).resolve().parents[3] / "prompts"
    if (source / MANIFEST_FILENAME).is_file():
        return source
    packaged = Path(__file__).resolve().parents[1] / "prompts"
    if (packaged / MANIFEST_FILENAME).is_file():
        return packaged
    return source


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """SHA-256 of ``text`` encoded as UTF-8 (matches the trace contract)."""
    return sha256_bytes(text.encode("utf-8"))


def extract_variables(body: str) -> tuple[str, ...]:
    """Sorted unique ``{{variable}}`` names in ``body``."""
    return tuple(sorted({match.group(1) for match in _VARIABLE_RE.finditer(body)}))


def load_manifest(prompts_dir: Path | None = None) -> PromptManifest:
    """Read, validate and verify ``prompts/manifest.json`` and the tree."""
    resolved = prompts_dir or default_prompts_dir()
    manifest_path = resolved / MANIFEST_FILENAME
    try:
        raw: object = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PromptError(
            "prompt_manifest_invalid",
            f"cannot read prompt manifest {manifest_path}: {exc}",
        ) from exc
    except json.JSONDecodeError as exc:
        raise PromptError(
            "prompt_manifest_invalid",
            f"invalid JSON in prompt manifest {manifest_path}: {exc}",
        ) from exc
    if not isinstance(raw, dict):
        raise PromptError("prompt_manifest_invalid", "prompt manifest root must be an object")
    schema_version = raw.get("schema_version")
    if schema_version != MANIFEST_SCHEMA_VERSION:
        raise PromptError(
            "prompt_manifest_invalid",
            f"schema_version: unsupported version {schema_version!r} "
            f"(expected {MANIFEST_SCHEMA_VERSION})",
        )
    entries = raw.get("prompts")
    if not isinstance(entries, list):
        raise PromptError("prompt_manifest_invalid", "prompts: expected a list of entries")
    records: list[PromptRecord] = []
    seen: set[tuple[str, str]] = set()
    for index, entry in enumerate(entries):
        where = f"prompts[{index}]"
        if not isinstance(entry, dict):
            raise PromptError("prompt_manifest_invalid", f"{where}: expected an object")
        agent = _manifest_str(entry, "agent", where)
        if not AGENT_RE.match(agent):
            raise PromptError(
                "prompt_manifest_invalid",
                f"{where}.agent: invalid agent name {agent!r}",
            )
        version = _manifest_str(entry, "version", where)
        if not _VERSION_RE.match(version):
            raise PromptError(
                "prompt_manifest_invalid",
                f"{where}.version: expected v<N>, got {version!r}",
            )
        file = _manifest_str(entry, "file", where)
        expected_file = f"{agent}/{version}.md"
        if file != expected_file:
            raise PromptError(
                "prompt_manifest_invalid",
                f"{where}.file: expected {expected_file!r}, got {file!r}",
            )
        sha256 = _manifest_str(entry, "sha256", where)
        if not _SHA256_RE.match(sha256):
            raise PromptError(
                "prompt_manifest_invalid",
                f"{where}.sha256: expected 64 lowercase hex characters",
            )
        variables = _manifest_variables(entry, where)
        key = (agent, version)
        if key in seen:
            raise PromptError(
                "prompt_manifest_invalid",
                f"duplicate manifest entry for {agent!r} {version}",
            )
        seen.add(key)
        records.append(
            PromptRecord(
                agent=agent,
                version=version,
                file=file,
                sha256=sha256,
                variables=variables,
            )
        )
    records.sort(key=lambda record: (record.agent, record.version_number))
    _check_sequential_versions(records)
    _verify_tree(resolved, records)
    return PromptManifest(prompts=tuple(records))


def _manifest_str(entry: dict[str, object], key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PromptError(
            "prompt_manifest_invalid",
            f"{where}.{key}: expected a non-empty string",
        )
    return value.strip()


def _manifest_variables(entry: dict[str, object], where: str) -> tuple[str, ...]:
    raw = entry.get("variables")
    if not isinstance(raw, list):
        raise PromptError(
            "prompt_manifest_invalid",
            f"{where}.variables: expected a list of variable names",
        )
    variables: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", item):
            raise PromptError(
                "prompt_manifest_invalid",
                f"{where}.variables: each entry must match [A-Za-z_][A-Za-z0-9_]*",
            )
        variables.append(item)
    if len(set(variables)) != len(variables) or variables != sorted(variables):
        raise PromptError(
            "prompt_manifest_invalid",
            f"{where}.variables: must be sorted and unique",
        )
    return tuple(variables)


def _check_sequential_versions(records: list[PromptRecord]) -> None:
    by_agent: dict[str, list[int]] = {}
    for record in records:
        by_agent.setdefault(record.agent, []).append(record.version_number)
    for agent, numbers in by_agent.items():
        ordered = sorted(numbers)
        if ordered != list(range(1, len(ordered) + 1)):
            raise PromptError(
                "prompt_manifest_invalid",
                f"agent {agent!r}: prompt versions must be sequential from v1 (found {ordered})",
            )


def _verify_tree(resolved: Path, records: list[PromptRecord]) -> None:
    declared = {record.file: record for record in records}
    found: set[str] = set()
    for path in sorted(resolved.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(resolved).as_posix()
        if relative in (MANIFEST_FILENAME, "README.md"):
            continue
        parts = relative.split("/")
        if len(parts) != 2 or not AGENT_RE.match(parts[0]) or not PROMPT_FILE_RE.match(parts[1]):
            raise PromptError(
                "prompt_manifest_invalid",
                f"prompt tree contains an unexpected file {relative!r}; expected <agent>/v<N>.md",
            )
        record = declared.get(relative)
        if record is None:
            raise PromptError(
                "prompt_integrity",
                f"prompt file {relative!r} is not listed in the manifest; "
                "add an entry to prompts/manifest.json or remove the file",
            )
        found.add(relative)
        _check_file(path, record)
    missing = sorted(set(declared) - found)
    if missing:
        raise PromptError(
            "prompt_manifest_invalid",
            f"manifest lists missing prompt file(s): {', '.join(missing)}",
        )


def _check_file(path: Path, record: PromptRecord) -> None:
    data = _read_bytes(path)
    digest = sha256_bytes(data)
    if digest != record.sha256:
        raise PromptError(
            "prompt_integrity",
            f"prompt file {record.file!r} has been edited in place "
            f"(expected sha256 {record.sha256}, found {digest}); "
            "create a new version file instead and record it in prompts/manifest.json",
        )
    body = _decode_utf8(data, record.file)
    variables = extract_variables(body)
    if variables != record.variables:
        raise PromptError(
            "prompt_manifest_invalid",
            f"prompt file {record.file!r} declares variables "
            f"{list(variables)} but the manifest records {list(record.variables)}; "
            "update prompts/manifest.json",
        )


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise PromptError(
            "prompt_unreadable",
            f"cannot read prompt file {path}: {exc}",
        ) from exc


def _decode_utf8(data: bytes, name: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PromptError(
            "prompt_unreadable",
            f"prompt file {name!r} is not valid UTF-8",
        ) from exc


def load_prompt(
    agent: str,
    version: str | None = None,
    *,
    prompts_dir: Path | None = None,
) -> PromptTemplate:
    """Load the requested (or latest) version of a prompt, integrity-checked."""
    if not AGENT_RE.match(agent):
        raise PromptError("prompt_not_found", f"unknown agent {agent!r}")
    resolved = prompts_dir or default_prompts_dir()
    manifest = load_manifest(resolved)
    if version is None:
        records = manifest.records_for(agent)
        if not records:
            available = ", ".join(manifest.agents()) or "none"
            raise PromptError(
                "prompt_not_found",
                f"unknown agent {agent!r}; available agents: {available}",
            )
        record: PromptRecord = max(records, key=lambda item: item.version_number)
    else:
        normalized = version.strip()
        if not _VERSION_RE.match(normalized or ""):
            raise PromptError(
                "prompt_not_found",
                f"unknown version {version!r} for agent {agent!r}; expected v<N>",
            )
        found = manifest.find(agent, normalized)
        if found is None:
            available = ", ".join(item.version for item in manifest.records_for(agent)) or "none"
            raise PromptError(
                "prompt_not_found",
                f"unknown version {version!r} for agent {agent!r}; available versions: {available}",
            )
        record = found
    data = _read_bytes(resolved / record.file)
    template_hash = sha256_bytes(data)
    if template_hash != record.sha256:
        raise PromptError(
            "prompt_integrity",
            f"prompt file {record.file!r} has been edited in place "
            f"(expected sha256 {record.sha256}, found {template_hash}); "
            "create a new version file instead and record it in prompts/manifest.json",
        )
    body = _decode_utf8(data, record.file)
    variables = extract_variables(body)
    if variables != record.variables:
        raise PromptError(
            "prompt_manifest_invalid",
            f"prompt file {record.file!r} declares variables "
            f"{list(variables)} but the manifest records {list(record.variables)}; "
            "update prompts/manifest.json",
        )
    return PromptTemplate(
        agent=record.agent,
        version=record.version,
        body=body,
        template_hash=template_hash,
        variables=variables,
        path=resolved / record.file,
    )


def render_template(
    template: PromptTemplate,
    variables: Mapping[str, object] | None = None,
) -> RenderedPrompt:
    """Substitute ``{{variable}}`` placeholders and hash the rendered text.

    Rendering is single pass: placeholder-looking text inside a value is left
    alone. The rendered text is scrubbed through the shared redactor before
    the hash is taken, so the hash always matches the exact bytes that get
    stored in ``agent_runs.rendered_prompt`` and sent to the provider.
    """
    values: Mapping[str, object] = variables or {}
    expected = set(template.variables)
    provided = set(values)
    missing = sorted(expected - provided)
    extra = sorted(provided - expected)
    if missing or extra:
        problems: list[str] = []
        if missing:
            problems.append(f"missing variable(s): {', '.join(missing)}")
        if extra:
            problems.append(f"unexpected variable(s): {', '.join(extra)}")
        raise PromptError(
            "prompt_render_error",
            f"cannot render prompt {template.agent}/{template.version}: " + "; ".join(problems),
        )

    def substitute(match: re.Match[str]) -> str:
        return str(values[match.group(1)])

    rendered = redact_text(_VARIABLE_RE.sub(substitute, template.body))
    return RenderedPrompt(
        agent=template.agent,
        version=template.version,
        template_hash=template.template_hash,
        text=rendered,
        prompt_hash=sha256_text(rendered),
    )


def render_prompt(
    agent: str,
    variables: Mapping[str, object] | None = None,
    *,
    version: str | None = None,
    prompts_dir: Path | None = None,
) -> RenderedPrompt:
    """Load and render a prompt in one call (the agent call-site helper)."""
    template = load_prompt(agent, version, prompts_dir=prompts_dir)
    return render_template(template, variables)
