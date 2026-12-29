"""Database engines, sessions and Postgres advisory-lock helpers (plan 05 P1-01)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.config import get_settings

SQLITE_BUSY_TIMEOUT_MS = 5000


def resolve_database_url(database_url: str | None = None, *, data_dir: Path | None = None) -> str:
    """Return an explicit URL, the configured URL, or a local SQLite file URL."""
    if database_url:
        return database_url
    settings = get_settings()
    if settings.database_url:
        return settings.database_url
    base_dir = data_dir if data_dir is not None else settings.data_dir
    base_dir.mkdir(parents=True, exist_ok=True)
    db_path = (base_dir / "taxrecon.db").resolve()
    return f"sqlite+pysqlite:///{db_path.as_posix()}"


def _sqlite_path(database_url: str) -> Path | None:
    prefix = "sqlite+pysqlite:///"
    if not database_url.startswith(prefix):
        return None
    raw = database_url.removeprefix(prefix)
    if raw in {"", ":memory:"} or raw.startswith(":memory:"):
        return None
    # Strip a query string if present; create the parent directory eagerly.
    path = raw.split("?", 1)[0]
    return Path(path)


def make_engine(
    database_url: str | None = None,
    *,
    data_dir: Path | None = None,
    echo: bool = False,
) -> Engine:
    """Create a configured engine for SQLite (WAL) or Postgres (pool_pre_ping)."""
    url = resolve_database_url(database_url, data_dir=data_dir)
    sqlite_file = _sqlite_path(url)
    if sqlite_file is not None:
        sqlite_file.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            url,
            echo=echo,
            future=True,
            connect_args={"check_same_thread": False, "timeout": 5},
        )

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
            finally:
                cursor.close()

        return engine

    return create_engine(
        url,
        echo=echo,
        future=True,
        pool_pre_ping=True,
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Commit on success, roll back on error, always close."""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def stable_lock_key(name: str) -> int:
    """Derive a signed 64-bit Postgres advisory-lock key from a stable name."""
    digest = hashlib.sha256(name.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def advisory_xact_lock(connection: Connection, key: str | int) -> None:
    """Take a transaction-scoped Postgres advisory lock (no-op error on SQLite)."""
    if connection.dialect.name != "postgresql":
        raise RuntimeError("advisory_xact_lock is only supported on PostgreSQL")
    lock_id = stable_lock_key(key) if isinstance(key, str) else key
    connection.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id})
