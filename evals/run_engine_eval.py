"""Engine eval over the gold set (plan 05 §18.2, tasks P1-09/P2-06).

Usage:
    python -m evals.run_engine_eval            # report only
    python -m evals.run_engine_eval --gate     # exit 1 when gates fail
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from taxrecon.engine import matching
from taxrecon.engine.normalise import build_line

EVALS_DIR = Path(__file__).resolve().parent
GOLD = EVALS_DIR / "gold_set" / "gold-v2.jsonl"
REPORT = EVALS_DIR / "reports" / "latest.json"

SLICE_RECALL_FLOOR = 0.80

GATES = {
    "auto_false_match_max": 0,
    "assisted_precision_min": 0.995,
    "match_recall_min": 0.97,
}


def load_gold(path: Path) -> list[dict]:
    cases = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    return [
        c for c in cases if c.get("split", "train") == "train" and c.get("kind", "match") == "match"
    ]


def _line(side: str, row: dict):
    return build_line(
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


def run_eval(gold_path: Path) -> dict:
    cases = load_gold(gold_path)
    totals = {
        "matched": 0,
        "wrong_pair": 0,
        "auto_matched": 0,
        "auto_wrong": 0,
        "assisted_matched": 0,
        "assisted_wrong": 0,
        "expected_pairs": 0,
    }
    per_slice: dict[str, dict[str, int]] = {}

    for case in cases:
        reg = [_line("register", row) for row in case["register"]]
        two = [_line("gstr2b", row) for row in case["gstr2b"]]
        result = matching.match(reg, two)
        expected_pairs = {p["register"]: p for p in case["expected_pairs"]}
        reg_side = {row["line_id"] for row in case["register"]}
        totals["expected_pairs"] += len(expected_pairs)
        expected_items = {(p["register"], p["gstr2b"]) for p in case["expected_pairs"]}

        matched_pairs: list[dict] = []
        for line_id, out in result.outcomes.items():
            if (
                line_id in reg_side
                and out.counterpart_line_id is not None
                and out.bucket in {"matched", "matched_with_diff"}
            ):
                matched_pairs.append({"register": line_id, "gstr2b": out.counterpart_line_id})

        matched_here = sum(
            1 for m in matched_pairs if (m["register"], m["gstr2b"]) in expected_items
        )
        totals["matched"] += matched_here
        totals["wrong_pair"] += len(matched_pairs) - matched_here

        for pair in matched_pairs:
            outcome = result.outcomes.get(pair["register"])
            is_auto = outcome is not None and outcome.tier is not None and outcome.tier <= 1
            if (pair["register"], pair["gstr2b"]) in expected_items:
                if is_auto:
                    totals["auto_matched"] += 1
                else:
                    totals["assisted_matched"] += 1
            else:
                if is_auto:
                    totals["auto_wrong"] += 1
                else:
                    totals["assisted_wrong"] += 1

        for slice_name in case["slices"]:
            slot = per_slice.setdefault(slice_name, {"matched": 0, "expected": 0, "wrong": 0})
            slot["expected"] += len(expected_pairs)
            slot["matched"] += matched_here
            slot["wrong"] += len(matched_pairs) - matched_here

    assisted_total = totals["assisted_matched"] + totals["assisted_wrong"]
    assisted_precision = totals["assisted_matched"] / assisted_total if assisted_total else 1.0
    overall_recall = (
        totals["matched"] / totals["expected_pairs"] if totals["expected_pairs"] else 1.0
    )

    slice_reports = {}
    for name, slot in sorted(per_slice.items()):
        recall = slot["matched"] / slot["expected"] if slot["expected"] else 1.0
        slice_reports[name] = {
            "matched": slot["matched"],
            "expected": slot["expected"],
            "wrong": slot["wrong"],
            "recall": round(recall, 4),
        }

    auto_ok = totals["auto_wrong"] <= GATES["auto_false_match_max"]
    assisted_ok = assisted_precision >= GATES["assisted_precision_min"]
    recall_ok = overall_recall >= GATES["match_recall_min"]
    slice_ok = all(
        r["recall"] >= SLICE_RECALL_FLOOR for r in slice_reports.values() if r["expected"] >= 3
    )

    return {
        "gold": gold_path.name,
        "split": "train",
        "cases": len(cases),
        "totals": {
            "matched": totals["matched"],
            "wrong_pair": totals["wrong_pair"],
            "auto_matched": totals["auto_matched"],
            "auto_wrong": totals["auto_wrong"],
            "assisted_matched": totals["assisted_matched"],
            "assisted_wrong": totals["assisted_wrong"],
            "expected_pairs": totals["expected_pairs"],
        },
        "match_recall": round(overall_recall, 4),
        "auto_false_match": totals["auto_wrong"],
        "assisted_precision": round(assisted_precision, 4),
        "per_slice": slice_reports,
        "gates": {
            "auto_false_match_max": 0,
            "assisted_precision_min": 0.995,
            "match_recall_min": 0.97,
            "slice_recall_floor": SLICE_RECALL_FLOOR,
        },
        "pass": auto_ok and assisted_ok and recall_ok and slice_ok,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--gold", type=Path, default=GOLD)
    args = parser.parse_args()
    report = run_eval(args.gold)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    if args.gate and not report["pass"]:
        print("ENGINE EVAL GATE FAILED", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
