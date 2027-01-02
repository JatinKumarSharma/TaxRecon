"""Section 17(5) blocked-category matching (plan 05 P4-05; §8.3).

Keyword sets are imported from ``engine.taxonomy.BLOCKED_CATEGORY_KEYWORDS`` —
the same tuples the P4-03 pre-pass gate measured 100% exact against — so the
decision layer can never drift from the measured verdict.
"""

from __future__ import annotations

import pytest

from taxrecon.engine.taxonomy import BLOCKED_CATEGORY_KEYWORDS
from taxrecon.rules.eligibility_s17_5 import (
    BLOCKED_CATEGORIES,
    match_blocked_category,
    not_tax_advice,
)

_KEYWORDS_BY_CODE = dict(BLOCKED_CATEGORY_KEYWORDS)


def test_categories_keyword_sets_come_from_the_taxonomy() -> None:
    expected_map: dict[str, tuple[str, ...]] = {
        "motor_vehicle": ("motor_vehicle",),
        "food_and_beverages": ("food_and_beverages",),
        "club_membership": ("club_membership",),
        "works_contract_immovable": ("works_contract_immovable",),
        "goods_lost_stolen_free_samples": ("free_samples", "goods_lost_stolen"),
        "personal_consumption": ("personal_consumption",),
    }
    for category in BLOCKED_CATEGORIES:
        parts = expected_map[category.code]
        expected = tuple(kw for code in parts for kw in _KEYWORDS_BY_CODE[code])
        assert category.keywords == expected


@pytest.mark.parametrize(
    ("description", "code"),
    [
        ("motor vehicle - company SUV", "motor_vehicle"),
        ("Renting of motor vehicles for staff", "motor_vehicle"),
        ("Food & beverages - canteen catering", "food_and_beverages"),
        ("F&B supplies for office", "food_and_beverages"),
        ("Club membership annual fees", "club_membership"),
        ("Gym membership for employees", "club_membership"),
        ("Works contract for new factory building", "works_contract_immovable"),
        ("Goods lost in transit", "goods_lost_stolen_free_samples"),
        ("Free samples distributed at exhibition", "goods_lost_stolen_free_samples"),
        ("Personal consumption items", "personal_consumption"),
    ],
)
def test_blocked_descriptions_match(description: str, code: str) -> None:
    match = match_blocked_category(description)
    assert match is not None
    assert match.code == code
    assert match.citation.startswith("Section 17(5)")


def test_absent_description_is_never_blocked() -> None:
    assert match_blocked_category(None) is None
    assert match_blocked_category("") is None
    assert match_blocked_category("   ") is None


def test_unrelated_description_is_never_blocked() -> None:
    assert match_blocked_category("Office stationery and printer toner") is None
    assert match_blocked_category("Freight charges for dispatch of goods") is None


def test_motor_vehicle_case_insensitive() -> None:
    assert match_blocked_category("MOTOR VEHICLE - COMPANY") is not None


def test_not_tax_advice_line_is_present() -> None:
    assert "not legal or tax advice" in not_tax_advice()
