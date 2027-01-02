"""Prompt loader and manifest integrity tests (P2-07).

The committed ``prompts/`` tree is frozen by ``prompts/manifest.json``; these
tests prove the freeze holds (any in-place edit fails) and exercise the
loader/renderer contract used by the diagnosis and gate pipelines.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.agents.prompts import (
    MANIFEST_FILENAME,
    PromptError,
    RenderedPrompt,
    extract_variables,
    load_manifest,
    load_prompt,
    render_prompt,
    sha256_text,
)
from taxrecon.agents.traces import AGENT_RUN_STATUSES, record_agent_run
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import AgentRun, Org

ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = ROOT / "prompts"
CONNECTION_TEST_SCHEMA_JSON = (
    '{"additionalProperties":false,"properties":{"ok":{"type":"boolean"}},'
    '"required":["ok"],"type":"object"}'
)


def _copy_prompts(tmp_path: Path) -> Path:
    target = tmp_path / f"prompts-{uuid4().hex}"
    shutil.copytree(PROMPTS_DIR, target)
    return target


def _entry(
    directory: Path,
    agent: str,
    version: str,
    variables: list[str],
) -> dict[str, Any]:
    relative = f"{agent}/{version}.md"
    data = (directory / relative).read_bytes()
    return {
        "agent": agent,
        "version": version,
        "file": relative,
        "sha256": hashlib.sha256(data).hexdigest(),
        "variables": sorted(variables),
    }


def _write_manifest(
    directory: Path,
    entries: list[dict[str, Any]],
    *,
    schema_version: int = 1,
) -> None:
    payload = {"schema_version": schema_version, "prompts": entries}
    (directory / MANIFEST_FILENAME).write_text(json.dumps(payload, indent=2), encoding="utf-8")


@contextmanager
def _temp_prompts(tmp_path: Path) -> Iterator[Path]:
    directory = _copy_prompts(tmp_path)
    yield directory


@pytest.fixture
def temp_prompts(tmp_path: Path) -> Iterator[Path]:
    with _temp_prompts(tmp_path) as directory:
        yield directory


@pytest.fixture
def session_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[sessionmaker[Session]]:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    url = f"sqlite+pysqlite:///{(tmp_path / f'traces-{uuid4().hex}.db').as_posix()}"
    alembic = Config(str(ROOT / "alembic.ini"))
    alembic.set_main_option("script_location", str(ROOT / "migrations"))
    alembic.set_main_option("sqlalchemy.url", url)
    command.upgrade(alembic, "head")
    engine = make_engine(url)
    factory = create_session_factory(engine)
    with factory() as session:
        session.add(Org(id="org-1", name="Example Org", slug=f"example-{uuid4().hex[:8]}"))
        session.commit()
    try:
        yield factory
    finally:
        engine.dispose()


def test_committed_prompts_match_the_manifest() -> None:
    manifest = load_manifest()
    agents = manifest.agents()
    assert agents == ("connection_test", "diagnosis")
    record = manifest.find("connection_test", "v1")
    assert record is not None
    assert record.variables == ("schema",)
    template = load_prompt("connection_test")
    assert template.version == "v1"
    assert template.variables == ("schema",)
    data = (PROMPTS_DIR / "connection_test" / "v1.md").read_bytes()
    assert template.template_hash == hashlib.sha256(data).hexdigest()


def test_committed_connection_test_prompt_renders_from_the_manifest() -> None:
    rendered = render_prompt(
        "connection_test",
        {"schema": CONNECTION_TEST_SCHEMA_JSON},
    )
    assert "{{schema}}" not in rendered.text
    assert CONNECTION_TEST_SCHEMA_JSON in rendered.text
    assert rendered.text.startswith("You are TaxRecon.")
    assert rendered.prompt_hash == sha256_text(rendered.text)
    template = load_prompt("connection_test", "v1")
    assert rendered.template_hash == template.template_hash


def test_render_requires_exact_variables() -> None:
    with pytest.raises(PromptError) as missing:
        render_prompt("connection_test", {})
    assert missing.value.code == "prompt_render_error"
    assert "schema" in missing.value.message
    with pytest.raises(PromptError) as extra:
        render_prompt("connection_test", {"schema": "{}", "evidence_table": "x"})
    assert extra.value.code == "prompt_render_error"
    assert "unexpected variable(s): evidence_table" in extra.value.message


def test_render_is_single_pass_for_placeholder_text_in_values() -> None:
    rendered = render_prompt("connection_test", {"schema": "{{schema}} {{period}}"})
    # Injected placeholder-looking text is stored verbatim, never re-substituted
    # and never asks for more variables; the prompt renders with only `schema`.
    assert "{{schema}} {{period}}" in rendered.text
    assert extract_variables(render_prompt("connection_test", {"schema": "{{schema}}"}).text) == (
        "schema",
    )


def test_render_redacts_registered_and_pattern_secrets() -> None:
    secret = "gsk_unit_test_secret_9f8e7d"
    rendered = render_prompt("connection_test", {"schema": secret})
    assert secret not in rendered.text
    assert "***" in rendered.text
    assert rendered.prompt_hash == sha256_text(rendered.text)


def test_extract_variables_handles_whitespace_and_order() -> None:
    body = "{{period}} and {{ taxable }} plus {{period}} again, and {{reason_code}}"
    assert extract_variables(body) == ("period", "reason_code", "taxable")


def test_editing_committed_prompt_fails_until_a_new_version_is_added(
    temp_prompts: Path,
) -> None:
    prompt_file = temp_prompts / "connection_test" / "v1.md"
    original = prompt_file.read_text(encoding="utf-8")
    prompt_file.write_text(original + "\nEDITED IN PLACE\n", encoding="utf-8")
    with pytest.raises(PromptError) as edited:
        load_prompt("connection_test", prompts_dir=temp_prompts)
    assert edited.value.code == "prompt_integrity"
    assert "new version file" in edited.value.message
    with pytest.raises(PromptError) as manifest:
        load_manifest(temp_prompts)
    assert manifest.value.code == "prompt_integrity"

    # The supported change path: restore v1, add v2.md and a manifest entry.
    prompt_file.write_text(original, encoding="utf-8")
    (temp_prompts / "connection_test" / "v2.md").write_text(
        original + "\nFollow-up line for the connection test.\n",
        encoding="utf-8",
    )
    entries = [
        _entry(temp_prompts, "connection_test", "v1", ["schema"]),
        _entry(temp_prompts, "connection_test", "v2", ["schema"]),
        _entry(
            temp_prompts,
            "diagnosis",
            "v1",
            ["evidence_table", "period", "rules_summary", "taxonomy"],
        ),
    ]
    _write_manifest(temp_prompts, entries)

    assert load_prompt("connection_test", prompts_dir=temp_prompts).version == "v2"
    assert load_prompt("connection_test", "v1", prompts_dir=temp_prompts).version == "v1"
    with pytest.raises(PromptError) as missing:
        load_prompt("connection_test", "v3", prompts_dir=temp_prompts)
    assert missing.value.code == "prompt_not_found"


def test_manifest_rejects_unregistered_prompt_files(temp_prompts: Path) -> None:
    (temp_prompts / "connection_test" / "v2.md").write_text(
        "You are TaxRecon.\nReply with {{schema}}.\n",
        encoding="utf-8",
    )
    with pytest.raises(PromptError) as unlisted:
        load_manifest(temp_prompts)
    assert unlisted.value.code == "prompt_integrity"
    assert "not listed" in unlisted.value.message


def test_manifest_rejects_missing_hash_and_variables_mismatch(temp_prompts: Path) -> None:
    entries = [
        _entry(temp_prompts, "connection_test", "v1", ["schema"]),
    ]
    entries[0]["sha256"] = "0" * 64
    _write_manifest(temp_prompts, entries)
    with pytest.raises(PromptError) as bad_hash:
        load_manifest(temp_prompts)
    assert bad_hash.value.code == "prompt_integrity"
    assert "edited in place" in bad_hash.value.message

    entries = [_entry(temp_prompts, "connection_test", "v1", ["evidence_table"])]
    _write_manifest(temp_prompts, entries)
    with pytest.raises(PromptError) as mismatch:
        load_manifest(temp_prompts)
    assert mismatch.value.code == "prompt_manifest_invalid"
    assert "evidence_table" in mismatch.value.message


def test_manifest_rejects_gaps_duplicates_and_bad_entries(temp_prompts: Path) -> None:
    (temp_prompts / "connection_test" / "v2.md").write_text(
        "You are TaxRecon.\nReply with {{schema}}.\n",
        encoding="utf-8",
    )
    _write_manifest(
        temp_prompts,
        [_entry(temp_prompts, "connection_test", "v2", ["schema"])],
    )
    with pytest.raises(PromptError) as gaps:
        load_manifest(temp_prompts)
    assert "sequential from v1" in gaps.value.message

    entries = [
        _entry(temp_prompts, "connection_test", "v1", ["schema"]),
        _entry(temp_prompts, "connection_test", "v1", ["schema"]),
    ]
    _write_manifest(temp_prompts, entries)
    with pytest.raises(PromptError) as duplicate:
        load_manifest(temp_prompts)
    assert "duplicate" in duplicate.value.message

    entries = [_entry(temp_prompts, "connection_test", "v1", ["schema"])]
    entries[0]["file"] = "diagnosis/v1.md"
    _write_manifest(temp_prompts, entries)
    with pytest.raises(PromptError) as file_mismatch:
        load_manifest(temp_prompts)
    assert "expected 'connection_test/v1.md'" in file_mismatch.value.message


def test_manifest_rejects_unexpected_files(temp_prompts: Path) -> None:
    (temp_prompts / "stray.md").write_text("not a prompt", encoding="utf-8")
    with pytest.raises(PromptError) as stray:
        load_manifest(temp_prompts)
    assert stray.value.code == "prompt_manifest_invalid"
    assert "stray.md" in stray.value.message


def test_prompt_names_and_versions_are_validated(temp_prompts: Path) -> None:
    with pytest.raises(PromptError) as traversal:
        load_prompt("../registry", prompts_dir=temp_prompts)
    assert traversal.value.code == "prompt_not_found"
    with pytest.raises(PromptError) as bad_version:
        load_prompt("connection_test", "v01", prompts_dir=temp_prompts)
    assert bad_version.value.code == "prompt_not_found"
    with pytest.raises(PromptError) as uppercase:
        load_prompt("Connection_Test", prompts_dir=temp_prompts)
    assert uppercase.value.code == "prompt_not_found"
    with pytest.raises(PromptError) as unknown_agent:
        load_prompt("summariser", prompts_dir=temp_prompts)
    assert unknown_agent.value.code == "prompt_not_found"


def test_agent_run_stores_rendered_prompt_with_matching_hash(
    session_factory: sessionmaker[Session],
) -> None:
    rendered = render_prompt(
        "connection_test",
        {"schema": CONNECTION_TEST_SCHEMA_JSON},
    )
    with session_factory() as session:
        row = record_agent_run(
            session,
            prompt=rendered,
            provider="groq",
            model_id="gpt-oss-120b",
            status="ok",
            org_id="org-1",
            exception_id="exc-1",
            raw_response='{"ok": true}',
            input_tokens=5,
            output_tokens=3,
            latency_ms=41,
        )
        session.commit()
        stored = session.get(AgentRun, row.id)
        assert stored is not None
        assert stored.prompt_template == "connection_test"
        assert stored.prompt_version == "v1"
        assert stored.org_id == "org-1"
        assert stored.exception_id == "exc-1"
        assert stored.rendered_prompt == rendered.text
        assert stored.prompt_hash == sha256_text(stored.rendered_prompt)
        assert stored.prompt_hash == rendered.prompt_hash
        assert stored.raw_response == '{"ok": true}'
        assert stored.input_tokens == 5
        assert stored.output_tokens == 3
        assert stored.created_at.tzinfo is UTC


def test_agent_run_redacts_secrets_before_storage(
    session_factory: sessionmaker[Session],
) -> None:
    secret = "sk-test-trace-secret-1a2b3c4d"
    forged = RenderedPrompt(
        agent="diagnosis",
        version="v1",
        template_hash="0" * 64,
        text=f"system prompt\ntoken {secret}\n",
        prompt_hash=sha256_text(f"system prompt\ntoken {secret}\n"),
    )
    with session_factory() as session:
        row = record_agent_run(
            session,
            prompt=forged,
            provider="groq",
            model_id="gpt-oss-120b",
            status="failed",
            org_id="org-1",
            raw_response=f"provider rejected credential {secret}",
            input_tokens=0,
            output_tokens=0,
        )
        session.commit()
        assert secret not in row.rendered_prompt
        assert secret not in (row.raw_response or "")
        assert "***" in row.rendered_prompt
        assert "***" in (row.raw_response or "")
        assert row.prompt_hash == sha256_text(row.rendered_prompt)
        assert row.prompt_hash != forged.prompt_hash


def test_record_agent_run_validates_inputs(
    session_factory: sessionmaker[Session],
) -> None:
    rendered = render_prompt("connection_test", {"schema": "{}"})
    with session_factory() as session:
        with pytest.raises(ValueError, match="status must be one"):
            record_agent_run(
                session,
                prompt=rendered,
                provider="groq",
                model_id="gpt-oss-120b",
                status="confused",
            )
        with pytest.raises(ValueError, match="provider must not be empty"):
            record_agent_run(
                session,
                prompt=rendered,
                provider="  ",
                model_id="gpt-oss-120b",
                status="ok",
            )
        with pytest.raises(ValueError, match="model_id must not be empty"):
            record_agent_run(
                session,
                prompt=rendered,
                provider="groq",
                model_id="",
                status="ok",
            )
        with pytest.raises(ValueError, match="agent must not be empty"):
            record_agent_run(
                session,
                prompt=RenderedPrompt(
                    agent="   ",
                    version="v1",
                    template_hash="0" * 64,
                    text="body",
                    prompt_hash=sha256_text("body"),
                ),
                provider="groq",
                model_id="gpt-oss-120b",
                status="ok",
            )
        with pytest.raises(ValueError, match="input_tokens must be a non-negative"):
            record_agent_run(
                session,
                prompt=rendered,
                provider="groq",
                model_id="gpt-oss-120b",
                status="ok",
                input_tokens=-1,
            )
        with pytest.raises(ValueError, match="latency_ms must be a non-negative"):
            record_agent_run(
                session,
                prompt=rendered,
                provider="groq",
                model_id="gpt-oss-120b",
                status="ok",
                latency_ms=-5,
            )


def test_agent_run_statuses_match_the_plan() -> None:
    assert frozenset({"ok", "repaired", "invalid_output", "failed", "parked"}) == AGENT_RUN_STATUSES


def test_agent_runs_are_append_only(
    session_factory: sessionmaker[Session],
) -> None:
    rendered = render_prompt("connection_test", {"schema": "{}"})
    with session_factory() as session:
        row = record_agent_run(
            session,
            prompt=rendered,
            provider="groq",
            model_id="gpt-oss-120b",
            status="ok",
            org_id="org-1",
        )
        session.commit()
        row_id = row.id

    engine = session_factory.kw["bind"]
    with engine.begin() as connection:
        with pytest.raises(DBAPIError):
            connection.execute(
                update(AgentRun).where(AgentRun.id == row_id).values(raw_response="changed")
            )
        with pytest.raises(DBAPIError):
            connection.execute(delete(AgentRun).where(AgentRun.id == row_id))
