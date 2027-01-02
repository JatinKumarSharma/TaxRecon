"""P4-02 evidence pack: EV ids, rendering, budgets, trim order (plan 05; doc 02 §6.4).

Cross-month behaviour is the whole point of the store, so these tests drive
several monthly runs through the real pipeline (upload → run → worker) and
then read the exceptions and exception_events tables directly. The done-when
scenarios from the plan:

* the evidence ids are deterministic for the same rows (the pack renders
  byte-identically on a second call);
* the register row and this period's counterparts are kept first when the
  element or token budget is exhausted;
* the size estimate stays within the budget on a normal pack.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import ExceptionRow, InvoiceLine, Org, Snapshot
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
    db_path = tmp_path / "evidence.db"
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


def _register_csv(rows: list[tuple[str, int, int, int]]) -> bytes:
    """rows: (invoice_no, taxable, igst, total) — paise."""
    header = (
        "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,Doc Type,Is RCM\n"
    )
    lines = [header]
    for inv, taxable, igst, total in rows:
        lines.append(
            f"{VALID},{inv},2026-10-05,{taxable / 100:.2f},{igst / 100:.2f},"
            f"0.00,0.00,0.00,{total / 100:.2f},Invoice,No\n"
        )
    return "".join(lines).encode()


def _two_b_json(rows: list[tuple[str, int, int, int]]) -> bytes:
    """rows: (invoice_no, val, txval, iamt) — RUPEES."""
    blocks = []
    for inv, val, txval, iamt in rows:
        blocks.append(
            {
                "ctin": VALID,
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


REGISTER_V1 = _register_csv(
    [
        ("INV-1", 100000, 18000, 118000),
        ("INV-2", 200000, 36000, 236000),
        ("INV-3", 50000, 9000, 59000),
    ]
)
REGISTER_V1_MIN = _register_csv(
    [
        ("INV-1", 100000, 18000, 118000),
        ("INV-2", 200000, 36000, 236000),
    ]
)
TWO_B_CORE = _two_b_json(
    [
        ("INV-1", 1180, 1000, 180),
        ("INV-2", 2360, 2000, 360),
    ]
)
TWO_B_WITH_MISSING_9 = _two_b_json(
    [
        ("INV-1", 1180, 1000, 180),
        ("INV-2", 2360, 2000, 360),
        ("INV-9", 999, 899, 100),
    ]
)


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


def _exception_for(session: Session, side: str, key_fragment: str) -> ExceptionRow:
    row = session.scalar(
        select(ExceptionRow).where(
            ExceptionRow.side == side,
            ExceptionRow.invoice_key.contains(key_fragment),
        )
    )
    assert row is not None
    return row


def _exception_id(session_factory: sessionmaker[Session], side: str, key_fragment: str) -> str:
    with session_factory() as session:
        return _exception_for(session, side, key_fragment).id


# --- the pack itself ─────────────────────────────────────────────────────────


def test_register_side_exception_pack_marks_own_line_and_is_deterministic(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.agents.evidence import build_evidence_pack

    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_CORE)
    _run(store, org_id, "2026-10")

    exception_id = _exception_id(factory, "register", "3")
    with factory() as session:
        pack = build_evidence_pack(session, org_id, exception_id)
        repeated = build_evidence_pack(session, org_id, exception_id)

        assert pack.table == repeated.table
        assert pack.evidence_ids == repeated.evidence_ids
        assert pack.elements == len(pack.evidence_ids)
        assert len(pack.evidence_ids) == len(set(pack.evidence_ids))
        assert pack.token_estimate >= 1
        assert pack.as_of_date == date(2026, 10, 31)
        assert not pack.truncated

        lines = pack.table.splitlines()
        assert lines[0].endswith(" <- EXCEPTION")
        assert "[register]" in lines[0]
        assert lines[-1].endswith("as_of_date=2026-10-31")
        # own line + the two same-supplier 2B counterparts + the remaining
        # same-supplier context for the period + the as-of element
        assert pack.elements == 6
        assert pack.evidence_ids[0] in pack.table
        assert pack.evidence_ids[-1] in lines[-1]


def test_missing_side_exception_pack_marks_2b_line_and_lists_register_counterparts(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.agents.evidence import build_evidence_pack

    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1_MIN, TWO_B_WITH_MISSING_9)
    _run(store, org_id, "2026-10")

    exception_id = _exception_id(factory, "gstr2b", "9")
    with factory() as session:
        pack = build_evidence_pack(session, org_id, exception_id)
        lines = pack.table.splitlines()
        assert lines[0].endswith(" <- EXCEPTION")
        assert "[gstr2b]" in lines[0]
        counterparts = [line for line in lines[1:-1] if "[register]" in line]
        assert len(counterparts) == 2
        assert all("INV-" in line for line in counterparts)
        assert pack.elements == 6  # own + 2 register counterparts + 2B context + as_of


def test_prior_period_same_key_rows_are_included_as_context(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.agents.evidence import build_evidence_pack

    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    # Runs (not uploads) derive invoice_lines, so both months need a run for
    # the prior-period rows to exist.
    _upload(store, org_id, "2026-09", REGISTER_V1, TWO_B_CORE)
    _run(store, org_id, "2026-09")
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_CORE)
    _run(store, org_id, "2026-10")

    exception_id = _exception_id(factory, "register", "3")
    with factory() as session:
        pack = build_evidence_pack(session, org_id, exception_id)
        lines = pack.table.splitlines()
        # own + 2 counterparts + the 2026-09 same-key row + this period's
        # same-supplier context (2) + the as-of element
        assert pack.elements == 7
        assert lines[0].endswith(" <- EXCEPTION")
        assert lines[-1].endswith("as_of_date=2026-10-31")
        prior = [line for line in lines if "date=2026-10-05" in line]
        assert prior


def test_pack_element_budget_keeps_own_line_and_drops_context(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.agents.evidence import build_evidence_pack

    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_CORE)
    _run(store, org_id, "2026-10")

    with factory() as session:
        snapshot_id = session.scalar(
            select(Snapshot.id).where(
                Snapshot.org_id == org_id,
                Snapshot.kind == "gstr2b",
                Snapshot.period == "2026-10",
            )
        )
        assert snapshot_id is not None
        # 20 extra same-supplier counterparts (rank 1) in the same 2B snapshot.
        for index in range(20):
            session.add(
                InvoiceLine(
                    id=str(uuid.uuid4()),
                    org_id=org_id,
                    snapshot_id=snapshot_id,
                    side="gstr2b",
                    source_row_no=100 + index,
                    gstin=VALID,
                    invoice_no_raw=f"BULK-{index}",
                    invoice_date=date(2026, 10, 6),
                    doc_type="invoice",
                    gstin_valid=True,
                    invoice_key=f"BULK{index}",
                    taxable_paise=50000,
                    igst_paise=9000,
                    cgst_paise=0,
                    sgst_paise=0,
                    cess_paise=0,
                    total_paise=59000,
                )
            )
        session.commit()

    exception_id = _exception_id(factory, "register", "3")
    with factory() as session:
        pack = build_evidence_pack(session, org_id, exception_id, element_budget=4)
        lines = pack.table.splitlines()
        assert pack.elements == 4
        assert lines[0].endswith(" <- EXCEPTION")
        assert pack.truncated
        assert lines[-1].endswith("as_of_date=2026-10-31")
        # the two counterparts after the own line are 2B rows
        assert all("[gstr2b]" in line for line in lines[1:-1])


def test_pack_token_budget_drops_context_but_never_own_line(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.agents.evidence import build_evidence_pack, estimate_tokens

    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", REGISTER_V1, TWO_B_CORE)
    _run(store, org_id, "2026-10")

    exception_id = _exception_id(factory, "register", "3")
    with factory() as session:
        pack = build_evidence_pack(session, org_id, exception_id, token_budget=10)
        lines = pack.table.splitlines()
        assert lines[0].endswith(" <- EXCEPTION")
        assert pack.truncated
        assert estimate_tokens(pack.table) >= 1


def test_unknown_exception_raises_not_found(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.agents.evidence import EvidenceError, build_evidence_pack

    _tmp_path, _url, factory = sqlite_db
    with factory() as session:
        org_id = str(uuid.uuid4())
        session.add(Org(id=org_id, name="Org", slug=str(uuid.uuid4()), kind="customer"))
        session.commit()
        with pytest.raises(EvidenceError) as exc_info:
            build_evidence_pack(session, org_id, "does-not-exist")
        assert exc_info.value.code == "exception_not_found"


def test_pack_with_no_snapshots_in_scope_is_as_of_only(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    from taxrecon.agents.evidence import build_evidence_pack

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
                invoice_key="3",
                side="register",
                amount_paise=59000,
                first_seen_period="2026-05",
                last_seen_period="2026-05",
                status="open",
                diagnosis_status="not_requested",
            )
        )
        session.commit()
        pack = build_evidence_pack(session, org_id, exception_id)
        assert pack.elements == 1
        assert pack.table.endswith("as_of_date=2026-05-31")
        assert not pack.truncated
