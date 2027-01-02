"""Deterministic diagnosis pre-pass eval over gold-v2 diagnosis cases (P4-03).

Usage (from a repository checkout):

    python -m evals.run_diagnosis_prepass            # report + write latest file
    python -m evals.run_diagnosis_prepass --gate     # exit 1 below the bars
    python -m evals.run_diagnosis_prepass --no-write # stdout only

Bars (plan 05 P4-03): on gold-v2 diagnosis cases, the deterministic verdicts
must be at least 95% exact, measured separately on the **train** split
(80 cases) and on the frozen **diagnosis holdout** (22 new cases, never used
to tune). The eval runs the evidence→cause rules per labelled fixture line
through ``engine.taxonomy`` — no model calls anywhere in this module.

The report is written to ``evals/reports/diagnosis_prepass.json`` unless
``--out`` names a different path; ``--no-write`` prints to stdout only.
Exit codes: 0 = bars met, 1 = below the bars, 2 = infrastructure error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from taxrecon import __version__
from taxrecon.engine.taxonomy import build_context, diagnose_line

EVALS_DIR = Path(__file__).resolve().parent
GOLD = EVALS_DIR / "gold_set" / "gold-v2.jsonl"
REPORT = EVALS_DIR / "reports" / "diagnosis_prepass.json"

DETERMINISTIC_EXACT_MIN = 0.95


def load_diagnosis_cases(path: Path) -> list[dict[str, Any]]:
    return [
        case
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
        for case in [json.loads(line)]
        if case.get("kind") == "diagnosis"
    ]


def evaluate_split(cases: list[dict[str, Any]]) -> dict[str, Any]:
    total = exact = 0
    needs_model = 0
    per_cause: dict[str, list[int]] = {}
    mismatches: list[dict[str, str]] = []
    for case in cases:
        ctx = build_context(case["register"], case["gstr2b"], case.get("as_of_date"))
        by_id = {line.line_id: line for line in (*ctx.register, *ctx.gstr2b)}
        for label in case["labels"]:
            line = by_id.get(label["line"])
            if line is None:  # validator guarantees this never happens
                needs_model += 1
                continue
            verdict = diagnose_line(line, ctx)
            total += 1
            ok = verdict.cause == label["cause"]
            exact += 1 if ok else 0
            bucket = per_cause.setdefault(label["cause"], [0, 0])
            bucket[0] += 1
            bucket[1] += 1 if ok else 0
            if not ok:
                mismatches.append(
                    {
                        "case": case["name"],
                        "line": label["line"],
                        "expected": label["cause"],
                        "got": verdict.cause,
                        "rule": verdict.rule,
                    }
                )
    rate = (exact / total) if total else 0.0
    return {
        "labels": total,
        "exact": exact,
        "exact_rate": rate,
        "needs_model": needs_model,
        "per_cause": {
            cause: {"labels": n, "exact": ok, "exact_rate": (ok / n) if n else 0.0}
            for cause, (n, ok) in sorted(per_cause.items())
        },
        "mismatches": mismatches,
    }


def run_eval(gold_path: Path) -> dict[str, Any]:
    cases = load_diagnosis_cases(gold_path)
    splits: dict[str, list[dict[str, Any]]] = {"train": [], "holdout": []}
    for case in cases:
        splits.setdefault(case.get("split", "train"), []).append(case)
    result = {
        "gold_set_version": "gold-v2",
        "gold_set_sha256": hashlib.sha256(gold_path.read_bytes()).hexdigest(),
        "engine_version": __version__,
        "date": datetime.now(UTC).date().isoformat(),
        "bars": {"deterministic_exact_min": DETERMINISTIC_EXACT_MIN},
        "train": evaluate_split(splits.get("train", [])),
        "holdout": evaluate_split(splits.get("holdout", [])),
    }
    result["meets_bar"] = (
        result["train"]["exact_rate"] >= DETERMINISTIC_EXACT_MIN
        and result["holdout"]["exact_rate"] >= DETERMINISTIC_EXACT_MIN
    )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate the deterministic diagnosis pre-pass on gold-v2."
    )
    parser.add_argument("--gate", action="store_true", help="exit 1 when the bars are not met")
    parser.add_argument("--out", help="write the JSON report to this path instead")
    parser.add_argument("--no-write", action="store_true", help="print to stdout without writing")
    args = parser.parse_args(argv)
    if not GOLD.is_file():
        print(
            json.dumps({"error": "missing_gold_set", "detail": f"{GOLD} does not exist"}),
            file=sys.stderr,
        )
        return 2

    result = run_eval(GOLD)
    status = 1 if args.gate and not result["meets_bar"] else 0

    out_path = Path(args.out) if args.out else REPORT
    if not args.no_write:
        out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
