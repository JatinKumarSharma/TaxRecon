"""Deadline boundary tests: 16(4), GSTR-3B due, IMS deadline, DRC-01C (P4-05).

Section 16(4) CGST Act, 2017: 30th November following the FY end — the
dominant expiry boundary is tested on the cutoff date itself and the day
after; FY boundaries (1 Apr / 31 Mar) are tested around them.
"""

from __future__ import annotations

from datetime import date

import pytest

from taxrecon.rules.deadlines import (
    drc01c_response_due,
    gstr3b_due_date,
    ims_action_deadline,
    s16_4_cutoff,
    s16_4_days_left,
    s16_4_is_expired,
)


class TestS164Cutoff:
    def test_early_april_invoice_expiry_is_following_nov_of_fy_end(self) -> None:
        # FY 2026-27 runs 1 Apr 2026 – 31 Mar 2027; cutoff = 2027-11-30.
        assert s16_4_cutoff(date(2026, 4, 1)) == date(2027, 11, 30)
        assert s16_4_cutoff(date(2026, 6, 15)) == date(2027, 11, 30)

    def test_match_31_march_invoice_same_fy(self) -> None:
        assert s16_4_cutoff(date(2027, 3, 31)) == date(2027, 11, 30)

    def test_mar_31_2026_is_fy_2025_26_so_cutoff_2026(self) -> None:
        assert s16_4_cutoff(date(2026, 3, 31)) == date(2026, 11, 30)
        assert s16_4_cutoff(date(2026, 3, 31)) < date(2027, 1, 1)

    def test_cutoff_date_itself_is_not_expired(self) -> None:
        assert s16_4_is_expired(date(2026, 6, 1), date(2027, 11, 30)) is False
        assert s16_4_days_left(date(2026, 6, 1), date(2027, 11, 30)) == 0

    def test_day_after_cutoff_is_expired(self) -> None:
        assert s16_4_is_expired(date(2026, 6, 1), date(2027, 12, 1)) is True
        assert s16_4_days_left(date(2026, 6, 1), date(2027, 12, 1)) == -1

    def test_days_left_is_positive_before_and_negative_after(self) -> None:
        invoice = date(2026, 6, 1)
        assert s16_4_days_left(invoice, date(2026, 6, 1)) > 0
        assert s16_4_days_left(invoice, date(2027, 11, 29)) == 1
        assert s16_4_days_left(invoice, date(2027, 12, 2)) == -2

    def test_march_invoice_expires_november_of_the_same_calendar_year(self) -> None:
        invoice = date(2026, 2, 15)
        assert s16_4_cutoff(invoice) == date(2026, 11, 30)
        assert s16_4_is_expired(invoice, date(2026, 11, 30)) is False
        assert s16_4_is_expired(invoice, date(2026, 12, 1)) is True

    def test_invalid_date_type_rejected(self) -> None:
        with pytest.raises(TypeError):
            s16_4_cutoff("2026-06-01")  # type: ignore[arg-type]


class TestGstr3bDueDate:
    def test_october_period_due_20_november(self) -> None:
        assert gstr3b_due_date("2026-10") == date(2026, 11, 20)

    def test_december_period_due_20_january_next_year(self) -> None:
        assert gstr3b_due_date("2026-12") == date(2027, 1, 20)

    def test_february_period_due_20_march(self) -> None:
        assert gstr3b_due_date("2027-02") == date(2027, 3, 20)

    def test_bad_format_rejected(self) -> None:
        for bad in ("2026-13", "2026/10", "2026-1", "26-10", ""):
            with pytest.raises(ValueError):
                gstr3b_due_date(bad)


class TestImsActionDeadline:
    def test_no_filing_date_means_due_date(self) -> None:
        assert ims_action_deadline("2026-10") == date(2026, 11, 20)

    def test_early_filing_pulls_the_deadline_forward(self) -> None:
        assert ims_action_deadline("2026-10", date(2026, 11, 10)) == date(2026, 11, 10)

    def test_late_filing_never_extends_past_due(self) -> None:
        assert ims_action_deadline("2026-10", date(2026, 11, 25)) == date(2026, 11, 20)

    def test_bad_filing_date_type_rejected(self) -> None:
        with pytest.raises(TypeError):
            ims_action_deadline("2026-10", "2026-11-10")  # type: ignore[arg-type]


class TestDrc01cResponseDue:
    def test_seven_days_from_intimation(self) -> None:
        assert drc01c_response_due(date(2026, 10, 5)) == date(2026, 10, 12)

    def test_crosses_month_boundary(self) -> None:
        assert drc01c_response_due(date(2026, 10, 29)) == date(2026, 11, 5)

    def test_bad_type_rejected(self) -> None:
        with pytest.raises(TypeError):
            drc01c_response_due("2026-10-05")  # type: ignore[arg-type]
