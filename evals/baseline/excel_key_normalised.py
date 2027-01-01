"""Key-normalised exact-match baseline (plan 05 P0-07, the comparison baseline).

The naive approach a spreadsheet-driven reconciliation would use: strip the
invoice number to an alnum key, match lines on (GSTIN, key, total within
Rs 1), first-come 1:1 assignment in file order. No document-type checks, no
invoice-key variants, no fuzzy matching, no tax-head analysis, no margin or
ambiguity handling. The point of the comparison is what Excel cannot do:

- variant tolerance (T1): "2026/INV-11" vs "INV-11/2026" has different keys
- fuzzy near-misses (T2)
- withholding the wrong pair (doc-type separation, ambiguity margins)

Run:  python -m evals.baseline.excel_key_normalised [--gold PATH]
Writes evals/reports/baseline-comparison.json (committed).

Runs on the gold-v2 train split (146 cases), the same scope the engine
gate uses; the frozen holdout is never touched. gold-v1 remains available
via --gold for historical reference.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE))

from taxrecon.engine import matching  # noqa: E402
from taxrecon.engine.normalise import InvoiceLine, build_line  # noqa: E402

EVALS_DIR = Path(__file__).resolve().parent.parent
GOLD = EVALS_DIR / "gold_set" / "gold-v2.jsonl"
REPORT = EVALS_DIR / "reports" / "baseline-comparison.json"

AMOUNT_TOLERANCE_PAISE = 100


def load_gold(path: Path) -> list[dict]:
    cases = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    return [
        c for c in cases if c.get("split", "train") == "train" and c.get("kind", "match") == "match"
    ]


def build_lines(rows: list[dict], side: str) -> list[InvoiceLine]:
    return [
        build_line(
            side=side,
            line_id=row["line_id"],
            gstin=row["gstin"],
            invoice_no=row["invoice_no"],
            invoice_date=row["invoice_date"],
            taxable_paise=row["taxable_paise"],
            total_paise=row["total_paise"],
            igst_paise=row.get("igst_paise", 0),
            cgst_paise=row.get("cgst_paise", 0),
            sgst_paise=row.get("sgst_paise", 0),
            cess_paise=row.get("cess_paise", 0),
            doc_type=row.get("doc_type", "invoice"),
            is_rcm=bool(row.get("is_rcm", False)),
            amendment_of=row.get("amendment_of"),
        )
        for row in rows
    ]


def baseline_pairs(register: list[InvoiceLine], gstr2b: list[InvoiceLine]) -> list[tuple[str, str]]:
    """Match on (GSTIN, normalised invoice key, total ± Re 1); input order wins."""
    pairs: list[tuple[str, str]] = []
    used: set[str] = set()
    for a in register:
        for b in gstr2b:
            if b.line_id in used:
                continue
            if (
                a.gstin.upper() == b.gstin.upper()
                and a.invoice_key == b.invoice_key
                and a.invoice_key != ""
                and abs(a.total_paise - b.total_paise) <= AMOUNT_TOLERANCE_PAISE
            ):
                pairs.append((a.line_id, b.line_id))
                used.add(b.line_id)
                break
    return pairs


def score(
    pairs: list[tuple[str, str]],
    expected: dict[str, str],
    reg_ids: set[str],
) -> dict[str, int | float]:
    expected_items = {(r, b) for r, b in expected.items()}
    matched = sum(1 for pair in pairs if pair in expected_items)
    wrong = len(pairs) - matched
    precision = matched / (matched + wrong) if (matched + wrong) else 1.0
    recall = matched / len(expected) if expected else 1.0
    return {
        "matched": matched,
        "wrong_pair": wrong,
        "pairs": len(pairs),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "false_match": wrong,
        "expected_pairs": len(expected),
    }


def run(gold_path: Path) -> dict:
    cases = load_gold(gold_path)
    expected_pairs = sum(len(case["expected_pairs"]) for case in cases)
    baseline_matched = baseline_wrong = baseline_pairs_total = 0
    engine_matched = engine_wrong = 0
    per_case: list[dict] = []

    for case in cases:
        reg = build_lines(case["register"], "register")
        two = build_lines(case["gstr2b"], "gstr2b")
        expected = {p["register"]: p["gstr2b"] for p in case["expected_pairs"]}
        reg_ids = {line.line_id for line in reg}
        expected_items = {(r, b) for r, b in expected.items()}

        baseline = baseline_pairs(reg, two)
        b_matched = sum(1 for pair in baseline if pair in expected_items)
        baseline_matched += b_matched
        baseline_wrong += len(baseline) - b_matched
        baseline_pairs_total += len(baseline)

        result = matching.match(reg, two)
        for reg_id, out in result.outcomes.items():
            if (
                reg_id in reg_ids
                and out.bucket in {"matched", "matched_with_diff"}
                and (reg_id, out.counterpart_line_id) not in expected_items
            ):
                engine_wrong += 1
        e_matched = sum(
            1
            for reg_id, want in expected.items()
            if (out := result.outcomes.get(reg_id)) is not None
            and out.bucket in {"matched", "matched_with_diff"}
            and out.counterpart_line_id == want
        )
        engine_matched += e_matched
        per_case.append(
            {
                "case": case.get("name", ""),
                "baseline_pairs": [list(pair) for pair in baseline],
                "expected_pairs": len(expected),
                "baseline_matched": b_matched,
                "engine_matched": e_matched,
            }
        )

    baseline_precision = (
        baseline_matched / (baseline_matched + baseline_wrong)
        if (baseline_matched + baseline_wrong)
        else 1.0
    )
    engine_precision = (
        engine_matched / (engine_matched + engine_wrong) if (engine_matched + engine_wrong) else 1.0
    )
    report = {
        "gold": gold_path.name,
        "cases": len(cases),
        "baseline": {
            "matched": baseline_matched,
            "pairs": baseline_pairs_total,
            "wrong_pair": baseline_wrong,
            "precision": round(baseline_precision, 4),
            "recall": round(baseline_matched / expected_pairs, 4) if expected_pairs else 1.0,
            "false_match": baseline_wrong,
            "expected_pairs": expected_pairs,
        },
        "engine": {
            "matched": engine_matched,
            "wrong_pair": engine_wrong,
            "precision": round(engine_precision, 4),
            "recall": round(engine_matched / expected_pairs, 4) if expected_pairs else 1.0,
            "false_match": engine_wrong,
            "expected_pairs": expected_pairs,
        },
        "per_case": per_case,
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gold", type=Path, default=GOLD)
    args = parser.parse_args()
    report = run(args.gold)
    print(f"Baseline vs engine on {report['gold']} ({report['cases']} cases):\n")
    print(json.dumps({k: v for k, v in report.items() if k != "per_case"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
