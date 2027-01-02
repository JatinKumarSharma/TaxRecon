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

_SPEC_V2 = importlib.util.spec_from_file_location(
    "validate_gold", ROOT / "evals" / "validate_gold.py"
)
_MODULE_V2 = importlib.util.module_from_spec(_SPEC_V2)  # type: ignore[arg-type]
assert _SPEC_V2 is not None and _SPEC_V2.loader is not None
_SPEC_V2.loader.exec_module(_MODULE_V2)
validate_v2 = _MODULE_V2.validate

GOLD_V1 = ROOT / "evals" / "gold_set" / "gold-v1.jsonl"
GOLD_V2 = ROOT / "evals" / "gold_set" / "gold-v2.jsonl"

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


VALID_CASE_V2 = {
    "name": "validator_sample_ok_v2",
    "kind": "match",
    "split": "train",
    "slices": ["exact"],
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
    "expected_pairs": [{"register": "r1", "gstr2b": "b1", "tier": "auto", "diagnosis": "none"}],
}


def test_committed_gold_v2_validates() -> None:
    ok, errors = validate_v2(GOLD_V2)
    assert ok, errors


def test_v2_validator_accepts_valid_sample(tmp_path: Path) -> None:
    gold = _write_jsonl(tmp_path / "gold.jsonl", [VALID_CASE_V2])
    ok, errors = validate_v2(gold)
    assert ok
    assert errors == []


def test_v2_validator_rejects_bad_schema_line(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["register"][0]["gstin"] = "not-a-gstin"  # fails the GSTIN pattern
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("gstin" in error for error in errors)


def test_v2_validator_rejects_unknown_pair_reference(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["expected_pairs"] = [
        {"register": "r1", "gstr2b": "b-does-not-exist", "tier": "auto", "diagnosis": "none"}
    ]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("references unknown line ids" in error for error in errors)


def test_v2_validator_rejects_pair_missing_tier_and_diagnosis(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["expected_pairs"] = [{"register": "r1", "gstr2b": "b1"}]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, _ = validate_v2(gold)
    assert not ok


def test_v2_validator_accepts_as_of_date_and_item_description(tmp_path: Path) -> None:
    case = json.loads(json.dumps(VALID_CASE_V2))
    case["kind"] = "diagnosis"
    case["expected_pairs"] = []
    case["as_of_date"] = "2026-06-30"
    case["register"][0]["item_description"] = "works contract - immovable property renovation"
    case["labels"] = [{"line": "r1", "cause": "sec_17_5_blocked"}]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [case])
    ok, errors = validate_v2(gold)
    assert ok
    assert errors == []


def test_v2_validator_rejects_bad_as_of_date(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["kind"] = "diagnosis"
    bad["expected_pairs"] = []
    bad["as_of_date"] = "30-06-2026"
    bad["labels"] = [{"line": "r1", "cause": "sec_16_4_expired"}]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, _ = validate_v2(gold)
    assert not ok


def test_v2_validator_rejects_unknown_cause(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["kind"] = "diagnosis"
    bad["expected_pairs"] = []
    bad["labels"] = [{"line": "r1", "cause": "bogus_cause"}]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, _ = validate_v2(gold)
    assert not ok


def test_committed_gold_v2_has_expected_diagnosis_cases() -> None:
    cases = [
        json.loads(line)
        for line in GOLD_V2.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    diag = [c for c in cases if c.get("kind") == "diagnosis"]
    train = [c for c in diag if c["split"] == "train"]
    holdout = [c for c in diag if c["split"] == "holdout"]
    assert len(train) == 80
    train_counts: dict[str, int] = {}
    for c in train:
        cause = c["slices"][1]
        train_counts[cause] = train_counts.get(cause, 0) + 1
        assert c["labels"]
        assert all(label["cause"] == cause for label in c["labels"][:1])
        assert c["expected_pairs"] == []
    assert train_counts["insufficient_evidence"] == 10
    assert len(train_counts) == 11
    train_seven = all(
        count == 7 for cause, count in train_counts.items() if cause != "insufficient_evidence"
    )
    assert train_seven
    # the frozen diagnosis holdout (P4-03): new cases, never carved from train
    assert len(holdout) == 22
    holdout_counts: dict[str, int] = {}
    for c in holdout:
        holdout_counts[c["slices"][1]] = holdout_counts.get(c["slices"][1], 0) + 1
        assert c["expected_pairs"] == []
        assert c["name"].startswith("diag_holdout_")
    assert holdout_counts["insufficient_evidence"] == 2
    assert len(holdout_counts) == 11
    assert all(count == 2 for cause, count in holdout_counts.items())


def test_v2_validator_rejects_unknown_label_line(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["kind"] = "diagnosis"
    bad["expected_pairs"] = []
    bad["labels"] = [{"line": "b-does-not-exist", "cause": "rcm"}]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("references unknown line id" in error for error in errors)


def test_v2_validator_match_case_must_not_carry_labels(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["labels"] = [{"line": "r1", "cause": "rcm"}]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("must not carry labels" in error for error in errors)


def test_v2_validator_diagnosis_case_requires_labels(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["kind"] = "diagnosis"
    bad["expected_pairs"] = []
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("must carry labels" in error for error in errors)


def test_v2_validator_diagnosis_case_must_not_carry_pairs(tmp_path: Path) -> None:
    bad = json.loads(json.dumps(VALID_CASE_V2))
    bad["kind"] = "diagnosis"
    bad["labels"] = [{"line": "r1", "cause": "timing_not_filed"}]
    gold = _write_jsonl(tmp_path / "gold.jsonl", [bad])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("must not carry expected_pairs" in error for error in errors)


def test_v2_validator_rejects_duplicate_case_name(tmp_path: Path) -> None:
    first = dict(VALID_CASE_V2)
    second = dict(VALID_CASE_V2)
    second["name"] = first["name"] = "validator_duplicate_name"
    gold = _write_jsonl(tmp_path / "gold.jsonl", [first, second])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("duplicate name validator_duplicate_name" in error for error in errors)


def test_v2_validator_rejects_malformed_json(tmp_path: Path) -> None:
    gold = _write_jsonl(tmp_path / "gold.jsonl", ['{"name": "broken"'])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("not valid JSON" in error for error in errors)


def test_v2_validator_rejects_non_object_line(tmp_path: Path) -> None:
    gold = _write_jsonl(tmp_path / "gold.jsonl", [json.dumps([1, 2, 3])])
    ok, errors = validate_v2(gold)
    assert not ok
    assert any("must be a JSON object" in error for error in errors)
