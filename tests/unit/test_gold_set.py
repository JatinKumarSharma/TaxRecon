"""P0-05 negative-case tests for the gold-set validator (schema + fixtures)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_SPEC = importlib.util.spec_from_file_location(
    "validate_gold_set", ROOT / "evals" / "validate_gold_set.py"
)
_MODULE = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
assert _SPEC is not None and _SPEC.loader is not None
_SPEC.loader.exec_module(_MODULE)
validate = _MODULE.validate

GOLD_V1 = ROOT / "evals" / "gold_set" / "gold-v1.jsonl"

VALID_CASE = {
    "name": "validator_sample_ok",
    "register": [
        {
            "line_id": "r1",
            "gstin": "27AAAPZ1234C1Z2",
            "invoice_no": "INV-1",
            "invoice_date": "2026-10-05",
            "taxable_paise": 100000,
            "total_paise": 118000,
            "doc_type": "invoice",
            "igst_paise": 18000,
        }
    ],
    "gstr2b": [
        {
            "line_id": "b1",
            "gstin": "27AAAPZ1234C1Z2",
            "invoice_no": "INV-1",
            "invoice_date": "2026-10-05",
            "taxable_paise": 100000,
            "total_paise": 118000,
            "doc_type": "invoice",
            "igst_paise": 18000,
        }
    ],
    "expected_pairs": [{"register": "r1", "gstr2b": "b1"}],
}


def _write_jsonl(path: Path, lines: list[object]) -> Path:
    path.write_text(
        "\n".join(line if isinstance(line, str) else json.dumps(line) for line in lines) + "\n",
        encoding="utf-8",
    )
    return path


def test_committed_gold_v1_validates() -> None:
    ok, errors = validate(GOLD_V1)
    assert ok, errors


def test_validator_accepts_valid_sample(tmp_path: Path) -> None:
    gold = _write_jsonl(tmp_path / "gold.jsonl", [VALID_CASE])
    ok, errors = validate(gold)
    assert ok
    assert errors == []


def test_validator_rejects_bad_schema_line(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE))
    bad["register"][0]["gstin"] = "not-a-gstin"  # fails the GSTIN pattern
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, errors = validate(gold)
    assert not ok
    assert any("gstin" in error for error in errors)


def test_validator_rejects_unknown_pair_reference(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE))
    bad["expected_pairs"] = [{"register": "r1", "gstr2b": "b-does-not-exist"}]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, errors = validate(gold)
    assert not ok
    assert any("references unknown line ids" in error for error in errors)


def test_validator_rejects_duplicate_case_name(tmp_path: Path) -> None:
    first = dict(VALID_CASE)
    second = dict(VALID_CASE)
    second["name"] = first["name"] = "validator_duplicate_name"
    gold = _write_jsonl(tmp_path / "gold.jsonl", [first, second])
    ok, errors = validate(gold)
    assert not ok
    assert any("duplicate name validator_duplicate_name" in error for error in errors)


def test_validator_rejects_malformed_json(tmp_path: Path) -> None:
    gold = _write_jsonl(tmp_path / "gold.jsonl", ['{"name": "broken"'])
    ok, errors = validate(gold)
    assert not ok
    assert any("not valid JSON" in error for error in errors)


def test_validator_rejects_non_object_line(tmp_path: Path) -> None:
    gold = _write_jsonl(tmp_path / "gold.jsonl", [json.dumps([1, 2, 3])])
    ok, errors = validate(gold)
    assert not ok
    assert any("must be a JSON object" in error for error in errors)
