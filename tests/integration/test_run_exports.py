"""P1-08 run exports: bucket XLSX/CSV and exceptions CSV (plan 05 §7.6).

Drives the whole path: upload -> run -> GET /runs/{id}/export, with a
matched/matched_with_diff/open/missing/RCM mix for coverage.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.main import create_app
from taxrecon.services.runs import RunService
from taxrecon.services.snapshots import SnapshotStore

ROOT = Path(__file__).resolve().parents[2]
VALID = "27AAAPZ1234C1Z2"

REGISTER_CSV = (
    "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,Doc Type,Is RCM\n"
    f"{VALID},INV-1,2026-10-05,1000.00,180.00,0.00,0.00,0.00,1180.00,Invoice,No\n"
    f"{VALID},INV-2,2026-10-06,2000.00,0.00,180.00,180.00,0.00,2360.00,Invoice,No\n"
    f"{VALID},INV-3,2026-10-07,500.00,90.00,0.00,0.00,0.00,590.00,Invoice,No\n"
    f"{VALID},INV-4,2026-10-08,1500.00,270.00,0.00,0.00,0.00,1770.00,Invoice,Yes\n"
).encode()


def _gstr2b_json() -> bytes:
    blocks = []
    for invoice_no, total, taxable, igst in [
        ("INV-1", 1180, 1000, 180),
        ("INV-2", 2360, 2000, 360),
        ("INV-9", 999, 899, 100),
    ]:
        blocks.append(
            {
                "ctin": VALID,
                "inv": [
                    {
                        "inum": invoice_no,
                        "idt": "2026-10-05",
                        "val": total,
                        "inv_typ": "B2B",
                        "itm_det": [{"txval": taxable, "iamt": igst}],
                    }
                ],
            }
        )
    return json.dumps({"data": {"docdata": {"b2b": blocks}}}).encode()


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture
def completed_run(tmp_path: Path) -> Iterator[tuple[str, TestClient, SnapshotStore]]:
    db_path = tmp_path / "exports.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    command.upgrade(_alembic_config(url), "head")
    engine = make_engine(url)
    factory = create_session_factory(engine)
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", database_url=url)
    store = SnapshotStore(factory, settings)
    org_id = store.ensure_default_org()
    store.upload(
        org_id=org_id,
        kind="register",
        period="2026-10",
        filename="register.csv",
        content=REGISTER_CSV,
    )
    store.upload(
        org_id=org_id,
        kind="gstr2b",
        period="2026-10",
        filename="gstr2b.json",
        content=_gstr2b_json(),
    )
    service = RunService(store)
    created = service.create_run(org_id, "2026-10")
    service.run_pending_jobs("worker-1")

    app = create_app()
    app.state.snapshot_store = store
    with TestClient(app) as client:
        yield created["run_id"], client, store
    engine.dispose()


def test_export_buckets_xlsx_structure_and_headers(
    completed_run: tuple[str, TestClient, SnapshotStore],
) -> None:
    run_id, client, _store = completed_run
    response = client.get(
        f"/api/v1/runs/{run_id}/export", params={"kind": "buckets", "format": "xlsx"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert (
        'attachment; filename="taxrecon-2026-10-buckets.xlsx"'
        in (response.headers["content-disposition"])
    )

    wb = load_workbook(io.BytesIO(response.content))
    assert wb.sheetnames == [
        "Summary",
        "Matched",
        "Matched with diff",
        "Open",
        "Missing",
        "Ambiguous",
        "RCM",
        "Duplicates",
    ]
    matched = wb["Matched"]
    header = [cell.value for cell in matched[1]]
    assert header == [
        "Side",
        "GSTIN",
        "Supplier Name",
        "Invoice No",
        "Invoice Date",
        "Taxable Value (₹)",
        "IGST (₹)",
        "CGST (₹)",
        "SGST (₹)",
        "Cess (₹)",
        "Total (₹)",
        "Doc Type",
        "RCM",
        "Duplicate",
        "Bucket",
        "Tier",
        "Score",
        "Counterpart Line Id",
        "Method",
        "Notes",
        "Tax Diff (₹)",
        "Line Id",
    ]
    matched_rows = list(matched.iter_rows(min_row=2, values_only=True))
    assert len(matched_rows) == 2
    assert matched_rows[0][5] == "₹1,000.00"
    assert all(row[14] == "matched" for row in matched_rows)

    diff = wb["Matched with diff"]
    diff_rows = list(diff.iter_rows(min_row=2, values_only=True))
    assert len(diff_rows) == 2
    assert all(row[14] == "matched_with_diff" for row in diff_rows)
    tax_diffs = [row[20] for row in diff_rows]
    assert any("igst" in str(cell) and "+" in str(cell) for cell in tax_diffs)
    assert any("igst" in str(cell) and "-" in str(cell) for cell in tax_diffs)

    rcm = wb["RCM"]
    rcm_rows = list(rcm.iter_rows(min_row=2, values_only=True))
    assert len(rcm_rows) == 1
    assert rcm_rows[0][14] == "rcm"
    assert rcm_rows[0][3] == "INV-4"

    summary = wb["Summary"]
    fields = [row[0] for row in summary.iter_rows(values_only=True)]
    assert "Period" in fields
    assert "Register lines" in fields


def test_export_buckets_csv(completed_run: tuple[str, TestClient, SnapshotStore]) -> None:
    run_id, client, _store = completed_run
    response = client.get(
        f"/api/v1/runs/{run_id}/export", params={"kind": "buckets", "format": "csv"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert 'filename="taxrecon-2026-10-buckets.csv"' in (response.headers["content-disposition"])
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 7  # 4 register + 3 gstr2b lines
    assert {row["Bucket"] for row in rows} == {
        "matched",
        "matched_with_diff",
        "open",
        "missing",
        "rcm",
    }
    inv1 = next(row for row in rows if row["Invoice No"] == "INV-1")
    assert inv1["Total (₹)"] == "₹1,180.00"
    rcm_row = next(row for row in rows if row["Invoice No"] == "INV-4")
    assert rcm_row["RCM"] == "Yes"
    assert rcm_row["Bucket"] == "rcm"


def test_export_exceptions_csv(completed_run: tuple[str, TestClient, SnapshotStore]) -> None:
    run_id, client, _store = completed_run
    response = client.get(
        f"/api/v1/runs/{run_id}/export", params={"kind": "exceptions", "format": "csv"}
    )
    assert response.status_code == 200
    assert 'filename="taxrecon-2026-10-exceptions.csv"' in (response.headers["content-disposition"])
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 3  # open + missing + matched_with_diff (register side)
    buckets = {row["Bucket"] for row in rows}
    assert buckets == {"open", "missing", "matched_with_diff"}
    open_row = next(row for row in rows if row["Bucket"] == "open")
    assert "hold the ITC claim" in open_row["Recommended Action"]
    missing_row = next(row for row in rows if row["Bucket"] == "missing")
    assert "book the purchase" in missing_row["Recommended Action"]
    diff_row = next(row for row in rows if row["Bucket"] == "matched_with_diff")
    assert "tax-head split" in diff_row["Recommended Action"]
    assert diff_row["Side"] == "register"  # one row per exception unit


def test_export_exceptions_xlsx(completed_run: tuple[str, TestClient, SnapshotStore]) -> None:
    run_id, client, _store = completed_run
    response = client.get(
        f"/api/v1/runs/{run_id}/export", params={"kind": "exceptions", "format": "xlsx"}
    )
    assert response.status_code == 200
    wb = load_workbook(io.BytesIO(response.content))
    assert wb.sheetnames == ["Exceptions"]
    rows = list(wb["Exceptions"].iter_rows(min_row=2, values_only=True))
    assert len(rows) == 3


def test_export_validation_and_missing_run(
    completed_run: tuple[str, TestClient, SnapshotStore],
) -> None:
    run_id, client, _store = completed_run
    bad_kind = client.get(f"/api/v1/runs/{run_id}/export", params={"kind": "foo"})
    assert bad_kind.status_code == 400
    assert bad_kind.json()["error"]["code"] == "bad_request"
    bad_format = client.get(
        f"/api/v1/runs/{run_id}/export", params={"kind": "buckets", "format": "pdf"}
    )
    assert bad_format.status_code == 400
    missing = client.get("/api/v1/runs/unknown-run/export")
    assert missing.status_code == 404


def test_export_incomplete_run_is_409(completed_run: tuple[str, TestClient, SnapshotStore]) -> None:
    _run_id, client, store = completed_run
    # Snapshots for the next period exist but no run has executed yet.
    store.upload(
        org_id=store.ensure_default_org(),
        kind="register",
        period="2026-11",
        filename="register-11.csv",
        content=REGISTER_CSV,
    )
    store.upload(
        org_id=store.ensure_default_org(),
        kind="gstr2b",
        period="2026-11",
        filename="gstr2b-11.json",
        content=_gstr2b_json(),
    )
    created = client.post("/api/v1/runs", json={"period": "2026-11"})
    assert created.status_code == 202
    run_id = created.json()["run_id"]

    blocked = client.get(f"/api/v1/runs/{run_id}/export")
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "run_in_progress"
