"""P1-02 snapshot store: content addressing, duplicates, byte caps and APIs."""

from __future__ import annotations

import gzip
import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.api.errors import StorageLimitReachedError, UploadTooLargeError
from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import Org, Snapshot
from taxrecon.main import create_app
from taxrecon.services.snapshots import DEFAULT_ORG_ID, SnapshotStore

ROOT = Path(__file__).resolve().parents[2]


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture
def sqlite_db(
    tmp_path: Path,
) -> Iterator[tuple[Path, str, sessionmaker[Session]]]:
    db_path = tmp_path / "snapshots.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    command.upgrade(_alembic_config(url), "head")
    engine = make_engine(url)
    try:
        yield tmp_path, url, create_session_factory(engine)
    finally:
        engine.dispose()


def _settings(tmp_path: Path, url: str, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "data_dir": tmp_path / "data",
        "database_url": url,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def _seed_org(factory: sessionmaker[Session], org_id: str = "org-1") -> None:
    with factory() as session:
        session.add(
            Org(
                id=org_id,
                name="Example Org",
                slug=f"slug-{org_id}",
                kind="customer",
            )
        )
        session.commit()


def _client_for(store: SnapshotStore) -> TestClient:
    app = create_app()
    app.state.snapshot_store = store
    return TestClient(app)


def test_fs_storage_hashes_content_and_duplicate_is_noop(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = SnapshotStore(factory, _settings(tmp_path, url, edition="self_host"))
    _seed_org(factory)
    content = b"gstin,invoice_no\n27ABCDE1234F1Z5,INV-1\n"
    digest = hashlib.sha256(content).hexdigest()

    first = store.upload(
        org_id="org-1",
        kind="register",
        period="2026-10",
        filename="exports/register.csv",
        content=content,
    )
    assert first.duplicate is False
    snapshot = first.snapshot
    assert snapshot["sha256"] == digest
    assert snapshot["storage"] == "fs"
    assert snapshot["filename"] == "register.csv"
    assert snapshot["size_bytes"] == len(content)
    assert snapshot["stored_bytes"] == len(content)
    assert first.ingest_report["sha256"] == digest
    assert first.ingest_report["storage"] == "fs"
    assert first.ingest_report["rows_total"] == 0
    assert first.ingest_report["rejected_rows"] == []

    with factory() as session:
        row = session.get(Snapshot, snapshot["id"])
        assert row is not None
        assert row.raw_bytes is None
        expected_rel = f"snapshots/org-1/{digest}"
        assert row.storage_path == expected_rel
        file_path = tmp_path / "data" / expected_rel
        assert file_path.read_bytes() == content
        assert hashlib.sha256(file_path.read_bytes()).hexdigest() == digest
        assert store.load_content(row) == content

    duplicate = store.upload(
        org_id="org-1",
        kind="register",
        period="2026-10",
        filename="renamed.csv",
        content=content,
    )
    assert duplicate.duplicate is True
    assert duplicate.snapshot["id"] == snapshot["id"]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Snapshot)) == 1

    other_period = store.upload(
        org_id="org-1",
        kind="register",
        period="2026-11",
        filename="register.csv",
        content=content,
    )
    assert other_period.duplicate is False
    assert other_period.snapshot["id"] != snapshot["id"]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Snapshot)) == 2


def test_hosted_db_storage_is_gzip_and_roundtrips(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = SnapshotStore(factory, _settings(tmp_path, url, edition="hosted"))
    _seed_org(factory)
    content = b'{"data":{"docdata":{"b2b":[]}}}' + b"x" * 4_000
    digest = hashlib.sha256(content).hexdigest()

    result = store.upload(
        org_id="org-1",
        kind="gstr2b",
        period="2026-10",
        filename="gstr2b.json",
        content=content,
    )
    assert result.duplicate is False
    assert result.snapshot["storage"] == "db"
    with factory() as session:
        row = session.get(Snapshot, result.snapshot["id"])
        assert row is not None
        assert row.storage == "db"
        assert row.storage_path is None
        assert row.raw_bytes is not None
        assert row.raw_bytes[:2] == b"\x1f\x8b"
        assert row.stored_bytes == len(row.raw_bytes)
        assert len(row.raw_bytes) < row.size_bytes
        raw = gzip.decompress(row.raw_bytes)
        assert raw == content
        assert hashlib.sha256(raw).hexdigest() == digest == row.sha256
        assert store.load_content(row) == content
    assert not (tmp_path / "data" / "snapshots").exists()

    duplicate = store.upload(
        org_id="org-1",
        kind="gstr2b",
        period="2026-10",
        filename="gstr2b.json",
        content=content,
    )
    assert duplicate.duplicate is True
    assert duplicate.snapshot["id"] == result.snapshot["id"]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Snapshot)) == 1


