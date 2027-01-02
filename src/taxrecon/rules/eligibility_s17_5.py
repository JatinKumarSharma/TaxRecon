"""Section 17(5) blocked-credit categories (plan 05 P4-05; §8.3).

Section 17(5), CGST Act, 2017 — the statutory exceptions to the exceptions are
NOT modelled (documented limitation, registers carry this in LABELLING rule
18). Each category carries its citation; the decision layer always surfaces
the citation so a CA can override the flag with a note in the audit log.

Keyword sets are imported from ``engine.taxonomy.BLOCKED_CATEGORY_KEYWORDS`` —
the same tuples the P4-03 pre-pass gate measured 100% exact against — so the
decision layer can never drift from the measured verdict. Keyword matching on
``item_description`` only: an invoice without a description is never blocked
here; classification is evidence-visible, never inferred from amounts.

NOT LEGAL OR TAX ADVICE. Verify against the bare Act and rules, or consult a
chartered accountant, before acting.
"""

from __future__ import annotations

from dataclasses import dataclass

from taxrecon.engine.taxonomy import BLOCKED_CATEGORY_KEYWORDS

__all__ = ["BLOCKED_CATEGORIES", "BlockedCategory", "match_blocked_category", "not_tax_advice"]

_KEYWORDS_BY_CODE = dict(BLOCKED_CATEGORY_KEYWORDS)
_LOST_STOLEN_FREE_SAMPLES = (
    *_KEYWORDS_BY_CODE["free_samples"],
    *_KEYWORDS_BY_CODE["goods_lost_stolen"],
)


@dataclass(frozen=True, slots=True)
class BlockedCategory:
    code: str
    description: str
    citation: str
    keywords: tuple[str, ...]
    note: str | None = None


#: The parameterised blocked list. Keyword matching only: the statutory
#: exceptions inside Section 17(5) (further supply, passenger transport,
#: driving training, plant and machinery, etc.) are not modelled — a flagged
#: line needs a CA's override with a note, never an automatic veto.
BLOCKED_CATEGORIES: tuple[BlockedCategory, ...] = (
    BlockedCategory(
        code="motor_vehicle",
        description="Motor vehicles for carrying persons with approved seating capacity of "
        "13 or fewer persons (including the driver); exceptions: further supply of such "
        "vehicles, transportation of passengers, driving training, transportation of goods",
        citation="Section 17(5)(a), (ab) CGST Act, 2017",
        keywords=_KEYWORDS_BY_CODE["motor_vehicle"],
        note="Capacity and use exceptions (further supply / passengers / training / goods) "
        "are not modelled.",
    ),
    BlockedCategory(
        code="food_and_beverages",
        description="Food and beverages, outdoor catering, beauty treatment, health services, "
        "cosmetic and plastic surgery",
        citation="Section 17(5)(b) CGST Act, 2017",
        keywords=_KEYWORDS_BY_CODE["food_and_beverages"],
        note="Business-embedded exceptions (e.g. mandatory under employment terms) "
        "are not modelled.",
    ),
    BlockedCategory(
        code="club_membership",
        description="Membership of a club, health and fitness centre; travel benefits "
        "to employees on vacation",
        citation="Section 17(5)(b) CGST Act, 2017",
        keywords=_KEYWORDS_BY_CODE["club_membership"],
        note="Employment-mandatory benefits are not modelled.",
    ),
    BlockedCategory(
        code="works_contract_immovable",
        description="Works-contract services for construction of an immovable property "
        "(other than plant and machinery)",
        citation="Section 17(5)(c), (d) CGST Act, 2017",
        keywords=_KEYWORDS_BY_CODE["works_contract_immovable"],
        note="Plant and machinery are excluded from the block.",
    ),
    BlockedCategory(
        code="goods_lost_stolen_free_samples",
        description="Goods lost, stolen, destroyed, written off or disposed of "
        "by way of gift or free samples",
        citation="Section 17(5)(h) CGST Act, 2017",
        keywords=_LOST_STOLEN_FREE_SAMPLES,
        note="Circular No. 92/11/2019-GST dated 07.03.2019: free samples distributed "
        "in the course of business may themselves be a supply under Schedule I — the "
        "flag blocks ITC for the recipient, not automatically the supplier.",
    ),
    BlockedCategory(
        code="personal_consumption",
        description="Goods or services used for personal consumption",
        citation="Section 17(5)(g) CGST Act, 2017",
        keywords=_KEYWORDS_BY_CODE["personal_consumption"],
        note="Mixed-use apportionment is not modelled.",
    ),
)


def match_blocked_category(item_description: str | None) -> BlockedCategory | None:
    """Return the blocked category the description evidences, else None.

    Keyword matching only; an absent or empty description never blocks.
    """
    if not item_description:
        return None
    text = item_description.lower()
    for category in BLOCKED_CATEGORIES:
        if any(keyword in text for keyword in category.keywords):
            return category
    return None


def not_tax_advice() -> str:
    return (
        "This is not legal or tax advice. Verify against the CGST Act, 2017, the "
        "CGST Rules, 2017 and the latest notifications and circulars, or consult a "
        "chartered accountant, before acting."
    )
