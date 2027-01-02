"""Decision-params YAML loader: verified against the bare Act in P4-05."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from taxrecon.rules.decision_params import (
    DecisionParamsError,
    load_decision_params,
)

REPO_PARAMS = (
    Path(__file__).resolve().parents[2] / "src" / "taxrecon" / "rules" / "decision_params.yaml"
)


def test_committed_params_load_and_carry_verified_values() -> None:
    params = load_decision_params(REPO_PARAMS)
    assert params.s50_3_interest_rate_pct == Decimal("18.0")
    assert params.interest_rate_fraction == Decimal("0.18")
    assert params.interest_day_count_denominator == 365
    assert params.gstr3b_due_day == 20
    assert params.drc01c_response_days == 7
    assert params.ims_bulk_limit == 500
    assert params.value_tolerance_paise == 100
    assert params.s16_4_claim_cutoff == "rule"
    assert "not legal or tax advice" in REPO_PARAMS.read_text(encoding="utf-8").lower()


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "params.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_unknown_key_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "params:\n"
        "  s50_3_interest_rate_pct: 18.0\n"
        "  gstr3b_due_day: 20\n"
        "  drc01c_response_days: 7\n"
        "  ims_bulk_limit: 500\n"
        "  value_tolerance_paise: 100\n"
        "  made_up_param: 1\n",
    )
    with pytest.raises(DecisionParamsError) as exc_info:
        load_decision_params(path)
    assert exc_info.value.code == "decision_params_invalid"
    assert "made_up_param" in exc_info.value.message


def test_missing_section_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, "params:\n  gstr3b_due_day: 20\n")
    with pytest.raises(DecisionParamsError):
        load_decision_params(path)


def test_bad_interest_rate_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "params:\n"
        "  s16_4_claim_cutoff: {kind: rule}\n"
        "  s16_5_relief_note: {kind: informational, note: x}\n"
        "  s50_3_interest_rate_pct: not-a-number\n"
        "  interest_day_count: {numerator: actual_days, denominator: 365}\n"
        "  gstr3b_due_day: 20\n"
        "  drc01c_response_days: 7\n"
        "  ims_bulk_limit: 500\n"
        "  value_tolerance_paise: 100\n"
        "  rate_rationalisation_note: note\n",
    )
    with pytest.raises(DecisionParamsError):
        load_decision_params(path)


def test_day_count_denominator_must_be_positive_integer(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "params:\n"
        "  s16_4_claim_cutoff: {kind: rule}\n"
        "  s16_5_relief_note: {kind: informational, note: x}\n"
        "  s50_3_interest_rate_pct: 18.0\n"
        "  interest_day_count: {numerator: actual_days, denominator: 0}\n"
        "  gstr3b_due_day: 20\n"
        "  drc01c_response_days: 7\n"
        "  ims_bulk_limit: 500\n"
        "  value_tolerance_paise: 100\n"
        "  rate_rationalisation_note: note\n",
    )
    with pytest.raises(DecisionParamsError):
        load_decision_params(path)


def test_invalid_yaml_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, "params: [this is not, valid yaml")
    with pytest.raises(DecisionParamsError) as exc_info:
        load_decision_params(path)
    assert exc_info.value.code == "decision_params_invalid"


def test_missing_file_rejected(tmp_path: Path) -> None:
    with pytest.raises(DecisionParamsError) as exc_info:
        load_decision_params(tmp_path / "does-not-exist.yaml")
    assert exc_info.value.code == "decision_params_unreadable"