def test_api_upload_duplicate_and_validation(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = SnapshotStore(factory, _settings(tmp_path, url, edition="self_host"))
    client = _client_for(store)
    content = b"gstin,invoice_no\n27ABCDE1234F1Z5,INV-1\n"
    digest = hashlib.sha256(content).hexdigest()

    first = client.post(
        "/api/v1/snapshots",
        data={"kind": "register", "period": "2026-10"},
        files={"file": ("register.csv", content, "text/csv")},
    )
    assert first.status_code == 201
    body = first.json()
    assert body["duplicate"] is False
    assert body["snapshot"]["org_id"] == DEFAULT_ORG_ID
    assert body["snapshot"]["sha256"] == digest
    assert body["snapshot"]["storage"] == "fs"
    assert body["ingest_report"]["filename"] == "register.csv"

    second = client.post(
        "/api/v1/snapshots",
        data={"kind": "register", "period": "2026-10"},
        files={"file": ("register.csv", content, "text/csv")},
    )
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["snapshot"]["id"] == body["snapshot"]["id"]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Snapshot)) == 1

    bad_kind = client.post(
        "/api/v1/snapshots",
        data={"kind": "invoice", "period": "2026-10"},
        files={"file": ("register.csv", content, "text/csv")},
    )
    assert bad_kind.status_code == 422
    assert bad_kind.json()["error"]["code"] == "ingest_rejected"

    bad_period = client.post(
        "/api/v1/snapshots",
        data={"kind": "register", "period": "2026-13"},
        files={"file": ("register.csv", content, "text/csv")},
    )
    assert bad_period.status_code == 422
    assert bad_period.json()["error"]["code"] == "ingest_rejected"


def test_oversize_upload_rejected_with_error_code(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = SnapshotStore(
        factory,
        _settings(tmp_path, url, edition="self_host", limit_upload_mb=1),
    )
    _seed_org(factory)
    oversized = b"x" * (1024 * 1024 + 1)

    with pytest.raises(UploadTooLargeError) as exc_info:
        store.upload(
            org_id="org-1",
            kind="register",
            period="2026-10",
            filename="big.csv",
            content=oversized,
        )
    assert exc_info.value.code == "upload_too_large"
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Snapshot)) == 0

    client = _client_for(store)
    response = client.post(
        "/api/v1/snapshots",
        data={"kind": "register", "period": "2026-10"},
        files={"file": ("big.csv", oversized, "text/csv")},
    )
    assert response.status_code == 413
    error = response.json()["error"]
    assert error["code"] == "upload_too_large"
    assert error["details"]["limit_bytes"] == 1024 * 1024


@pytest.mark.parametrize("edition", ["self_host", "hosted"])
def test_org_storage_limit_rejects_new_content(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
    edition: str,
) -> None:
    tmp_path, url, factory = sqlite_db
    store = SnapshotStore(
        factory,
        _settings(
            tmp_path,
            url,
            edition=edition,
            limit_upload_mb=1,
            limit_storage_per_org_mb=1,
        ),
    )
    org_id = store.ensure_default_org()
    first_content = os.urandom(700_000)
    second_content = os.urandom(700_000)
    second_digest = hashlib.sha256(second_content).hexdigest()

    first = store.upload(
        org_id=org_id,
        kind="register",
        period="2026-10",
        filename="first.csv",
        content=first_content,
    )
    assert first.duplicate is False

    with pytest.raises(StorageLimitReachedError) as exc_info:
        store.upload(
            org_id=org_id,
            kind="register",
            period="2026-10",
            filename="second.csv",
            content=second_content,
        )
    assert exc_info.value.code == "storage_limit_reached"
    assert exc_info.value.details["limit_bytes"] == 1024 * 1024
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Snapshot)) == 1
    if edition == "self_host":
        assert not (tmp_path / "data" / "snapshots" / org_id / second_digest).exists()

    # A duplicate of the already-stored snapshot remains a no-op and is allowed.
    duplicate = store.upload(
        org_id=org_id,
        kind="register",
        period="2026-10",
        filename="first.csv",
        content=first_content,
    )
    assert duplicate.duplicate is True
    assert duplicate.snapshot["id"] == first.snapshot["id"]

    client = _client_for(store)
    response = client.post(
        "/api/v1/snapshots",
        data={"kind": "register", "period": "2026-10"},
        files={"file": ("second.csv", second_content, "text/csv")},
    )
    assert response.status_code == 413
    error = response.json()["error"]
    assert error["code"] == "storage_limit_reached"
    assert error["details"]["limit_mb"] == 1


