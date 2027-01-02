"""P4-02 evidence pack: EV ids, rendering, budgets, trim order (plan 05; doc 02 §6.4)."""

from __future__ import annotations

import re
from datetime import date

import pytest

from taxrecon.agents.evidence import (
    CHARS_PER_TOKEN,
    EV_ELEMENT_BUDGET,
    EV_TOKEN_BUDGET,
    EvidenceError,
    _adjacent_period,
    _period_month_end,
    as_of_line,
    estimate_tokens,
    ev_id,
    line_to_mapping,
    money,
    render_evidence_line,
)
from taxrecon.db.models import InvoiceLine

VALID = "27AAAPZ1234C1Z2"
INVALID = "27AAAPZ1234C1Z1"


def test_ev_id_deterministic_and_well_formed() -> None:
    assert ev_id("register", "line-1") == ev_id("register", "line-1")
    assert ev_id("register", "line-1") != ev_id("gstr2b", "line-1")
    assert ev_id("register", "line-1") != ev_id("register", "line-2")
    assert re.fullmatch(r"EV-[0-9a-f]{8}", ev_id("register", "line-1"))


def test_money_formats_rupees_with_indian_grouping() -> None:
    assert money(118000) == "₹1,180.00"
    assert money(100) == "₹1.00"
    assert money(123456789) == "₹1,234,567.89"
    assert money(True) == "₹0.01"  # bools count as 0/1 paise, matching the smoke renderer
    assert money(None) == "₹0.00"
    assert money("not-a-number") == "₹0.00"


def test_estimate_tokens_matches_the_p2_08_basis() -> None:
    assert estimate_tokens("") == 1
    assert estimate_tokens("a" * (4 * 10)) == 10
    assert estimate_tokens("a" * (4 * 10 + 3)) == 11
    assert estimate_tokens("abcd" * 3) == (12 + 3) // 4
    assert CHARS_PER_TOKEN == 4


def _line(**overrides: object) -> InvoiceLine:
    values: dict[str, object] = {
        "id": "line-1",
        "org_id": "org-1",
        "snapshot_id": "snap-1",
        "side": "register",
        "source_row_no": 1,
        "gstin": VALID,
        "invoice_no_raw": "INV-1",
        "invoice_date": date(2026, 10, 5),
        "doc_type": "invoice",
        "amendment_of": None,
        "is_rcm": False,
        "is_duplicate": False,
        "gstin_valid": True,
        "invoice_key": "1",
        "taxable_paise": 100000,
        "igst_paise": 18000,
        "cgst_paise": 0,
        "sgst_paise": 0,
        "cess_paise": 0,
        "total_paise": 118000,
    }
    values.update(overrides)
    return InvoiceLine(**values)  # type: ignore[arg-type]


def test_line_to_mapping_roundtrip_fields() -> None:
    line = _line(is_duplicate=True, amendment_of="OLD-1")
    mapping = line_to_mapping(line)
    assert mapping["line_id"] == "line-1"
    assert mapping["invoice_no"] == "INV-1"
    assert mapping["invoice_date"] == "2026-10-05"
    assert mapping["amendment_of"] == "OLD-1"
    assert mapping["is_duplicate"] is True
    assert mapping["total_paise"] == 118000


def test_render_evidence_line_marks_exception_targets() -> None:
    mapping = line_to_mapping(_line())
    plain, plain_ids = render_evidence_line("register", mapping)
    marked, marked_ids = render_evidence_line("register", mapping, marker=True)
    assert " <- EXCEPTION" not in plain
    assert marked.endswith(" <- EXCEPTION")
    assert plain_ids == marked_ids == [ev_id("register", "line-1")]
    for cell in (
        "EV-",
        "[register]",
        "doc=invoice",
        f"gstin={VALID}",
        "check=ok",
        "invoice_no=INV-1",
        "date=2026-10-05",
        "taxable=₹1,000.00",
        "igst=₹180.00",
        "total=₹1,180.00",
    ):
        assert cell in plain


def test_render_evidence_line_flags_invalid_gstin_and_duplicate() -> None:
    mapping = line_to_mapping(_line(gstin=INVALID, is_duplicate=True))
    rendered, _ = render_evidence_line("register", mapping)
    assert "check=fail" in rendered
    assert "duplicate=true" in rendered


def test_render_evidence_line_optional_cells() -> None:
    mapping = {
        "line_id": "line-1",
        "doc_type": "invoice",
        "gstin": VALID,
        "invoice_no": "INV-1",
        "invoice_date": "2026-10-05",
        "total_paise": 118000,
        "item_description": "Motor vehicle purchase",
    }
    rendered, _ = render_evidence_line("register", mapping)
    assert "item_description=Motor vehicle purchase" in rendered


def test_as_of_line_is_deterministic_per_value() -> None:
    first, first_ids = as_of_line(date(2026, 10, 31))
    repeated, _ = as_of_line("2026-10-31")
    assert first == repeated
    assert first_ids[0] in first
    other, _ = as_of_line(date(2026, 11, 30))
    assert other != first


def test_period_helpers() -> None:
    assert _period_month_end("2026-10") == date(2026, 10, 31)
    assert _period_month_end("2026-02") == date(2026, 2, 28)
    assert _period_month_end("2028-02") == date(2028, 2, 29)
    assert _adjacent_period("2026-01", -1) == "2025-12"
    assert _adjacent_period("2026-12", +1) == "2027-01"
    assert _adjacent_period("2026-10", +1) == "2026-11"


def test_evidence_error_carries_code() -> None:
    with pytest.raises(EvidenceError) as exc_info:
        raise EvidenceError("sample", "message")
    assert exc_info.value.code == "sample"


def test_budget_constants() -> None:
    assert EV_ELEMENT_BUDGET == 40
    assert EV_TOKEN_BUDGET == 6000
