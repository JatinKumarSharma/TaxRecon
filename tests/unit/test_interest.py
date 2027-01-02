"""Interest computation boundaries (plan 05 P4-05; §8.1, §18.1).

Section 50(3): rate from the parameter file (verified 18% p.a.); actual days
over 365; exact integer paise, half-up rounding; utilisation to reversal
bounds only.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from taxrecon.rules.interest import interest_between, interest_paise


class TestInterestPaise:
    def test_full_year_at_18_percent(self) -> None:
        # 11,800,000 paise (₹1,18,000) x 18% x 365/365 = ₹21,240.00
        assert interest_paise(11_800_000, date(2026, 10, 1), date(2027, 10, 1)) == 2_124_000

    def test_thirty_days_exact_arithmetic(self) -> None:
        # 11,800,000 x 18 x 30 / (100 x 365) = 174,575.34... -> 174,575
        assert interest_paise(11_800_000, date(2026, 10, 1), date(2026, 10, 31)) == 174_575

    def test_one_day(self) -> None:
        # 11,800,000 x 18 / 36,500 = 5,819.178... -> 5,819
        assert interest_paise(11_800_000, date(2026, 10, 1), date(2026, 10, 2)) == 5_819

    def test_leap_year_day_count_uses_actual_days(self) -> None:
        # 2028 is a leap year: 2028-01-01 .. 2029-01-01 = 366 days, /365 basis.
        assert interest_paise(11_800_000, date(2028, 1, 1), date(2029, 1, 1)) == int(
            11_800_000 * 18 * 366 / 36500
        )
        # 2027 is not: 2027-01-01 .. 2028-01-01 = 365 days.
        assert interest_paise(11_800_000, date(2027, 1, 1), date(2028, 1, 1)) == 2_124_000
        # Spanning 29 Feb 2028 counts it: 2028-02-28 .. 2028-03-01 = 2 days.
        assert interest_paise(11_800_000, date(2028, 2, 28), date(2028, 3, 1)) == (
            int(11_800_000 * 18 * 2 / 36500)
        )

    def test_half_paisa_rounds_half_up(self) -> None:
        # principal*rate*days = 18,250 with rate 1% and 1 day -> exactly 0.5 -> 1
        assert (
            interest_paise(18_250, date(2026, 10, 1), date(2026, 10, 2), rate_pct=Decimal("1")) == 1
        )
        # one paisa below the half boundary rounds down
        assert (
            interest_paise(18_249, date(2026, 10, 1), date(2026, 10, 2), rate_pct=Decimal("1")) == 0
        )

    def test_rate_override_applies(self) -> None:
        interest_paise(11_800_000, date(2026, 10, 1), date(2026, 10, 31))
        doubled = interest_paise(
            11_800_000, date(2026, 10, 1), date(2026, 10, 31), rate_pct=Decimal("36")
        )
        # 11,800,000 x 36 x 30 / 36,500 = 349,150.68... -> 349,151 (half-up)
        assert doubled == 349_151

    def test_zero_principal(self) -> None:
        assert interest_paise(0, date(2026, 10, 1), date(2026, 12, 31)) == 0

    def test_negative_range_rejected(self) -> None:
        with pytest.raises(ValueError):
            interest_paise(11_800_000, date(2026, 10, 31), date(2026, 10, 1))

    def test_negative_principal_rejected(self) -> None:
        with pytest.raises(ValueError):
            interest_paise(-1, date(2026, 10, 1), date(2026, 10, 2))

    def test_non_integer_principal_rejected(self) -> None:
        with pytest.raises(TypeError):
            interest_paise(11_800_000.5, date(2026, 10, 1), date(2026, 10, 2))  # type: ignore[arg-type]

    def test_negative_rate_rejected(self) -> None:
        with pytest.raises(ValueError):
            interest_paise(11_800_000, date(2026, 10, 1), date(2026, 10, 2), rate_pct=Decimal("-1"))


class TestInterestBetween:
    def test_reports_components_and_day_count(self) -> None:
        report = interest_between(11_800_000, date(2026, 10, 1), date(2026, 10, 31))
        assert report["principal_paise"] == 11_800_000
        assert report["rate_pct"] == "18.0"
        assert report["days"] == 30
        assert report["day_count"] == "actual/365"
        assert report["interest_paise"] == 174_575
        assert report["from_date"] == "2026-10-01"
        assert report["to_date"] == "2026-10-31"
