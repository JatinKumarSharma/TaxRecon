"""P0-07 baseline-comparison tests (key-normalised Excel vs the engine)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE_SCRIPT = ROOT / "evals" / "baseline" / "excel_key_normalised.py"
REPORT = ROOT / "evals" / "reports" / "baseline-comparison.json"
GOLD_V2 = ROOT / "evals" / "gold_set" / "gold-v2.jsonl"

_SPEC = importlib.util.spec_from_file_location("excel_key_normalised", BASELINE_SCRIPT)
_MODULE = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
assert _SPEC is not None and _SPEC.loader is not None
_SPEC.loader.exec_module(_MODULE)
baseline_pairs = _MODULE.baseline_pairs
build_lines = _MODULE.build_lines
run = _MODULE.run


def test_committed_report_is_current() -> None:
    committed = json.loads(REPORT.read_text(encoding="utf-8"))
    fresh = run(GOLD_V2)
    assert committed == fresh


def test_comparison_pins_current_engine_vs_baseline() -> None:
    # As of 2027-01-01 on the gold-v2 train split: the naive key-normalised
    # baseline matches only 88/115 expected pairs (recall 0.77) and makes 14
    # false matches; the engine matches all 115 with precision 1.0, recall
    # 1.0, 0 false matches.
    report = run(GOLD_V2)
    assert report["cases"] == 146
    baseline = report["baseline"]
    engine = report["engine"]
    assert engine["expected_pairs"] == 115
    assert baseline["recall"] < 0.9
    assert baseline["false_match"] > 0
    assert engine["recall"] == 1.0
    assert engine["precision"] == 1.0
    assert engine["false_match"] == 0


def test_baseline_pairs_match_on_key_and_amount_only() -> None:
    reg = build_lines(
        [
            {
                "line_id": "r1",
                "gstin": "27AAAPZ1234C1Z2",
                "invoice_no": "INV-1",
                "invoice_date": "2026-10-05",
                "taxable_paise": 100000,
                "total_paise": 118000,
            },
            {
                "line_id": "r2",
                "gstin": "27AAAPZ1234C1Z2",
                "invoice_no": "2026/INV-11",
                "invoice_date": "2026-10-05",
                "taxable_paise": 100000,
                "total_paise": 118000,
            },
            {
                "line_id": "r3",
                "gstin": "27AAAPZ1234C1Z2",
                "invoice_no": "INV-2",
                "invoice_date": "2026-10-05",
                "taxable_paise": 100000,
                "total_paise": 118000,
                "doc_type": "credit_note",
            },
        ],
        "register",
    )
    two = build_lines(
        [
            {
                "line_id": "b1",
                "gstin": "27AAAPZ1234C1Z2",
                "invoice_no": "INV-1",
                "invoice_date": "2026-10-05",
                "taxable_paise": 100000,
                "total_paise": 118000,
            },
            {
                "line_id": "b2",
                "gstin": "27AAAPZ1234C1Z2",
                "invoice_no": "INV-11/2026",
                "invoice_date": "2026-10-05",
                "taxable_paise": 100000,
                "total_paise": 118000,
            },
            {
                "line_id": "b3",
                "gstin": "27AAAPZ1234C1Z2",
                "invoice_no": "INV-2",
                "invoice_date": "2026-10-05",
                "taxable_paise": 100000,
                "total_paise": 118000,
                "doc_type": "invoice",
            },
        ],
        "gstr2b",
    )
    pairs = baseline_pairs(reg, two)
    # INV-1 matches on the key; the variant pair does not (different keys);
    # the same-number invoice vs credit note is mispaired anyway (doc-type blind).
    assert pairs == [("r1", "b1"), ("r3", "b3")]
