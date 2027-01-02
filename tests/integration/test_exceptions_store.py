"""P4-01 exception store: upsert on run and auto-close (plan 05; doc 02 §6.3).

Cross-month behaviour is the whole point of the store, so these tests drive
several monthly runs through the real pipeline (upload → run → worker) and
then read the exceptions and exception_events tables directly. The done-when
scenarios from the plan:

* the same key across two months updates one open row (first_seen kept);
* a later match closes it with ``matched_later_2b`` and a ``closed`` event;
* a new exception can open after close.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import ExceptionEvent, ExceptionRow, Org, ReconRun, utcnow
from taxrecon.services.exceptions import apply_exception_store
from taxrecon.services.runs import RunService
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
    db_path = tmp_path / "exceptions.db"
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


def _register_csv(rows: list[tuple[str, int, int, int, int]]) -> bytes:
    """rows: (invoice_no, taxable, igst, cgst_sgst_pair, total) — all in paise-free rupees."""
    header = (
        "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,Doc Type,Is RCM\n"
    )
    lines = [header]
    for inv, taxable, igst, cgst_sgst, total in rows:
        half = cgst_sgst / 2
        lines.append(
            f"{VALID},{inv},2026-10-05,{taxable / 100:.2f},{igst / 100:.2f},"
            f"{half / 100:.2f},{half / 100:.2f},0.00,{total / 100:.2f},Invoice,No\n"
        )
    return "".join(lines).encode()


def _two_b_json(rows: list[tuple[str, int, int, int, int, int]]) -> bytes:
    """rows: (invoice_no, val, txval, iamt, camt, samt) in RUPEES."""
    blocks = []
    for inv, val, txval, iamt, camt, samt in rows:
        item = {"txval": txval, "iamt": iamt, "camt": camt, "samt": samt}
        blocks.append(
            {
                "ctin": VALID,
                "inv": [
                    {
                        "inum": inv,
                        "idt": "2026-10-05",
                        "val": val,
                        "inv_typ": "B2B",
                        "itm_det": [item],
                    }
                ],
            }
        )
    return json.dumps({"data": {"docdata": {"b2b": blocks}}}).encode()


REGISTER_V1 = _register_csv(
    [
        ("INV-1", 100000, 18000, 0, 118000),
        ("INV-2", 200000, 36000, 0, 236000),
        ("INV-3", 50000, 9000, 0, 59000),
    ]
)
TWO_B_V1 = _two_b_json(
    [
        ("INV-1", 1180, 1000, 180, 0, 0),
        ("INV-2", 2360, 2000, 360, 0, 0),
        ("INV-9", 999, 899, 100, 0, 0),
    ]
)
TWO_B_CORE = _two_b_json(
    [
        ("INV-1", 1180, 1000, 180, 0, 0),
        ("INV-2", 2360, 2000, 360, 0, 0),
    ]
)
TWO_B_WITH_INV_3 = _two_b_json(
    [
        ("INV-1", 1180, 1000, 180, 0, 0),
        ("INV-2", 2360, 2000, 360, 0, 0),
        ("INV-3", 590, 500, 90, 0, 0),
    ]
)
TWO_B_WITH_INV_3_DIFF = _two_b_json(
    [
        ("INV-1", 1180, 1000, 180, 0, 0),
        ("INV-2", 2360, 2000, 360, 0, 0),
        ("INV-3", 590, 500, 0, 45, 45),
    ]
)
TWO_B_WITH_INV_9 = _two_b_json(
    [
        ("INV-1", 1180, 1000, 180, 0, 0),
        ("INV-2", 2360, 2000, 360, 0, 0),
        ("INV-9", 999, 899, 100, 0, 0),
    ]
)
REGISTER_WITH_INV_9 = _register_csv(
    [
        ("INV-1", 100000, 18000, 0, 118000),
        ("INV-2", 200000, 36000, 0, 236000),
        ("INV-9", 89900, 10000, 0, 99900),
    ]
)


def _make_store(tmp_path: Path, url: str, **overrides: object) -> SnapshotStore:
    factory = create_session_factory(make_engine(url))
    return SnapshotStore(factory, _settings(tmp_path, url, **overrides))


def _upload(
    store: SnapshotStore,
    org_id: str,
    period: str,
    register: bytes | None = None,
    two_b: bytes | None = None,
) -> None:
    if register is not None:
        store.upload(
            org_id=org_id,
            kind="register",
            period=period,
            filename="register.csv",
            content=register,
        )
    if two_b is not None:
        store.upload(
            org_id=org_id,
            kind="gstr2b",
            period=period,
            filename="gstr2b.json",
            content=two_b,
        )


def _run(store: SnapshotStore, org_id: str, period: str) -> dict[str, object]:
    service = RunService(store)
    created = service.create_run(org_id, period)
    assert service.run_pending_jobs("worker-1") == 1
    finished = service.get_run(org_id, created["run_id"])
    assert finished is not None
    assert finished["status"] == "completed"
    return finished


def _exceptions(session: Session) -> list[ExceptionRow]:
    return list(session.scalars(select(ExceptionRow).order_by(ExceptionRow.created_at)))


def _events(session: Session) -> list[ExceptionEvent]:
    return list(session.scalars(select(ExceptionEvent).order_by(ExceptionEvent.created_at)))


# --- creation and upsert across months -----------------------------------------


def test_exception_created_on_first_run(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, _factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_V1)

    run = _run(store, org_id, "2026-10")
    summary = run["summary"]["exceptions"]  # type: ignore[index]
    assert summary == {"created": 2, "updated": 0, "closed": 0, "skipped_no_key": 0}

    with store.session_factory() as session:
        rows = _exceptions(session)
        assert len(rows) == 2
        by_key = {(row.supplier_gstin, row.invoice_key): row for row in rows}
        open_row = next(row for row in rows if row.side == "register")
        missing_row = next(row for row in rows if row.side == "gstr2b")
        assert open_row.status == "open"
        assert open_row.first_seen_period == "2026-10"
        assert open_row.last_seen_period == "2026-10"
        assert open_row.amount_paise == 59000
        assert open_row.diagnosis_status == "not_requested"
        assert missing_row.amount_paise == 99900
        assert all(row.org_id == org_id for row in by_key.values())

        events = _events(session)
        assert [event.event for event in events].count("opened") == 2
        assert all(event.actor_type == "system" for event in events)


def test_same_key_across_months_updates_one_open_row(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, _factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_V1)
    _run(store, org_id, "2026-10")

    # November: INV-3 (register) is still unmatched and INV-9 is absent from
    # the 2B — only the register-side exception persists and moves forward.
    _upload(store, org_id, "2026-11", REGISTER_V1, TWO_B_CORE)
    run = _run(store, org_id, "2026-11")
    summary = run["summary"]["exceptions"]  # type: ignore[index]
    assert summary == {"created": 0, "updated": 1, "closed": 0, "skipped_no_key": 0}

    with store.session_factory() as session:
        rows = [row for row in _exceptions(session) if row.side == "register"]
        assert len(rows) == 1  # one open row, not two
        row = rows[0]
        assert row.first_seen_period == "2026-10"
        assert row.last_seen_period == "2026-11"

        updated = [event for event in _events(session) if event.event == "updated"]
        assert len(updated) == 1
        assert updated[0].before_json is not None
        assert updated[0].after_json is not None
        assert updated[0].after_json["last_seen_period"] == "2026-11"


# --- auto-close from a later match --------------------------------------------


def test_later_match_closes_exception_with_event(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, _factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_V1)
    _run(store, org_id, "2026-10")

    # November: the supplier filed late — the 2B now contains INV-3.
    _upload(store, org_id, "2026-11", REGISTER_V1, TWO_B_WITH_INV_3)
    run = _run(store, org_id, "2026-11")
    summary = run["summary"]["exceptions"]  # type: ignore[index]
    assert summary == {"created": 0, "updated": 0, "closed": 1, "skipped_no_key": 0}
    assert run["summary"]["bucket_counts"]["matched"] == 6  # type: ignore[index]

    with store.session_factory() as session:
        rows = _exceptions(session)
        register_row = next(row for row in rows if row.side == "register")
        assert register_row.status == "closed"
        assert register_row.closed_reason == "matched_later_2b"
        assert register_row.diagnosis_status == "diagnosed"
        assert register_row.diagnosis_label == "timing_late_filing"
        assert register_row.label_source == "deterministic"
        assert register_row.diagnosis_confidence == 1.0
        assert register_row.closed_at is not None
        # The 2B-side INV-9 exception is not closed by a register-side match here.
        missing_row = next(row for row in rows if row.side == "gstr2b")
        assert missing_row.status == "open"

        closed = [event for event in _events(session) if event.event == "closed"]
        assert len(closed) == 1
        assert closed[0].before_json is not None
        assert closed[0].before_json["status"] == "open"
        assert closed[0].after_json is not None
        assert closed[0].after_json["status"] == "closed"
        assert closed[0].after_json["closed_reason"] == "matched_later_2b"


def test_gstr2b_side_exception_closes_matched_later_register(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, _factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_V1)
    _run(store, org_id, "2026-10")

    # November: the buyer books INV-9 — the 2B-side exception closes.
    _upload(store, org_id, "2026-11", REGISTER_WITH_INV_9, TWO_B_WITH_INV_9)
    run = _run(store, org_id, "2026-11")
    summary = run["summary"]["exceptions"]  # type: ignore[index]
    assert summary["closed"] == 1

    with store.session_factory() as session:
        rows = _exceptions(session)
        missing_row = next(row for row in rows if row.side == "gstr2b")
        assert missing_row.status == "closed"
        assert missing_row.closed_reason == "matched_later_register"
        # INV-3 (register side) was not in either November input: untouched.
        register_row = next(row for row in rows if row.side == "register")
        assert register_row.status == "open"
        assert register_row.last_seen_period == "2026-10"


def test_matched_with_diff_auto_closes_but_never_creates(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, _factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_V1)
    _run(store, org_id, "2026-10")

    # November: the late 2B arrives with INV-3 split across CGST+SGST —
    # same total, tax-head deltas beyond tolerance → matched_with_diff.
    _upload(store, org_id, "2026-11", REGISTER_V1, TWO_B_WITH_INV_3_DIFF)
    run = _run(store, org_id, "2026-11")
    summary = run["summary"]["exceptions"]  # type: ignore[index]
    assert summary["created"] == 0
    assert summary["closed"] == 1
    assert run["summary"]["bucket_counts"]["matched_with_diff"] == 2  # type: ignore[index]


def test_new_exception_opens_after_close(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, _factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_V1)
    _run(store, org_id, "2026-10")
    _upload(store, org_id, "2026-11", REGISTER_V1, TWO_B_WITH_INV_3)
    _run(store, org_id, "2026-11")

    # January: INV-3 is unmatched again (the 2B drop-out this time is on its side).
    _upload(store, org_id, "2027-01", REGISTER_V1, TWO_B_WITH_INV_9)
    run = _run(store, org_id, "2027-01")
    summary = run["summary"]["exceptions"]  # type: ignore[index]
    assert summary["created"] == 1

    with store.session_factory() as session:
        rows = [row for row in _exceptions(session) if row.side == "register"]
        assert len(rows) == 2
        closed_row = next(row for row in rows if row.status == "closed")
        open_row = next(row for row in rows if row.status == "open")
        assert closed_row.first_seen_period == "2026-10"
        assert closed_row.closed_reason == "matched_later_2b"
        assert open_row.first_seen_period == "2027-01"
        assert open_row.last_seen_period == "2027-01"


# --- idempotency and unkeyable lines ------------------------------------------


def test_rerun_same_period_is_idempotent(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, _factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_V1)
    _run(store, org_id, "2026-10")
    rerun = _run(store, org_id, "2026-10")

    summary = rerun["summary"]["exceptions"]  # type: ignore[index]
    assert summary == {"created": 0, "updated": 0, "closed": 0, "skipped_no_key": 0}

    with store.session_factory() as session:
        assert [event.event for event in _events(session)].count("opened") == 2
        assert len(_exceptions(session)) == 2


def test_lines_without_key_are_counted_not_upserted(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    _tmp_path, _url, factory = sqlite_db
    with factory() as session:
        org_id = str(uuid.uuid4())

        session.add(Org(id=org_id, name="Org", slug=str(uuid.uuid4()), kind="customer"))
        run = ReconRun(
            id=str(uuid.uuid4()),
            org_id=org_id,
            period="2026-10",
            status="completed",
            engine_version="test",
            rules_version="test",
            snapshot_ids_json=[],
            created_at=utcnow(),
        )
        session.add(run)
        session.commit()

        engine_by_id = {
            "line-a": SimpleNamespace(
                gstin="", invoice_key="K1", side="register", total_paise=1000
            ),
            "line-b": SimpleNamespace(
                gstin=VALID, invoice_key="", side="register", total_paise=1000
            ),
        }
        outcomes = {
            "line-a": SimpleNamespace(bucket="open"),
            "line-b": SimpleNamespace(bucket="open"),
        }
        result = apply_exception_store(session, run, engine_by_id, outcomes)
        assert result == {"created": 0, "updated": 0, "closed": 0, "skipped_no_key": 2}
        assert session.scalars(select(ExceptionRow)).all() == []
