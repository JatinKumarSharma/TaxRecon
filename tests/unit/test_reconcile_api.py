"""API tests for reconciliation, demo run, sample files and showcase metrics."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from taxrecon.demo.service import (
    demo_gstr2b_bytes,
    demo_manifest,
    demo_register_bytes,
)
from taxrecon.main import app

client = TestClient(app)
ROOT = Path(__file__).resolve().parents[2]


def _upload(period: str = "2026-10", register: bytes | None = None, gstr2b: bytes | None = None):
    files = {
        "register_file": (
            "register.csv",
            register if register is not None else demo_register_bytes(),
            "text/csv",
        ),
        "gstr2b": (
            "gstr2b.json",
            gstr2b if gstr2b is not None else demo_gstr2b_bytes(),
            "application/json",
        ),
    }
    return client.post("/api/v1/reconcile", files=files, data={"period": period})


def test_demo_run_shape_and_manifest() -> None:
    res = client.get("/api/v1/demo/run")
    assert res.status_code == 200
    body = res.json()
    assert body["demo"] is True
    assert body["demo_meta"]["synthetic"] is True
    assert body["period"] == "2026-10"
    assert body["engine"] == {
        "version": "0.2.0",
        "tiers": "T0-T2",
        "ai_used": False,
        "files_stored": False,
    }
    assert body["thresholds"]["t2_min_score"] == 0.8
    assert "not tax advice" in body["disclaimer"].lower()

    expected = demo_manifest()["expected"]
    summary = body["summary"]
    assert summary["rows"] == expected["rows"]
    assert summary["bucket_counts"] == expected["bucket_counts"]
    assert summary["tier_counts"] == expected["tier_counts"]
    assert summary["exception_count"] == expected["exception_count"]
    assert summary["eligible_taxable_paise"] == expected["eligible_taxable_paise"]
    rows = body["rows"]
    same_pan = [row for row in rows if "same_pan_other_side" in row["flags"]]
    assert len(same_pan) == expected["same_pan_rows"]
    ambiguous = [row for row in rows if row["bucket"] == "ambiguous"]
    assert len(ambiguous) == 3
    assert all(row["related_line_ids"] for row in ambiguous)

    assert len(rows) == summary["rows"]
    buckets = {row["bucket"] for row in rows}
    assert buckets == {"matched", "matched_with_diff", "open", "missing", "ambiguous", "rcm"}
    tiers = {row["tier"] for row in rows if row["tier"] is not None}
    assert tiers == {0, 1, 2}
    for row in rows:
        assert set(row["label"]) == {"code", "title", "explanation", "action"}
        assert row["label"]["explanation"]
        assert row["label"]["action"]
        if row["bucket"] == "matched":
            assert row["register"] and row["gstr2b"]
            assert row["eligible_paise"] is not None
        if row["bucket"] == "matched_with_diff":
            assert row["tax_diff"] is not None
            assert any(abs(v) > 100 for v in row["tax_diff"].values())
    assert body["inputs"]["register"]["rows_accepted"] == 15
    assert body["inputs"]["gstr2b"]["rows_accepted"] == 13


def test_upload_reconcile_matches_demo_on_sample_files() -> None:
    res = _upload()
    assert res.status_code == 200
    body = res.json()
    assert body["demo"] is False
    assert "demo_meta" not in body
    assert body["inputs"]["register"]["filename"] == "register.csv"
    assert body["inputs"]["gstr2b"]["filename"] == "gstr2b.json"
    demo = client.get("/api/v1/demo/run").json()
    assert body["summary"] == demo["summary"]
    assert [r["bucket"] for r in body["rows"]] == [r["bucket"] for r in demo["rows"]]


def test_upload_invalid_period_rejected() -> None:
    res = _upload(period="2026-13")
    assert res.status_code == 422
    error = res.json()["error"]
    assert error["code"] == "ingest_rejected"
    assert "YYYY-MM" in error["message"]
    assert error["request_id"]


def test_upload_missing_file_returns_validation_envelope() -> None:
    res = client.post(
        "/api/v1/reconcile",
        files={"register_file": ("register.csv", demo_register_bytes(), "text/csv")},
        data={"period": "2026-10"},
    )
    assert res.status_code == 422
    error = res.json()["error"]
    assert error["code"] == "validation_error"


def test_upload_bad_gstr2b_returns_report_details() -> None:
    res = _upload(gstr2b=b"{not json")
    assert res.status_code == 422
    error = res.json()["error"]
    assert error["code"] == "ingest_rejected"
    assert "not valid JSON" in error["message"]
    details = error["details"]
    assert details["report"]["kind"] == "gstr2b"
    assert details["report"]["filename"] == "gstr2b.json"


def test_upload_bad_register_returns_row_errors() -> None:
    bad = (
        b"GSTIN,Invoice No,Invoice Date,Taxable Value,Total\n"
        b"27AAAPZ1234C1ZV,INV-1,not-a-date,1000,1000\n"
        b"27AAAPZ1234C1ZV,INV-2,2026-10-06,1000,1000\n"
        b"27AAAPZ1234C1ZV,INV-3,2026-10-07,1000,1000\n"
        b"27AAAPZ1234C1ZV,INV-4,2026-10-08,1000,1000\n"
    )
    res = _upload(register=bad)
    assert res.status_code == 422
    error = res.json()["error"]
    assert "failed validation" in error["message"]
    assert error["details"]["report"]["rows_rejected"] == 1
    assert error["details"]["rejected_rows"][0]["row"] == 2


def test_upload_rejects_oversized_file() -> None:
    big = b"x" * (5 * 1024 * 1024 + 1)
    res = _upload(register=big)
    assert res.status_code == 422
    error = res.json()["error"]
    assert "5 MB" in error["message"]
    assert error["details"]["limit_bytes"] == 5 * 1024 * 1024


def test_sample_files_endpoints() -> None:
    reg = client.get("/api/v1/demo/files/register.csv")
    assert reg.status_code == 200
    assert reg.headers["content-type"].startswith("text/csv")
    assert "attachment" in reg.headers["content-disposition"]
    assert reg.content == demo_register_bytes()

    two = client.get("/api/v1/demo/files/gstr2b.json")
    assert two.status_code == 200
    assert two.headers["content-type"].startswith("application/json")
    assert two.content == demo_gstr2b_bytes()

    missing = client.get("/api/v1/demo/files/nope.csv")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"


def test_showcase_metrics_match_committed_eval_report() -> None:
    res = client.get("/api/v1/showcase/metrics")
    assert res.status_code == 200
    metrics = res.json()
    report = json.loads((ROOT / "evals/reports/engine-spike.json").read_text(encoding="utf-8"))
    assert metrics["matching"]["matched_pairs"] == report["totals"]["matched"]
    assert metrics["matching"]["expected_pairs"] == report["totals"]["expected_pairs"]
    assert metrics["matching"]["wrong_pairs"] == report["totals"]["wrong_pair"]
    assert metrics["matching"]["precision"] == report["match_precision"]
    assert metrics["matching"]["recall"] == report["match_recall"]
    assert metrics["matching"]["false_matches"] == report["false_match"]
    assert metrics["matching"]["gate_pass"] == report["pass"]
    gold_lines = (ROOT / "evals/gold_set/gold-v0.jsonl").read_text(encoding="utf-8")
    assert metrics["gold_set"]["cases"] == len([ln for ln in gold_lines.splitlines() if ln])
    assert "not_shipped" in metrics["scope"]