def test_limit_defaults_follow_edition_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "LIMIT_UPLOAD_MB",
        "TAXRECON_LIMIT_UPLOAD_MB",
        "LIMIT_STORAGE_PER_ORG_MB",
        "TAXRECON_LIMIT_STORAGE_PER_ORG_MB",
    ):
        monkeypatch.delenv(name, raising=False)

    hosted = Settings(_env_file=None, edition="hosted")
    assert hosted.upload_limit_mb == 5
    assert hosted.storage_limit_mb == 25
    assert hosted.max_upload_bytes == 5 * 1024 * 1024
    assert hosted.max_storage_bytes == 25 * 1024 * 1024

    self_host = Settings(_env_file=None, edition="self_host")
    assert self_host.upload_limit_mb == 50
    assert self_host.storage_limit_mb == 0
    assert self_host.max_upload_bytes == 50 * 1024 * 1024
    assert self_host.max_storage_bytes is None

    monkeypatch.setenv("LIMIT_UPLOAD_MB", "7")
    monkeypatch.setenv("LIMIT_STORAGE_PER_ORG_MB", "13")
    custom = Settings(_env_file=None, edition="hosted")
    assert custom.upload_limit_mb == 7
    assert custom.storage_limit_mb == 13

    monkeypatch.delenv("LIMIT_UPLOAD_MB")
    monkeypatch.delenv("LIMIT_STORAGE_PER_ORG_MB")
    monkeypatch.setenv("TAXRECON_LIMIT_UPLOAD_MB", "9")
    monkeypatch.setenv("TAXRECON_LIMIT_STORAGE_PER_ORG_MB", "0")
    custom_prefixed = Settings(_env_file=None, edition="hosted")
    assert custom_prefixed.upload_limit_mb == 9
    assert custom_prefixed.storage_limit_mb == 0
    assert custom_prefixed.max_storage_bytes is None


def test_postgres_db_storage_roundtrip(tmp_path: Path) -> None:
    url = os.environ.get("TAXRECON_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TAXRECON_TEST_POSTGRES_URL not set (Postgres acceptance test)")
    if not url.startswith("postgresql"):
        pytest.fail("TAXRECON_TEST_POSTGRES_URL must be a Postgres URL")

    cleanup_engine = make_engine(url)
    try:
        with cleanup_engine.begin() as connection:
            connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
    finally:
        cleanup_engine.dispose()

    command.upgrade(_alembic_config(url), "head")
    engine = make_engine(url)
    try:
        factory = create_session_factory(engine)
        store = SnapshotStore(factory, _settings(tmp_path, url, edition="hosted"))
        _seed_org(factory)
        content = b'{"data":{"docdata":{"b2b":[]}}}' + b"y" * 4_000
        digest = hashlib.sha256(content).hexdigest()

        result = store.upload(
            org_id="org-1",
            kind="gstr2b",
            period="2026-10",
            filename="gstr2b.json",
            content=content,
        )
        assert result.snapshot["storage"] == "db"
        with factory() as session:
            row = session.get(Snapshot, result.snapshot["id"])
            assert row is not None
            assert row.storage == "db"
            assert row.storage_path is None
            assert row.raw_bytes is not None
            assert row.raw_bytes[:2] == b"\x1f\x8b"
            raw = gzip.decompress(row.raw_bytes)
            assert raw == content
            assert hashlib.sha256(raw).hexdigest() == digest == row.sha256
            assert store.load_content(row) == content

        duplicate = store.upload(
            org_id="org-1",
            kind="gstr2b",
            period="2026-10",
            filename="gstr2b.json",
            content=content,
        )
        assert duplicate.duplicate is True
        assert duplicate.snapshot["id"] == result.snapshot["id"]
    finally:
        engine.dispose()
