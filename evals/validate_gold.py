"""Gold-v2 gold-set validator (schema + fixtures)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import jsonschema

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE))

EVALS_DIR = Path(__file__).resolve().parent
GOLD_V2 = EVALS_DIR / "gold_set" / "gold-v2.jsonl"


def validate(path: Path | None = None) -> tuple[bool, list[str]]:
    schema = json.loads((EVALS_DIR / "gold_set" / "schema.json").read_text(encoding="utf-8"))
    gold = path or GOLD_V2
    errors: list[str] = []
    names: set[str] = set()
    for i, line in enumerate(gold.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"line {i}: not valid JSON: {exc.msg}")
            continue
        if not isinstance(case, dict):
            errors.append(f"line {i}: case must be a JSON object")
            continue
        try:
            jsonschema.validate(case, schema)
        except jsonschema.ValidationError as exc:
            errors.append(f"line {i}: {exc.message}")
        if case.get("name") in names:
            errors.append(f"line {i}: duplicate name {case.get('name')}")
        names.add(case.get("name", ""))
        reg_ids = {r["line_id"] for r in case.get("register", [])}
        two_ids = {r["line_id"] for r in case.get("gstr2b", [])}
        for pair in case.get("expected_pairs", []):
            if pair["register"] not in reg_ids or pair["gstr2b"] not in two_ids:
                errors.append(f"line {i}: pair {pair} references unknown line ids")
        known = reg_ids | two_ids
        for label in case.get("labels", []):
            if label.get("line") not in known:
                errors.append(f"line {i}: label {label} references unknown line id")
        kind = case.get("kind")
        if kind == "match" and case.get("labels"):
            errors.append(f"line {i}: kind 'match' cases must not carry labels")
        if kind == "diagnosis":
            if not case.get("labels"):
                errors.append(f"line {i}: kind 'diagnosis' cases must carry labels")
            if case.get("expected_pairs"):
                errors.append(f"line {i}: kind 'diagnosis' cases must not carry expected_pairs")
    return not errors, errors


if __name__ == "__main__":
    ok, errs = validate()
    for e in errs:
        print(e, file=sys.stderr)
    print("GOLD SET OK" if ok else "GOLD SET INVALID")
    raise SystemExit(0 if ok else 1)
