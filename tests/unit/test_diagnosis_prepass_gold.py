"""Gold-v2 diagnosis eval gate (P4-03): the pre-pass must clear ≥ 95% exact.

Runs the same measurement as ``evals/run_diagnosis_prepass.py --gate`` over the
committed gold set: deterministic verdicts per labelled line, train split
(80 cases) and the frozen 22-case diagnosis holdout (new cases, never used to
tune). Also pins the split arithmetic so the two cannot drift apart.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GOLD_V2 = ROOT / "evals" / "gold_set" / "gold-v2.jsonl"

_SPEC = importlib.util.spec_from_file_location(
    "run_diagnosis_prepass", ROOT / "evals" / "run_diagnosis_prepass.py"
)
_MODULE = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
assert _SPEC is not None and _SPEC.loader is not None
_SPEC.loader.exec_module(_MODULE)
run_eval = _MODULE.run_eval


def test_committed_gold_v2_prepass_meets_bar() -> None:
    result = run_eval(GOLD_V2)
    assert result["meets_bar"], json.dumps(result, indent=2)
    assert result["train"]["exact_rate"] >= 0.95
    assert result["holdout"]["exact_rate"] >= 0.95
    assert result["train"]["needs_model"] == 0
    assert result["holdout"]["needs_model"] == 0


def test_committed_gold_v2_carries_the_diagnosis_holdout() -> None:
    cases = [
        json.loads(line)
        for line in GOLD_V2.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    diag = [c for c in cases if c.get("kind") == "diagnosis"]
    train = [c for c in diag if c["split"] == "train"]
    holdout = [c for c in diag if c["split"] == "holdout"]
    # 80 train diagnosis cases (7 per cause + 10 insufficient_evidence) …
    assert len(train) == 80
    train_counts: dict[str, int] = {}
    for case in train:
        cause = case["slices"][1]
        train_counts[cause] = train_counts.get(cause, 0) + 1
    assert train_counts["insufficient_evidence"] == 10
    assert len(train_counts) == 11
    assert all(
        count == 7 for cause, count in train_counts.items() if cause != "insufficient_evidence"
    )
    # … plus the frozen 22-case diagnosis holdout (2 per cause + 2 insufficient)
    assert len(holdout) == 22
    holdout_counts: dict[str, int] = {}
    for case in holdout:
        cause = case["slices"][1]
        holdout_counts[cause] = holdout_counts.get(cause, 0) + 1
        assert case["name"].startswith("diag_holdout_")
        assert case["expected_pairs"] == []
    assert holdout_counts["insufficient_evidence"] == 2
    assert len(holdout_counts) == 11
    assert all(count == 2 for cause, count in holdout_counts.items())


def test_match_gate_cases_are_untouched_by_the_diagnosis_holdout() -> None:
    cases = [
        json.loads(line)
        for line in GOLD_V2.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    holdout_match = [c for c in cases if c.get("kind") == "match" and c["split"] == "holdout"]
    assert len(holdout_match) == 21  # the frozen 2027-01-01 match holdout
    diag_names = {hc["name"] for hc in cases if hc.get("kind") == "diagnosis"}
    assert all(c["name"] not in diag_names for c in holdout_match)
