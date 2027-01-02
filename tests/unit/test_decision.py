"""Decision layer matrix tests: the §8.3 recommendation table (plan 05 P4-05).

Pure functions over explicit dates; the LLM never computes amounts. Every
recommendation carries the not-tax-advice disclaimer, and blocked claims are
cited to the Section 17(5) limb.
"""

from __future__ import annotations

from datetime import date

from taxrecon.rules.decision import NOT_TAX_ADVICE, decide_exception

PERIOD = "2026-10"
AS_OF = date(2026, 10, 31)  # period month end, deterministic anchor


def _decide(**overrides: object):  # pragma: no cover - thin wrapper
    kwargs: dict[str, object] = {
        "side": "register",
        "label": None,
        "label_source": None,
        "bucket": "open",
        "amount_paise": 118_000,
        "other_amount_paise": None,
        "item_description": None,
        "invoice_date": date(2026, 10, 5),
        "period": PERIOD,
        "as_of_date": AS_OF,
        "gstr3b_filed_on": None,
    }
    kwargs.update(overrides)
    return decide_exception(**kwargs)  # type: ignore[arg-type]


class TestAmbiguity:
    def test_ambiguous_bucket_is_manual_review_regardless_of_label(self) -> None:
        for label in (None, "timing_late_filing", "supplier_not_filed", "duplicate_entry"):
            decision = _decide(bucket="ambiguous", label=label)
            assert decision.recommended_action == "manual_review"
            assert "candidate" in decision.reason.lower() or "ambiguous" in decision.reason.lower()


class TestBlockedEligibility:
    def test_blocked_description_overrides_label(self) -> None:
        decision = _decide(
            item_description="motor vehicle - company SUV", label="timing_late_filing"
        )
        assert decision.recommended_action == "do_not_claim"
        assert decision.citations == ["Section 17(5)(a), (ab) CGST Act, 2017"]

    def test_deterministic_blocked_label_without_description(self) -> None:
        decision = _decide(label="blocked_credit_s17_5", label_source="deterministic")
        assert decision.recommended_action == "do_not_claim"
        assert decision.citations == ["Section 17(5) CGST Act, 2017"]

    def test_agent_blocked_label_is_not_auto_reversed(self) -> None:
        decision = _decide(label="blocked_credit_s17_5", label_source="agent")
        assert decision.recommended_action == "manual_review"
        assert "verify" in decision.reason.lower()

    def test_human_blocked_label_is_not_auto_reversed(self) -> None:
        decision = _decide(label="blocked_credit_s17_5", label_source="human")
        assert decision.recommended_action == "manual_review"


class TestS164Cutoff:
    def test_expired_window_is_do_not_claim_time_barred(self) -> None:
        decision = _decide(invoice_date=date(2025, 6, 1), as_of_date=date(2027, 12, 1))
        assert decision.recommended_action == "do_not_claim"
        assert "16(4)" in decision.reason
        assert decision.citations == ["Section 16(4) CGST Act, 2017"]

    def test_cutoff_date_itself_is_not_expired(self) -> None:
        decision = _decide(
            invoice_date=date(2026, 6, 1),
            as_of_date=date(2027, 11, 30),
            label="timing_late_filing",
        )
        assert decision.recommended_action == "defer"

    def test_missing_invoice_date_notes_the_gap(self) -> None:
        decision = _decide(invoice_date=None)
        assert any("cutoff" in note for note in decision.notes)


