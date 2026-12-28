"""Demo fixture guards: synthetic GSTINs are valid and counts are reproducible."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from taxrecon.demo.service import (
    demo_gstr2b_bytes,
    demo_manifest,
    demo_register_bytes,
    run_demo,
)
from taxrecon.engine.gstin import is_valid

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "src" / "taxrecon" / "demo" / "fixtures"


def test_every_demo_gstin_is_valid_and_supplier_names_are_invented() -> None:
    rows = list(csv.DictReader(io.StringIO(demo_register_bytes().decode("utf-8"))))
    assert len(rows) == 15
    gstins = {row["GSTIN"] for row in rows}
    assert len(gstins) >= 8
    assert all(is_valid(g) for g in gstins)

    doc = json.loads(demo_gstr2b_bytes())
    docdata = doc["data"]["docdata"]
    b2b_gstins = {block["ctin"] for block in docdata["b2b"]}
    cdnr_gstins = {block["ctin"] for block in docdata["cdnr"]}
    assert all(is_valid(g) for g in b2b_gstins | cdnr_gstins)
    assert b2b_gstins <= gstins
    assert cdnr_gstins <= gstins

    names = {row["Supplier Name"] for row in rows}
    assert all("synthetic" not in name.lower() for name in names)
    assert "Sharma Textiles & Trading" in demo_manifest()["org_name"]


def test_demo_run_is_reproducible_and_matches_manifest() -> None:
    manifest = demo_manifest()
    first = run_demo()
    second = run_demo()
    assert first["summary"] == second["summary"]
    expected = manifest["expected"]
    assert first["summary"]["rows"] == expected["rows"]
    assert first["summary"]["bucket_counts"] == expected["bucket_counts"]
    assert first["summary"]["tier_counts"] == expected["tier_counts"]
    assert first["summary"]["exception_count"] == expected["exception_count"]
    assert first["summary"]["eligible_taxable_paise"] == expected["eligible_taxable_paise"]
    assert first["demo_meta"] == {"name": manifest["org_name"], "synthetic": True}
    # Every row carries evidence from at least one side.
    assert all(row["register"] or row["gstr2b"] for row in first["rows"])
    # Only one pair is linked through the same-PAN hint.
    flagged = [row for row in first["rows"] if "same_pan_other_side" in row["flags"]]
    assert len(flagged) == expected["same_pan_rows"]


def test_fixture_files_exist_under_package() -> None:
    for name in ("register.csv", "gstr2b.json", "manifest.json"):
        path = FIXTURES / name
        assert path.is_file()
        assert path.stat().st_size > 0
