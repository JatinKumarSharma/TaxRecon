"""P4-03 diagnosis pre-pass: deterministic labels, needs_model, no model calls.

Drives the real pipeline (upload → run → worker) and then the pre-pass over the
created exceptions. The done-when scenarios from the plan:

* a pre-passed exception provably makes no model call (the router entry
  points are patched to raise if touched);
* an exception the rules can prove is diagnosed without a model;
* an exception the rules cannot prove returns needs_model, never a guess.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import ExceptionRow, Org
from taxrecon.llm.router import LLMRouter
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
    db_path = tmp_path / "prepass.db"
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


def _make_store(tmp_path: Path, url: str) -> SnapshotStore:
    factory = create_session_factory(make_engine(url))
    return SnapshotStore(factory, _settings(tmp_path, url))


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


def _exception_id(session_factory: sessionmaker[Session], key_fragment: str) -> str:
    with session_factory() as session:
        row = session.scalar(
            select(ExceptionRow).where(ExceptionRow.invoice_key.contains(key_fragment))
        )
        assert row is not None
        return row.id


def _register_csv(
    rows: list[tuple[str, int, int, int, str, str]],
) -> bytes:
    """rows: (invoice_no, taxable, igst, total, is_rcm, item_description) — paise."""
    header = (
        "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,"
        "Doc Type,Is RCM,Item Description\n"
    )
    lines = [header]
    for inv, taxable, igst, total, is_rcm, description in rows:
        lines.append(
            f"{VALID},{inv},2026-10-05,{taxable / 100:.2f},{igst / 100:.2f},"
            f"0.00,0.00,0.00,{total / 100:.2f},Invoice,{is_rcm},{description}\n"
        )
    return "".join(lines).encode()


def _two_b_json(rows: list[tuple[str, int, int, int]] | None = None) -> bytes:
    """rows: (invoice_no, val, txval, iamt) — RUPEES. None means empty 2B."""
    if rows is None:
        rows = [("QX-1", 118, 100, 18)]  # other-supplier filings only
    blocks = []
    for inv, val, txval, iamt in rows:
        ctin = VALID if inv != "QX-1" else "29BBBQU5678D1Z7"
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


def test_register_exception_with_blocked_description_is_diagnosed_deterministically(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    register = _register_csv(
        [
            ("INV-FULL", 100000, 18000, 118000, "No", ""),
            ("INV-BLOCK", 50000, 9000, 59000, "No", "motor vehicle - company SUV"),
        ]
    )
    two_b = _two_b_json([("INV-FULL", 1180, 1000, 180)])
    _upload(store, org_id, "2026-10", register, two_b)
    _run(store, org_id, "2026-10")

    from taxrecon.rules.diagnosis_prepass import prepass_for_exception

    with factory() as session:
        exception_id = _exception_id(factory, "BLOCK")
        decision = prepass_for_exception(session, org_id, exception_id)
        assert decision.status == "diagnosed"
        assert decision.cause == "sec_17_5_blocked"
        assert decision.confidence == 1.0
        assert decision.rule == "sec_17_5_blocked"
        assert decision.labelled_lines


def test_prepass_makes_no_model_call(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    register = _register_csv(
        [
            ("INV-FULL", 100000, 18000, 118000, "No", ""),
            ("INV-MISSING", 50000, 9000, 59000, "No", ""),
        ]
    )
    two_b = _two_b_json([("INV-FULL", 1180, 1000, 180)])
    _upload(store, org_id, "2026-10", register, two_b)
    _run(store, org_id, "2026-10")

    async def _boom(self, *args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("model call attempted on a pre-passed exception")

    monkeypatch.setattr(LLMRouter, "complete", _boom)

    from taxrecon.rules.diagnosis_prepass import prepass_for_exception

    with factory() as session:
        exception_id = _exception_id(factory, "MISSING")
        decision = prepass_for_exception(session, org_id, exception_id)
        assert decision.status == "diagnosed"


def test_exception_the_rules_cannot_prove_returns_needs_model(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    # One register line keyed INV-C, one rcm, one blocked description: the own
    # lines disagree, so the pre-pass must not guess.
    register = _register_csv(
        [
            ("INV-C", 100000, 18000, 118000, "Yes", ""),
            ("INV-C", 50000, 9000, 59000, "No", "motor vehicle - company SUV"),
        ]
    )
    _upload(store, org_id, "2026-10", register, _two_b_json(None))
    _run(store, org_id, "2026-10")

    from taxrecon.rules.diagnosis_prepass import prepass_for_exception

    with factory() as session:
        exception_id = _exception_id(factory, "C")
        decision = prepass_for_exception(session, org_id, exception_id)
        assert decision.status == "needs_model"
        assert decision.cause is None
        assert decision.confidence is None
        assert decision.reason == "conflicting_causes"
        assert len(decision.labelled_lines) == 2


def test_elimination_verdict_is_diagnosed_with_low_confidence(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    register = _register_csv([("INV-OTHER", 100000, 18000, 118000, "No", "")])
    two_b = _two_b_json([("INV-FILLED", 1180, 1000, 180)])
    _upload(store, org_id, "2026-10", register, two_b)
    _run(store, org_id, "2026-10")

    from taxrecon.rules.diagnosis_prepass import prepass_for_exception

    with factory() as session:
        exception_id = _exception_id(factory, "OTHER")
        decision = prepass_for_exception(session, org_id, exception_id)
        assert decision.status == "diagnosed"
        assert decision.cause == "insufficient_evidence"
        assert decision.confidence == 0.5
        assert decision.rule == "elimination"


def test_exception_not_found_raises(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.rules.diagnosis_prepass import PrepassError, prepass_for_exception

    _tmp_path, _url, factory = sqlite_db
    with factory() as session:
        with pytest.raises(PrepassError) as exc_info:
            prepass_for_exception(session, str(uuid.uuid4()), "does-not-exist")
        assert exc_info.value.code == "exception_not_found"


def test_no_snapshots_in_scope_returns_needs_model(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.rules.diagnosis_prepass import prepass_for_exception

    _tmp_path, _url, factory = sqlite_db
    with factory() as session:
        org_id = str(uuid.uuid4())
        session.add(Org(id=org_id, name="Org", slug=str(uuid.uuid4()), kind="customer"))
        session.commit()  # flush the org first: no ORM relationship orders the inserts
        exception_id = str(uuid.uuid4())
        session.add(
            ExceptionRow(
                id=exception_id,
                org_id=org_id,
                supplier_gstin=VALID,
                invoice_key="INVC",
                side="register",
                amount_paise=118000,
                first_seen_period="2026-05",
                last_seen_period="2026-05",
                status="open",
                diagnosis_status="not_requested",
            )
        )
        session.commit()
        decision = prepass_for_exception(session, org_id, exception_id)
        assert decision.status == "needs_model"
        assert decision.reason == "no_snapshots"
