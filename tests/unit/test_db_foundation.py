"""P1-01 database foundation: migrations, SQLite pragmas, Postgres parity."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.db.engine import (
    advisory_xact_lock,
    create_session_factory,
    make_engine,
    stable_lock_key,
)
from taxrecon.db.models import AgentRun, Org, Snapshot

ROOT = Path(__file__).resolve().parents[2]
APP_TABLES = {
    "orgs",
    "snapshots",
    "invoice_lines",
    "recon_runs",
    "matches",
    "jobs",
    "app_meta",
    "usage_ledger",
    "platform_quota",
    "provider_configs",
    "agent_runs",
    "model_checks",
    "exceptions",
    "exception_events",
}


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


def _app_tables(url: str) -> set[str]:
    engine = make_engine(url)
    try:
        return set(inspect(engine).get_table_names()) & APP_TABLES
    finally:
        engine.dispose()


def _seed_org_and_snapshot(factory: sessionmaker[Session]) -> None:
    with factory() as session:
        session.add(Org(id="org-1", name="Example Org", slug="example-org", kind="customer"))
        session.flush()
        session.add(
            Snapshot(
                id="snap-1",
                org_id="org-1",
                kind="register",
                period="2026-10",
                filename="register.csv",
                sha256="a" * 64,
                size_bytes=10,
                storage="db",
                raw_bytes=b"x",
                stored_bytes=10,
                status="parsed",
            )
        )
        session.add(
            AgentRun(
                id="trace-1",
                org_id="org-1",
                agent="diagnosis",
                provider="groq",
                model_id="gpt-oss-120b",
                prompt_template="connection_test",
                prompt_version="v1",
                prompt_hash="0" * 64,
                rendered_prompt="rendered prompt body",
                status="ok",
                input_tokens=1,
                output_tokens=1,
                cost_micro_usd=0,
                retry_count=0,
                served_by_fallback=False,
            )
        )
        session.commit()


def test_sqlite_migration_upgrade_downgrade_and_pragmas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db_path = tmp_path / "taxrecon-test.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    config = _alembic_config(url)

    command.upgrade(config, "head")
    assert _app_tables(url) == APP_TABLES

    engine = make_engine(url)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"
            assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        _seed_org_and_snapshot(create_session_factory(engine))

        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(
                text("UPDATE snapshots SET filename = 'changed.csv' WHERE id = 'snap-1'")
            )
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("DELETE FROM snapshots WHERE id = 'snap-1'"))
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("UPDATE agent_runs SET agent = 'rewritten'"))
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("DELETE FROM agent_runs WHERE id = 'trace-1'"))
    finally:
        engine.dispose()

    command.downgrade(config, "base")
    assert _app_tables(url) == set()


def test_sqlite_demo_org_is_unique_partial_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    url = f"sqlite+pysqlite:///{(tmp_path / 'demo.db').as_posix()}"
    config = _alembic_config(url)
    command.upgrade(config, "head")
    engine = make_engine(url)
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            session.add(Org(id="demo-1", name="Demo", slug="demo", kind="demo"))
            session.commit()
        with pytest.raises(IntegrityError), factory() as session:
            session.add(Org(id="demo-2", name="Demo 2", slug="demo-2", kind="demo"))
            session.commit()
    finally:
        engine.dispose()


def test_postgres_migration_upgrade_downgrade_and_append_only() -> None:
    url = os.environ.get("TAXRECON_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TAXRECON_TEST_POSTGRES_URL not set (Postgres acceptance test)")
    if not url.startswith("postgresql"):
        pytest.fail("TAXRECON_TEST_POSTGRES_URL must be a Postgres URL")

    engine = make_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
    finally:
        engine.dispose()

    config = _alembic_config(url)
    command.upgrade(config, "head")
    assert _app_tables(url) == APP_TABLES

    engine = make_engine(url)
    try:
        factory = create_session_factory(engine)
        _seed_org_and_snapshot(factory)
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("UPDATE snapshots SET filename = 'changed.csv'"))
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("DELETE FROM snapshots"))
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("UPDATE agent_runs SET agent = 'rewritten'"))
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("DELETE FROM agent_runs"))
        with engine.begin() as connection:
            advisory_xact_lock(connection, "p1-01-test-lock")
    finally:
        engine.dispose()

    command.downgrade(config, "base")
    assert _app_tables(url) == set()


def test_stable_lock_key_is_deterministic_and_signed_64_bit() -> None:
    first = stable_lock_key("platform-quota:2026-12-29")
    assert first == stable_lock_key("platform-quota:2026-12-29")
    assert first != stable_lock_key("platform-quota:2026-12-30")
    assert -(2**63) <= first < 2**63
    assert isinstance(first, int)
