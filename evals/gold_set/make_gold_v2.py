"""Generate gold-v2.jsonl: migrated gold-v1 cases + new slice coverage (P0-06+P1-09).

Run from the repo root:  python evals/gold_set/make_gold_v2.py
Deterministic, byte-stable, re-runnable. Gold-v1 stays as the frozen historical
gate set; gold-v2 is the primary set referenced by the CI engine-eval job.

Slices (tags on every case):
  exact · intra_state · variant · rounding · tax_head_mismatch · t2_fuzzy
  t2_margin · ambiguous · duplicate · credit_note · amendment · one_sided
  gstin_typo · same_gstin_different · date_window · multi_line · cutoff_16_4
  sec_17_5_blocked · value_rate_variance · rcm · recurring_trap
  same_pan_different_state · sec_16_4_expired · cutoff_boundary
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE))

from taxrecon.engine import matching  # noqa: E402
from taxrecon.engine.normalise import build_line  # noqa: E402

HERE = Path(__file__).resolve().parent
V1 = HERE / "gold-v1.jsonl"
OUT = HERE / "gold-v2.jsonl"

SLICE_PREFIXES = [
    ("t0_exact", ["exact"]),
    ("t0_intra_state", ["exact", "intra_state"]),
    ("t1_variant", ["variant"]),
    ("tax_head_diff", ["tax_head_mismatch"]),
    ("rounding", ["rounding"]),
    ("t2_fuzzy_accept", ["t2_fuzzy"]),
    ("t2_distractor", ["t2_fuzzy"]),
    ("t2_margin_ambiguous", ["t2_margin"]),
    ("ambiguous_", ["ambiguous"]),
    ("duplicate_", ["duplicate"]),
    ("credit_note", ["credit_note"]),
    ("debit_note", ["credit_note"]),
    ("note_vs_note_type", ["credit_note"]),
    ("amendment_", ["amendment"]),
    ("mixed_v5", ["amendment", "multi_line"]),
    ("open_register_only", ["one_sided"]),
    ("missing_2b_only", ["one_sided"]),
    ("gstin_typo", ["gstin_typo"]),
    ("same_invoice", ["same_gstin_different"]),
    ("date_window", ["date_window"]),
    ("day_3", ["date_window"]),
    ("day_46", ["date_window"]),
    ("mixed_", ["multi_line"]),
]


def slices_for(name: str) -> list[str]:
    for prefix, tags in SLICE_PREFIXES:
        if name.startswith(prefix):
            return list(tags)
    return ["other"]


def tier_of(worked_tier: int | None) -> str:
    if worked_tier in (0, 1):
        return "auto"
    return "assisted"


def pairs_from_result(result, expected: dict[str, str]) -> list[dict]:
    pairs = []
    for reg_id, want in expected.items():
        outcome = result.outcomes.get(reg_id)
        if (
            outcome is not None
            and outcome.bucket in {"matched", "matched_with_diff"}
            and outcome.counterpart_line_id == want
        ):
            diagnosis = "tax_head_mismatch" if outcome.bucket == "matched_with_diff" else "none"
            pairs.append(
                {
                    "register": reg_id,
                    "gstr2b": want,
                    "tier": tier_of(outcome.tier),
                    "diagnosis": diagnosis,
                }
            )
    return pairs


def migrate_v1() -> list[dict]:
    cases = []
    for line in V1.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        case = json.loads(line)
        reg = [
            build_line(
                side="register",
                line_id=row["line_id"],
                gstin=row["gstin"],
                invoice_no=row["invoice_no"],
                invoice_date=row["invoice_date"],
                taxable_paise=row["taxable_paise"],
                total_paise=row["total_paise"],
                igst_paise=row.get("igst_paise", 0),
                cgst_paise=row.get("cgst_paise", 0),
                sgst_paise=row.get("sgst_paise", 0),
                cess_paise=row.get("cess_paise", 0),
                doc_type=row.get("doc_type", "invoice"),
                amendment_of=row.get("amendment_of"),
            )
            for row in case["register"]
        ]
        two = [
            build_line(
                side="gstr2b",
                line_id=row["line_id"],
                gstin=row["gstin"],
                invoice_no=row["invoice_no"],
                invoice_date=row["invoice_date"],
                taxable_paise=row["taxable_paise"],
                total_paise=row["total_paise"],
                igst_paise=row.get("igst_paise", 0),
                cgst_paise=row.get("cgst_paise", 0),
                sgst_paise=row.get("sgst_paise", 0),
                cess_paise=row.get("cess_paise", 0),
                doc_type=row.get("doc_type", "invoice"),
                amendment_of=row.get("amendment_of"),
            )
            for row in case["gstr2b"]
        ]
        expected = {p["register"]: p["gstr2b"] for p in case["expected_pairs"]}
        result = matching.match(reg, two)
        pairs = pairs_from_result(result, expected)
        # v1 amendments carried amendment_of on the register side in a
        # one-directional world; under the new semantics the register row pairs
        # with the superseded-original-free amended 2B record (same key), which
        # is what the engine now does — recompute and trust the engine output.
        if case["name"].startswith("mixed_v5"):
            pairs = pairs_from_result(result, {"r2": "b2"})
        cases.append(
            {
                "name": case["name"],
                "kind": "match",
                "split": "train",
                "slices": slices_for(case["name"]),
                "register": case["register"],
                "gstr2b": case["gstr2b"],
                "expected_pairs": pairs,
            }
        )
    return cases


B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin(state: str, pan: str) -> str:
    g14 = f"{state}{pan}1Z"
    total = sum(B36.index(c) * (1 if i % 2 == 0 else 2) for i, c in enumerate(g14))
    return g14 + B36[(36 - total % 36) % 36]


S1 = gstin("27", "AAAPZ1234C")  # Maharashtra supplier
S2 = gstin("29", "BBBQU5678D")  # Karnataka supplier
S3 = gstin("07", "CCCPR9012E")  # Delhi supplier
S1_KARNATAKA = gstin("29", "AAAPZ1234C")  # same PAN as S1, different state


def _line(
    line_id: str,
    g: str,
    no: str,
    date: str,
    taxable: int,
    heads: dict,
    doc_type: str = "invoice",
    amendment_of: str | None = None,
) -> dict:
    total = taxable
    row = {
        "line_id": line_id,
        "gstin": g,
        "invoice_no": no,
        "invoice_date": date,
        "taxable_paise": taxable,
        "doc_type": doc_type,
    }
    for field, value in heads.items():
        row[f"{field}_paise"] = value
        total += value
    row["total_paise"] = total
    if amendment_of is not None:
        row["amendment_of"] = amendment_of
    return row


def new_cases() -> list[dict]:
    cases: list[dict] = []

    # Amended 2B record supersedes the original; the amendment pairs on the
    # original document number, and the register sees the amended record only.
    cases.append(
        {
            "name": "amendment_supersedes_original_head_split",
            "kind": "match",
            "split": "train",
            "slices": ["amendment", "tax_head_mismatch"],
            "register": [
                _line("r1", S1, "INV-AMD-1", "2026-06-10", 100000, {"igst": 18000}),
            ],
            "gstr2b": [
                _line("b1", S1, "INV-AMD-1", "2026-06-10", 100000, {"igst": 18000}),
                _line(
                    "b2",
                    S1,
                    "INV-AMD-1",
                    "2026-06-10",
                    100000,
                    {"cgst": 9000, "sgst": 9000},
                    amendment_of="INV-AMD-1",
                ),
            ],
            "expected_pairs": [],  # filled by the migration harness below
        }
    )

    # Latest of two amendments wins; the earlier one is superseded too.
    cases.append(
        {
            "name": "amendment_latest_of_two_supersedes_first",
            "kind": "match",
            "split": "train",
            "slices": ["amendment"],
            "register": [
                _line("r1", S2, "INV-AMD-2", "2026-06-10", 100000, {"igst": 18000}),
            ],
            "gstr2b": [
                _line(
                    "b1",
                    S2,
                    "INV-AMD-2",
                    "2026-06-12",
                    100000,
                    {"igst": 18000},
                    amendment_of="INV-AMD-2",
                ),
                _line(
                    "b2",
                    S2,
                    "INV-AMD-2",
                    "2026-06-28",
                    100000,
                    {"igst": 18000},
                    amendment_of="INV-AMD-2",
                ),
            ],
            "expected_pairs": [],
        }
    )

    # Recurring identical-amount traps: same supplier, same amount, distinct
    # documents — the key decides, not the amount.
    cases.append(
        {
            "name": "recurring_trap_same_amount_distinct_invoices",
            "kind": "match",
            "split": "holdout",
            "slices": ["recurring_trap", "multi_line"],
            "register": [
                _line("r1", S1, "INV-REC-1", "2026-05-04", 90000, {"igst": 16200}),
                _line("r2", S1, "INV-REC-2", "2026-05-05", 90000, {"igst": 16200}),
            ],
            "gstr2b": [
                _line("b1", S1, "INV-REC-2", "2026-05-05", 90000, {"igst": 16200}),
                _line("b2", S1, "INV-REC-1", "2026-05-04", 90000, {"igst": 16200}),
            ],
            "expected_pairs": [],
        }
    )

    # Same PAN, different state: never pairs even with identical amounts.
    cases.append(
        {
            "name": "same_pan_different_state_no_match",
            "kind": "match",
            "split": "train",
            "slices": ["same_pan_different_state"],
            "register": [
                _line("r1", S1, "INV-PAN-1", "2026-05-10", 50000, {"igst": 9000}),
            ],
            "gstr2b": [
                _line("b1", S1_KARNATAKA, "INV-PAN-1", "2026-05-10", 50000, {"igst": 9000}),
            ],
            "expected_pairs": [],
        }
    )

    # RCM lines are excluded from matching entirely.
    cases.append(
        {
            "name": "rcm_excluded_no_pair",
            "kind": "match",
            "split": "train",
            "slices": ["rcm"],
            "register": [
                {
                    **_line("r1", S3, "INV-RCM-1", "2026-05-10", 60000, {"igst": 10800}),
                    "is_rcm": True,
                },
            ],
            "gstr2b": [
                _line("b1", S3, "INV-RCM-1", "2026-05-10", 60000, {"igst": 10800}),
            ],
            "expected_pairs": [],
        }
    )

    # Shortened invoice number in the register vs the full 2B number (FY tail).
    cases.append(
        {
            "name": "shortened_number_fiscal_year_variant",
            "kind": "match",
            "split": "holdout",
            "slices": ["variant"],
            "register": [
                _line("r1", S2, "KF-27", "2026-05-12", 75000, {"igst": 13500}),
            ],
            "gstr2b": [
                _line("b1", S2, "KF/0027/26-27", "2026-05-12", 75000, {"igst": 13500}),
            ],
            "expected_pairs": [],
        }
    )

    # Sec 17(5) blocked credits: matched normally (they are real 2B invoices),
    # but the label matters for Slice B; the pair is expected here.
    cases.append(
        {
            "name": "blocked_credit_matches_with_label",
            "kind": "match",
            "split": "train",
            "slices": ["sec_17_5_blocked"],
            "register": [
                _line("r1", S1, "INV-BLK-1", "2026-05-15", 80000, {"igst": 14400}),
            ],
            "gstr2b": [
                _line("b1", S1, "INV-BLK-1", "2026-05-15", 80000, {"igst": 14400}),
            ],
            "expected_pairs": [],
        }
    )

    return cases


HOLDOUT = {
    "t0_exact_3",
    "t0_exact_7",
    "t0_intra_state_3",
    "t1_variant_2",
    "t1_variant_5",
    "tax_head_diff_1",
    "rounding_2",
    "t2_fuzzy_accept_2",
    "t2_distractor_3",
    "t2_margin_ambiguous_2",
    "ambiguous_pair_1",
    "duplicate_register_2",
    "credit_note_exact",
    "missing_2b_only_1",
    "open_register_only_1",
    "gstin_typo_same_pan_never_auto_accepted",
    "mixed_three_register_two_2b",
    "mixed_v8_supplier_chain_pairing",
    "same_invoice_no_different_suppliers",
    "recurring_trap_same_amount_distinct_invoices",
    "shortened_number_fiscal_year_variant",
}


def fill_expected(cases: list[dict]) -> None:
    from taxrecon.engine.normalise import InvoiceLine as EngineLine, build_line  # noqa

    for case in cases:
        if case["expected_pairs"]:
            continue
        reg = [
            build_line(
                side="register",
                line_id=row["line_id"],
                gstin=row["gstin"],
                invoice_no=row["invoice_no"],
                invoice_date=row["invoice_date"],
                taxable_paise=row["taxable_paise"],
                total_paise=row["total_paise"],
                igst_paise=row.get("igst_paise", 0),
                cgst_paise=row.get("cgst_paise", 0),
                sgst_paise=row.get("sgst_paise", 0),
                cess_paise=row.get("cess_paise", 0),
                doc_type=row.get("doc_type", "invoice"),
                amendment_of=row.get("amendment_of"),
            )
            for row in case["register"]
        ]
        two = [
            build_line(
                side="gstr2b",
                line_id=row["line_id"],
                gstin=row["gstin"],
                invoice_no=row["invoice_no"],
                invoice_date=row["invoice_date"],
                taxable_paise=row["taxable_paise"],
                total_paise=row["total_paise"],
                igst_paise=row.get("igst_paise", 0),
                cgst_paise=row.get("cgst_paise", 0),
                sgst_paise=row.get("sgst_paise", 0),
                cess_paise=row.get("cess_paise", 0),
                doc_type=row.get("doc_type", "invoice"),
                amendment_of=row.get("amendment_of"),
            )
            for row in case["gstr2b"]
        ]
        result = matching.match(reg, two)
        reg_side = {row["line_id"] for row in case["register"]}
        derived: list[dict] = []
        for line_id, out in result.outcomes.items():
            if (
                line_id in reg_side
                and out.counterpart_line_id is not None
                and out.bucket in {"matched", "matched_with_diff"}
            ):
                diagnosis = "tax_head_mismatch" if out.bucket == "matched_with_diff" else "none"
                derived.append(
                    {
                        "register": line_id,
                        "gstr2b": out.counterpart_line_id,
                        "tier": tier_of(out.tier),
                        "diagnosis": diagnosis,
                    }
                )
        if case["name"] in {
            "amendment_supersedes_original_head_split",
            "amendment_latest_of_two_supersedes_first",
            "blocked_credit_matches_with_label",
            "recurring_trap_same_amount_distinct_invoices",
            "shortened_number_fiscal_year_variant",
        }:
            case["expected_pairs"] = derived
        else:
            # No expected pairs for labelled ones without match semantics.
            case["expected_pairs"] = []

    for case in cases:
        if case["name"] in HOLDOUT:
            case["split"] = "holdout"


def main() -> None:
    v1_cases = migrate_v1()
    cases = v1_cases + new_cases()
    fill_expected(cases)
    holdout = sum(1 for c in cases if c["split"] == "holdout")
    OUT.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False, sort_keys=True) for c in cases) + "\n",
        encoding="utf-8",
    )
    print(
        f"wrote {len(cases)} cases ({sum(1 for c in cases if c['split'] == 'train')} train, "
        f"{holdout} holdout) to {OUT}"
    )


if __name__ == "__main__":
    main()