class TestLabelRecommendations:
    def test_timing_late_filing_defers(self) -> None:
        decision = _decide(label="timing_late_filing")
        assert decision.recommended_action == "defer"

    def test_supplier_not_filed_chases_supplier(self) -> None:
        decision = _decide(label="supplier_not_filed")
        assert decision.recommended_action == "chase_supplier"
        assert any("Interest exposure" in note for note in decision.notes)

    def test_supplier_gstin_mismatch_chases_supplier(self) -> None:
        decision = _decide(label="supplier_gstin_mismatch")
        assert decision.recommended_action == "chase_supplier"

    def test_chase_interest_is_zero_before_utilisation(self) -> None:
        # assumed utilisation = 2026-11-20 (the period's 3B due date); as_of earlier -> no interest
        decision = _decide(label="supplier_not_filed", as_of_date=date(2026, 10, 31))
        assert decision.interest_exposure_paise is None

    def test_chase_interest_accrues_after_utilisation(self) -> None:
        decision = _decide(label="supplier_not_filed", as_of_date=date(2026, 12, 31))
        assert decision.interest_exposure_paise is not None
        assert decision.interest_exposure_paise > 0
        # 118,000 paise x 18% x 41 days / (100 x 365) = 2,386.35... -> 2,386
        assert decision.interest_exposure_paise == 2_386

    def test_value_difference_with_both_amounts_splits_claim(self) -> None:
        decision = _decide(
            label="value_or_rate_difference",
            amount_paise=118_000,
            other_amount_paise=100_000,
        )
        assert decision.recommended_action == "claim"
        assert "Claimable: ₹1,000.00" in " ".join(decision.notes)

    def test_value_difference_without_other_amount_is_manual_review(self) -> None:
        decision = _decide(label="value_or_rate_difference", other_amount_paise=None)
        assert decision.recommended_action == "manual_review"

    def test_duplicate_is_manual_review(self) -> None:
        assert _decide(label="duplicate_entry").recommended_action == "manual_review"

    def test_amendment_not_paired_is_manual_review(self) -> None:
        assert _decide(label="amendment_not_paired").recommended_action == "manual_review"

    def test_rcm_entry_never_claimed_automatically(self) -> None:
        decision = _decide(label="rcm_entry")
        assert decision.recommended_action == "manual_review"
        assert "RCM" in decision.reason

    def test_2b_default_is_reject_in_ims(self) -> None:
        decision = _decide(side="gstr2b")
        assert decision.recommended_action == "reject_in_ims"
        assert decision.citations == ["Section 38 CGST Act, 2017; rule 60(6A) CGST Rules, 2017"]

    def test_2b_one_sided_credit_note_is_reject_in_ims(self) -> None:
        decision = _decide(side="gstr2b", label="one_sided_credit_note")
        assert decision.recommended_action == "reject_in_ims"

    def test_register_one_sided_credit_note_is_manual_review(self) -> None:
        decision = _decide(side="register", label="one_sided_credit_note")
        assert decision.recommended_action == "manual_review"

    def test_insufficient_evidence_is_manual_review(self) -> None:
        assert _decide(label="insufficient_evidence").recommended_action == "manual_review"

    def test_missing_label_is_manual_review(self) -> None:
        assert _decide(label=None).recommended_action == "manual_review"


class TestCardAndDisclaimer:
    def test_every_card_carries_the_not_tax_advice_line(self) -> None:
        for label in (
            None,
            "timing_late_filing",
            "supplier_not_filed",
            "blocked_credit_s17_5",
            "value_or_rate_difference",
        ):
            decision = _decide(label=label)
            assert NOT_TAX_ADVICE in decision.notes

    def test_deadlines_are_populated(self) -> None:
        decision = _decide(label="timing_late_filing")
        assert decision.deadlines["s16_4_cutoff"] == "2027-11-30"
        assert decision.deadlines["gstr3b_due_date"] == "2026-11-20"
        assert decision.deadlines["ims_action_deadline"] == "2026-11-20"
        assert decision.deadlines["period"] == PERIOD

    def test_to_card_carries_disclaimer_and_deadlines(self) -> None:
        card = _decide(label="timing_late_filing").to_card()
        assert "not legal or tax advice" in card["disclaimer"].lower()
        assert card["recommended_action"] == "defer"
        assert card["deadlines"]["s16_4_cutoff"] == "2027-11-30"


class TestReversalOrdering:
    def test_cutoff_does_not_mask_blocked_credit(self) -> None:
        # The 16(4) window closed AND the credit is blocked: blocked wins (both are do_not_claim).
        decision = _decide(
            invoice_date=date(2025, 6, 1),
            as_of_date=date(2027, 12, 1),
            item_description="works contract for factory",
        )
        assert decision.recommended_action == "do_not_claim"
        assert decision.citations == ["Section 17(5)(c), (d) CGST Act, 2017"]
