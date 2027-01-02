"""P1-07 run service + job worker: queue, execute, 409, resume, retry, caps."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.api.errors import RunInProgressError
from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import InvoiceLine, Job, Match, ReconRun, utcnow
from taxrecon.main import create_app
from taxrecon.services.runs import MAX_JOB_ATTEMPTS, RunService
from taxrecon.services.snapshots import SnapshotStore

ROOT = Path(__file__).resolve().parents[2]
VALID = "27AAAPZ1234C1Z2"


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture
def sqlite_db(tmp_path: Path) -> Iterator[tuple[Path, str, sessionmaker[Session]]]:
    db_path = tmp_path / "runs.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    command.upgrade(_alembic_config(url), "head")
    engine = make_engine(url)
    try:
        yield tmp_path, url, create_session_factory(engine)
    finally:
        engine.dispose()


def _settings(tmp_path: Path, url: str, **overrides: object) -> Settings:
    values: dict[str, object] = {"data_dir": tmp_path / "data", "database_url": url}
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


_REGISTER_HEADER = (
    "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,Doc Type,Is RCM\n"
)

REGISTER_CSV = (
    "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,Doc Type,Is RCM\n"
    f"{VALID},INV-1,2026-10-05,1000.00,180.00,0.00,0.00,0.00,1180.00,Invoice,No\n"
    f"{VALID},INV-2,2026-10-06,2000.00,360.00,0.00,0.00,0.00,2360.00,Invoice,No\n"
    f"{VALID},INV-3,2026-10-07,500.00,90.00,0.00,0.00,0.00,590.00,Invoice,No\n"
).encode()


def _gstr2b_json(invoices: list[tuple[str, int, int, int]]) -> bytes:
    blocks = []
    for invoice_no, total, taxable, tax in invoices:
        blocks.append(
            {
                "ctin": VALID,
                "inv": [
                    {
                        "inum": invoice_no,
                        "idt": "2026-10-05",
                        "val": total,
                        "inv_typ": "B2B",
                        "itm_det": [{"txval": taxable, "iamt": tax}],
                    }
                ],
            }
        )
    return json.dumps({"data": {"docdata": {"b2b": blocks}}}).encode()


TWO_B_OK = _gstr2b_json(
    [("INV-1", 1180, 1000, 180), ("INV-2", 2360, 2000, 360), ("INV-9", 999, 899, 100)]
)


def _make_store(tmp_path: Path, url: str, **overrides: object) -> SnapshotStore:
    factory = create_session_factory(make_engine(url))
    return SnapshotStore(factory, _settings(tmp_path, url, **overrides))


def _upload_period_snapshots(store: SnapshotStore, org_id: str, period: str) -> None:
    store.upload(
        org_id=org_id,
        kind="register",
        period=period,
        filename="register.csv",
        content=REGISTER_CSV,
    )
    store.upload(
        org_id=org_id, kind="gstr2b", period=period, filename="gstr2b.json", content=TWO_B_OK
    )


# --- queued -> completed --------------------------------------------------------


def test_run_executes_queued_to_completed(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    _tmp, _url, _factory = sqlite_db
    store = _make_store(_tmp, _url)
    org_id = store.ensure_default_org()
    _upload_period_snapshots(store, org_id, "2026-10")
    service = RunService(store)

    created = service.create_run(org_id, "2026-10")
    assert created["status"] == "queued"

    assert service.run_pending_jobs("worker-1") == 1

    run = service.get_run(org_id, created["run_id"])
    assert run is not None
    assert run["status"] == "completed"
    assert run["summary"]["bucket_counts"] == {"matched": 4, "missing": 1, "open": 1}
    assert run["summary"]["tier_counts"] == {"T0": 4}
    assert run["summary"]["lines"] == {"register": 3, "gstr2b": 3}
    assert run["error"] is None

    with store.session_factory() as session:
        lines = session.scalars(select(InvoiceLine)).all()
        assert len(lines) == 6
        matches = session.scalars(select(Match)).all()
        # 2 pair rows + 1 open register row + 1 missing gstr2b row.
        assert len(matches) == 4
        pairs = [
            (m.register_line_id, m.gstr2b_line_id, m.bucket, m.tier)
            for m in matches
            if m.bucket == "matched"
        ]
        assert len(pairs) == 2
        assert all(tier == "T0" for _r, _b, _bucket, tier in pairs)
        assert all(r and b for r, b, _bucket, _tier in pairs)
        buckets = {m.bucket for m in matches}
        assert buckets == {"matched", "open", "missing"}


def test_run_api_endpoints(sqlite_db: tuple[Path, str, sessionmaker[Session]]) -> None:
    _tmp, _url, _factory = sqlite_db
    store = _make_store(_tmp, _url)
    org_id = store.ensure_default_org()
    app = create_app()
    app.state.snapshot_store = store
    with TestClient(app) as client:
        # The period has no snapshots yet: a clear 422 names the missing kind.
        no_snapshot = client.post("/api/v1/runs", json={"period": "2026-10"})
        assert no_snapshot.status_code == 422
        assert no_snapshot.json()["error"]["code"] == "ingest_rejected"
        assert "register" in no_snapshot.json()["error"]["message"]

        bad_period = client.post("/api/v1/runs", json={"period": "2026-13"})
        assert bad_period.status_code == 422

        _upload_period_snapshots(store, org_id, "2026-10")
        created = client.post("/api/v1/runs", json={"period": "2026-10"})
        assert created.status_code == 202
        run_id = created.json()["run_id"]

        conflict = client.post("/api/v1/runs", json={"period": "2026-10"})
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "run_in_progress"

        RunService(store).run_pending_jobs("worker-1")

        got = client.get(f"/api/v1/runs/{run_id}")
        assert got.status_code == 200
        assert got.json()["status"] == "completed"

        results = client.get(f"/api/v1/runs/{run_id}/results", params={"bucket": "matched"})
        assert results.status_code == 200
        body = results.json()
        assert len(body["results"]) == 2
        first = body["results"][0]
        assert first["register"]["invoice_no"] in {"INV-1", "INV-2"}
        assert first["gstr2b"]["total_paise"] == first["register"]["total_paise"]

        paginated = client.get(f"/api/v1/runs/{run_id}/results", params={"limit": 2, "cursor": 0})
        assert paginated.status_code == 200
        assert len(paginated.json()["results"]) == 2
        assert paginated.json()["next_cursor"] is not None

        missing = client.get("/api/v1/runs/does-not-exist")
        assert missing.status_code == 404


# --- 409 run_in_progress and idempotent re-runs ----------------------------------


def test_second_concurrent_run_conflicts_and_reruns_work(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    _tmp, _url, _factory = sqlite_db
    store = _make_store(_tmp, _url)
    org_id = store.ensure_default_org()
    _upload_period_snapshots(store, org_id, "2026-10")
    service = RunService(store)

    first = service.create_run(org_id, "2026-10")
    with pytest.raises(RunInProgressError) as exc_info:
        service.create_run(org_id, "2026-10")
    assert exc_info.value.code == "run_in_progress"

    service.run_pending_jobs("worker-1")
    assert service.get_run(org_id, first["run_id"])["status"] == "completed"

    # A re-run after completion is allowed and reuses the derived lines.
    second = service.create_run(org_id, "2026-10")
    service.run_pending_jobs("worker-1")
    second_run = service.get_run(org_id, second["run_id"])
    assert second_run["status"] == "completed"
    first_summary = service.get_run(org_id, first["run_id"])["summary"]
    second_summary = second_run["summary"]
    # Everything except the exception block is identical between re-runs;
    # the exception store is idempotent - the first run opened the two
    # exceptions, the re-run finds them already open with the same period
    # and bumps nothing.
    assert second_summary["bucket_counts"] == first_summary["bucket_counts"]
    assert second_summary["tier_counts"] == first_summary["tier_counts"]
    assert second_summary["lines"] == first_summary["lines"]
    assert first_summary["exceptions"] == {
        "created": 2,
        "updated": 0,
        "closed": 0,
        "skipped_no_key": 0,
    }
    assert second_summary["exceptions"] == {
        "created": 0,
        "updated": 0,
        "closed": 0,
        "skipped_no_key": 0,
    }

    with store.session_factory() as session:
        # Lines were rebuilt once, not duplicated by the second run.
        assert len(session.scalars(select(InvoiceLine)).all()) == 6
        runs = session.scalars(select(ReconRun)).all()
        assert len(runs) == 2


# --- worker restart and stale leases ---------------------------------------------


def test_queued_job_resumes_after_worker_restart(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    _tmp, _url, _factory = sqlite_db
    store = _make_store(_tmp, _url)
    org_id = store.ensure_default_org()
    _upload_period_snapshots(store, org_id, "2026-10")
    created = RunService(store).create_run(org_id, "2026-10")

    # A brand-new worker instance (post-restart) picks up the queued job.
    restarted = RunService(store)
    assert restarted.run_pending_jobs("worker-2") == 1
    assert restarted.get_run(org_id, created["run_id"])["status"] == "completed"


def test_stale_running_lease_is_requeued_at_boot(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    _tmp, _url, _factory = sqlite_db
    store = _make_store(_tmp, _url)
    org_id = store.ensure_default_org()
    _upload_period_snapshots(store, org_id, "2026-10")
    service = RunService(store)
    created = service.create_run(org_id, "2026-10")

    claimed = service.claim_next_job("worker-crashed")
    assert claimed is not None
    # Simulate a crash: the lease expires with the job still "running".
    with store.session_factory() as session:
        job = session.get(Job, claimed["id"])
        assert job is not None
        job.lease_expires_at = utcnow()
        session.commit()

    assert service.requeue_stale_jobs() == 1
    with store.session_factory() as session:
        job = session.get(Job, claimed["id"])
        assert job is not None
        assert job.status == "queued"
        run = session.get(ReconRun, created["run_id"])
        assert run is not None
        assert run.status == "queued"

    assert service.run_pending_jobs("worker-2") == 1
    assert service.get_run(org_id, created["run_id"])["status"] == "completed"
    with store.session_factory() as session:
        job = session.get(Job, claimed["id"])
        assert job is not None
        assert job.status == "done"


# --- retry behaviour --------------------------------------------------------------


def test_transient_failure_retries_then_fails(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    _tmp, _url, _factory = sqlite_db
    store = _make_store(_tmp, _url)
    org_id = store.ensure_default_org()
    with store.session_factory() as session:
        session.add(
            Job(
                id="job-missing-run",
                org_id=org_id,
                kind="recon_run",
                payload_json={"run_id": "no-such-run"},
                run_key="recon-run:no-such-run",
                status="queued",
            )
        )
        session.commit()

    executed = RunService(store).run_pending_jobs("worker-1", backoff_seconds=0)
    assert executed == MAX_JOB_ATTEMPTS

    with store.session_factory() as session:
        job = session.get(Job, "job-missing-run")
        assert job is not None
        assert job.status == "failed"
        assert job.attempts == MAX_JOB_ATTEMPTS
        assert "does not exist" in (job.error or "")


# --- per-upload line cap -----------------------------------------------------------


def test_line_cap_fails_the_run(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    _tmp, _url, _factory = sqlite_db
    store = _make_store(_tmp, _url, limit_lines_per_upload=2)
    org_id = store.ensure_default_org()
    _upload_period_snapshots(store, org_id, "2026-10")
    service = RunService(store)

    created = service.create_run(org_id, "2026-10")
    service.run_pending_jobs("worker-1", backoff_seconds=0)

    run = service.get_run(org_id, created["run_id"])
    assert run is not None
    assert run["status"] == "failed"
    assert "more than 2" in (run["error"] or "")
    with store.session_factory() as session:
        job = session.scalars(select(Job)).all()
        assert len(job) == 1
        assert job[0].status == "failed"


# --- T3 carry-forward through the service ------------------------------------------


def test_carry_forward_links_across_periods(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    _tmp, _url, _factory = sqlite_db
    store = _make_store(_tmp, _url)
    org_id = store.ensure_default_org()

    # Month 2 is ingested first: its register lacks INV-9, its 2B has it.
    store.upload(
        org_id=org_id,
        kind="register",
        period="2026-11",
        filename="register-11.csv",
        content=(
            _REGISTER_HEADER
            + f"{VALID},INV-8,2026-11-05,1000.00,180.00,0.00,0.00,0.00,1180.00,Invoice,No\n"
        ).encode(),
    )
    store.upload(
        org_id=org_id,
        kind="gstr2b",
        period="2026-11",
        filename="gstr2b-11.json",
        content=_gstr2b_json([("INV-8", 1180, 1000, 180), ("INV-9", 1180, 1000, 180)]),
    )
    service = RunService(store)
    month2 = service.create_run(org_id, "2026-11")
    service.run_pending_jobs("worker-1")

    # Month 1: the register holds INV-9, its 2B does not.
    store.upload(
        org_id=org_id,
        kind="register",
        period="2026-10",
        filename="register-10.csv",
        content=(
            _REGISTER_HEADER
            + f"{VALID},INV-9,2026-10-06,1000.00,180.00,0.00,0.00,0.00,1180.00,Invoice,No\n"
        ).encode(),
    )
    store.upload(
        org_id=org_id,
        kind="gstr2b",
        period="2026-10",
        filename="gstr2b-10.json",
        content=_gstr2b_json([("INV-1", 1180, 1000, 180)]),
    )
    month1 = service.create_run(org_id, "2026-10")
    service.run_pending_jobs("worker-1")

    run = service.get_run(org_id, month1["run_id"])
    assert run is not None
    assert run["status"] == "completed"
    assert run["summary"]["tier_counts"] == {"T3": 1}
    assert run["summary"]["bucket_counts"] == {"matched": 1, "missing": 1}

    results = service.get_run_results(org_id, month1["run_id"], bucket="matched")
    assert results is not None
    matched = results["results"][0]
    assert matched["tier"] == "T3"
    assert matched["method_notes"]["method"] == "t3_carry_from:2026-11"
    assert matched["method_notes"]["notes"] == ["carry_from:2026-11"]
    assert matched["register"]["invoice_no"] == "INV-9"

    with store.session_factory() as session:
        run_row = session.get(ReconRun, month2["run_id"])
        assert run_row is not None
        assert run_row.status == "completed"


# --- Postgres parity -----------------------------------------------------------------


def test_run_executes_on_postgres(tmp_path: Path) -> None:
    import os

    url = os.environ.get("TAXRECON_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TAXRECON_TEST_POSTGRES_URL not set (Postgres acceptance test)")
    if not url.startswith("postgresql"):
        pytest.fail("TAXRECON_TEST_POSTGRES_URL must be a Postgres URL")

    from sqlalchemy import text

    cleanup = make_engine(url)
    try:
        with cleanup.begin() as connection:
            connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
    finally:
        cleanup.dispose()

    command.upgrade(_alembic_config(url), "head")
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload_period_snapshots(store, org_id, "2026-10")
    service = RunService(store)
    created = service.create_run(org_id, "2026-10")
    service.run_pending_jobs("worker-pg")
    run = service.get_run(org_id, created["run_id"])
    assert run is not None
    assert run["status"] == "completed"
    assert run["summary"]["bucket_counts"] == {"matched": 4, "missing": 1, "open": 1}
