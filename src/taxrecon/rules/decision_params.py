"""Loader and validation for ``rules/decision_params.yaml`` (plan 05 P4-05).

Legal parameters live in the YAML file with their citations in the comments;
Python never hard-codes them. The loader rejects unknown keys, wrong types and
missing sections so a malformed edit fails loudly (import time) instead of
silently changing what the decision layer says.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

__all__ = ["DecisionParams", "DecisionParamsError", "load_decision_params"]


class DecisionParamsError(Exception):
    """Illegal decision-params file with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class DecisionParams:
    """The verified parameter set (plan 05 §8.1)."""

    #: Section 16(4) claim cutoff is computed from the FY end of the
    #: invoice — see deadlines.py. This is the nominal calendar rule.
    s16_4_claim_cutoff: str
    s16_5_relief_note: str
    s50_3_interest_rate_pct: Decimal
    interest_day_count_denominator: int
    gstr3b_due_day: int
    drc01c_response_days: int
    ims_bulk_limit: int
    value_tolerance_paise: int
    rate_rationalisation_note: str

    @property
    def interest_rate_fraction(self) -> Decimal:
        """18.0 -> Decimal("0.18") (never via float division)."""
        return self.s50_3_interest_rate_pct / Decimal(100)


def default_params_path() -> Path:
    """Resolve ``decision_params.yaml`` from the package (source tree or wheel)."""
    return Path(__file__).resolve().parents[1] / "rules" / "decision_params.yaml"


def _require_mapping(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DecisionParamsError(
            "decision_params_invalid", f"{name}: expected a mapping, got {type(value).__name__}"
        )
    return {str(key): item for key, item in value.items()}


def _require_int(value: object, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DecisionParamsError(
            "decision_params_invalid", f"{name}: expected an integer, got {value!r}"
        )
    if value < minimum:
        raise DecisionParamsError(
            "decision_params_invalid", f"{name}: must be >= {minimum}, got {value}"
        )
    return int(value)


def _require_decimal(value: object, name: str, *, minimum: Decimal = Decimal("0")) -> Decimal:
    try:
        decimal = Decimal(str(value))
    except Exception as exc:
        raise DecisionParamsError(
            "decision_params_invalid", f"{name}: expected a number, got {value!r}"
        ) from exc
    if decimal < minimum:
        raise DecisionParamsError(
            "decision_params_invalid", f"{name}: must be >= {minimum}, got {decimal}"
        )
    return decimal


def _require_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DecisionParamsError(
            "decision_params_invalid", f"{name}: expected a non-empty string, got {value!r}"
        )
    return value.strip()


def load_decision_params(path: Path | None = None) -> DecisionParams:
    """Load, validate and return the decision parameters (fail loudly)."""
    resolved = path or default_params_path()
    try:
        raw: object = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    except OSError as exc:
        raise DecisionParamsError(
            "decision_params_unreadable", f"cannot read {resolved}: {exc}"
        ) from exc
    except yaml.YAMLError as exc:
        raise DecisionParamsError(
            "decision_params_invalid", f"invalid YAML in {resolved}: {exc}"
        ) from exc

    root = _require_mapping(raw, "decision_params root")
    params = _require_mapping(root.get("params"), "params")
    unknown = sorted(set(params) - _KNOWN_KEYS)
    if unknown:
        raise DecisionParamsError(
            "decision_params_invalid",
            f"params: unknown key(s) {', '.join(unknown)}; "
            "adding a parameter means updating rules/decision_params.py and this list",
        )

    s16_4 = _require_mapping(params.get("s16_4_claim_cutoff"), "s16_4_claim_cutoff")
    kind = _require_str(s16_4.get("kind"), "s16_4_claim_cutoff.kind")
    if kind != "rule":
        raise DecisionParamsError(
            "decision_params_invalid",
            f"s16_4_claim_cutoff.kind: only the computed 'rule' cutoff is supported, got {kind!r}",
        )
    relief = _require_mapping(params.get("s16_5_relief_note"), "s16_5_relief_note")
    relief_note = _require_str(relief.get("note"), "s16_5_relief_note.note")

    interest_day = _require_mapping(params.get("interest_day_count"), "interest_day_count")
    denominator = _require_int(
        interest_day.get("denominator"), "interest_day_count.denominator", minimum=1
    )

    return DecisionParams(
        s16_4_claim_cutoff="rule",
        s16_5_relief_note=relief_note,
        s50_3_interest_rate_pct=_require_decimal(
            params.get("s50_3_interest_rate_pct"), "s50_3_interest_rate_pct"
        ),
        interest_day_count_denominator=denominator,
        gstr3b_due_day=_require_int(params.get("gstr3b_due_day"), "gstr3b_due_day", minimum=1),
        drc01c_response_days=_require_int(
            params.get("drc01c_response_days"), "drc01c_response_days", minimum=1
        ),
        ims_bulk_limit=_require_int(params.get("ims_bulk_limit"), "ims_bulk_limit", minimum=1),
        value_tolerance_paise=_require_int(
            params.get("value_tolerance_paise"), "value_tolerance_paise"
        ),
        rate_rationalisation_note=_require_str(
            params.get("rate_rationalisation_note"), "rate_rationalisation_note"
        ),
    )


_KNOWN_KEYS = frozenset(
    {
        "s16_4_claim_cutoff",
        "s16_5_relief_note",
        "s50_3_interest_rate_pct",
        "interest_day_count",
        "gstr3b_due_day",
        "drc01c_response_days",
        "ims_bulk_limit",
        "value_tolerance_paise",
        "rate_rationalisation_note",
    }
)
