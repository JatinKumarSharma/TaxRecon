"""P4-05 decision integration: a diagnosed exception stores its decision card.

Drives the real pipeline (upload → run → worker) and the diagnosis endpoints
with a fake provider, then checks the decision fields on the exception row
and the decision card in the response body.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import ExceptionRow
from taxrecon.main import create_app
from taxrecon.rules.decision import compute_exception_decision
from taxrecon.services.diagnosis import DiagnosisService
from taxrecon.services.runs import RunService
from taxrecon.services.snapshots import SnapshotStore

ROOT = Path(__file__).resolve().parents[2]
VALID = "27AAAPZ1234C1Z2"
OTHER_SUPPLIER = "29BBBQU5678D1Z7"  # same kind of fake PAN-format GSTIN, different PAN


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture
def sqlite_db(tmp_path: Path) -> Iterator[tuple[Path, str, sessionmaker[Session]]]:
    db_path = tmp_path / "decision.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    command.upgrade(_alembic_config(url), "head")
    engine = make_engine(url)
    try:
        yield tmp_path, url, create_session_factory(engine)
    finally:
        engine.dispose()


def _register_csv(
    rows: list[tuple[str, int, int, int, str, str]],
) -> bytes:
    header = (
        "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,"
        "Doc Type,Is RCM,Item Description\n"
    )
    lines = [header]
    for inv, taxable, igst, total, gstin, description in rows:
        lines.append(
            f"{gstin},{inv},2026-10-05,{taxable / 100:.2f},{igst / 100:.2f},"
            f"0.00,0.00,0.00,{total / 100:.2f},Invoice,No,{description}\n"
        )
    return "".join(lines).encode()


def _two_b_json(rows: list[tuple[str, int, int, int]] | None = None) -> bytes:
    if rows is None:
        rows = [("QX-1", 118, 100, 18)]  # other-supplier filings only
    blocks = []
    for inv, val, txval, iamt in rows:
        ctin = VALID if inv != "QX-1" else OTHER_SUPPLIER
        blocks.append(
            {
                "ctin": ctin,
                "inv": [
                    {
                        "inum": inv,
                        "idt": "2026-10-05",
                        "val": val,
                        "inv_typ": "B2B",
                        "itm_det": [{"txval": txval, "iamt": iamt}],
                    }
                ],
            }
        )
    return json.dumps({"data": {"docdata": {"b2b": blocks}}}).encode()


#: One matchable VALID line, one blocked-description line, and one line whose
#: supplier is wholly absent from 2B (time-barred chase case).
MIXED_REGISTER = _register_csv(
    [
        ("INV-FULL", 100000, 18000, 118000, VALID, ""),
        ("INV-BLOCK", 50000, 9000, 59000, VALID, "motor vehicle - company SUV"),
        ("INV-TIMING", 80000, 14400, 94400, OTHER_SUPPLIER, ""),
    ]
)
MIXED_2B = _two_b_json([("INV-FULL", 1180, 1000, 180)])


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


def _run(store: SnapshotStore, org_id: str, period: str) -> None:
    service = RunService(store)
    created = service.create_run(org_id, period)
    assert service.run_pending_jobs("worker-1") == 1
    finished = service.get_run(org_id, created["run_id"])
    assert finished is not None
    assert finished["status"] == "completed"


def _exception_id(factory: sessionmaker[Session], key: str) -> str:
    with factory() as session:
        row = session.scalar(select(ExceptionRow).where(ExceptionRow.invoice_key == key))
        assert row is not None
        return row.id


def _exception_row(factory: sessionmaker[Session], exception_id: str) -> ExceptionRow:
    with factory() as session:
        row = session.scalar(select(ExceptionRow).where(ExceptionRow.id == exception_id))
        assert row is not None
        session.expunge(row)
        return row


@contextmanager
def _env(
    tmp_path: Path,
    url: str,
    factory: sessionmaker[Session],
) -> Iterator[SimpleNamespace]:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url=url,
        secret_key="test-secret-key-0123456789abcdef",
        edition="self_host",
        platform_llm_enabled=False,
    )
    service = DiagnosisService(factory, settings)
    app = create_app()
    app.state.diagnosis_service = service
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, service=service)


def test_diagnose_persists_do_not_claim_for_blocked_description(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = SnapshotStore(create_session_factory(make_engine(url)), _make_settings(tmp_path, url))
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVBLOCK")

    with _env(tmp_path, url, factory) as env:
        response = env.client.post(f"/api/v1/exceptions/{exception_id}/diagnose")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "diagnosed"
        assert body["decision"]["recommended_action"] == "do_not_claim"
        assert body["decision"]["interest_exposure_paise"] is None
        assert "not legal or tax advice" in body["decision"]["disclaimer"].lower()
        assert body["decision"]["deadlines"]["s16_4_cutoff"] == "2027-11-30"

    row = _exception_row(factory, exception_id)
    assert row.recommended_action == "do_not_claim"
    assert row.interest_exposure_paise is None
    assert row.decision_notes_json is not None
    assert "not legal or tax advice" in json.dumps(row.decision_notes_json).lower()
    assert row.deadlines_json is not None
    assert row.deadlines_json["gstr3b_due_date"] == "2026-11-20"
    assert row.deadlines_json["ims_action_deadline"] == "2026-11-20"


def test_diagnose_persists_chase_supplier_with_zero_interest_before_utilization(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = SnapshotStore(create_session_factory(make_engine(url)), _make_settings(tmp_path, url))
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVTIMING")

    with _env(tmp_path, url, factory) as env:
        response = env.client.post(f"/api/v1/exceptions/{exception_id}/diagnose")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "diagnosed"
        assert body["label"] == "supplier_not_filed"
        assert body["decision"]["recommended_action"] == "chase_supplier"
        # assumed utilisation (2026-11-20) is after the period-end anchor (2026-10-31)
        assert body["decision"]["interest_exposure_paise"] is None

    row = _exception_row(factory, exception_id)
    assert row.recommended_action == "chase_supplier"
    assert row.interest_exposure_paise is None

    # the same exception, judged after the 3B due date, carries positive exposure
    with factory() as session:
        decision = compute_exception_decision(
            session, row, as_of_date=datetime(2026, 12, 31, tzinfo=UTC).date()
        )
        assert decision.recommended_action == "chase_supplier"
        assert decision.interest_exposure_paise is not None
        assert decision.interest_exposure_paise > 0
        assert any("Interest exposure" in note for note in decision.notes)


def _make_settings(tmp_path: Path, url: str) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url=url,
        secret_key="test-secret-key-0123456789abcdef",
    )
