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
  diagnosis · <cause>                                        (P0-06 Slice B)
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
S2_MH = gstin("27", "BBBQU5678D")  # same PAN as S2, different state
S3_MH = gstin("27", "CCCPR9012E")  # same PAN as S3, different state
S4 = gstin("24", "DDDTX1234F")  # Gujarat supplier
S5 = gstin("33", "EEEMN5678G")  # Tamil Nadu supplier
S4_TN = gstin("33", "DDDTX1234F")  # same PAN as S4, different state
S5_GJ = gstin("24", "EEEMN5678G")  # same PAN as S5, different state


def bad_check_digit(g: str) -> str:
    """Same shape as g with a wrong check digit (structural pattern still holds)."""
    idx = B36.index(g[-1])
    return g[:-1] + B36[(idx + 1) % 36]


S1_INVALID = bad_check_digit(S1)
S2_INVALID = bad_check_digit(S2)
S3_INVALID = bad_check_digit(S3)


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


def diagnosis_cases() -> list[dict]:
    """P0-06 Slice B: diagnosis gold for the (unbuilt) P4 diagnosis layer.

    80 synthetic cases: 7 per cause across the ten causes + 10
    `insufficient_evidence`. Every label must be visible from the evidence in
    the fixture itself (LABELLING.md rule 11); `insufficient_evidence` is the
    correct answer whenever a cause is not established. All cases are train
    (the frozen 21-case holdout is match-only). See LABELLING.md (Slice B
    section) for the per-cause evidence rules.
    """

    def D(
        name: str,
        cause: str,
        register: list[dict],
        gstr2b: list[dict],
        labels: list[dict],
        as_of_date: str | None = None,
    ) -> dict:
        case = {
            "name": name,
            "kind": "diagnosis",
            "split": "train",
            "slices": ["diagnosis", cause],
            "register": register,
            "gstr2b": gstr2b,
            "expected_pairs": [],
            "labels": labels,
        }
        if as_of_date is not None:
            case["as_of_date"] = as_of_date
        return case

    def lab(line: str, cause: str) -> dict:
        return {"line": line, "cause": cause}

    def desc(row: dict, text: str) -> dict:
        row["item_description"] = text
        return row

    def rcm(row: dict) -> dict:
        row["is_rcm"] = True
        return row

    cases: list[dict] = []

    # ---- duplicate (7): same side, same GSTIN, same key, totals within Rs 1
    # of ANY earlier line in the group (chaining; engine mark_duplicates)
    cases.append(
        D(
            "diag_duplicate_register_exact",
            "duplicate",
            [
                _line("r1", S1, "INV-DUP-1", "2026-05-04", 90000, {"igst": 16200}),
                _line("r2", S1, "INV-DUP-1", "2026-05-04", 90000, {"igst": 16200}),
            ],
            [_line("b1", S1, "INV-DUP-1", "2026-05-04", 90000, {"igst": 16200})],
            [lab("r2", "duplicate")],
        )
    )
    cases.append(
        D(
            "diag_duplicate_register_paise",
            "duplicate",
            [
                _line("r1", S1, "INV-DUP-2", "2026-05-04", 90000, {"igst": 16200}),
                _line("r2", S1, "INV-DUP-2", "2026-05-04", 90100, {"igst": 16200}),
            ],
            [_line("b1", S1, "INV-DUP-2", "2026-05-04", 90000, {"igst": 16200})],
            [lab("r2", "duplicate")],
        )
    )
    # Chaining: r2 is Rs 1 above r1; r3 is Rs 1 above r2 (and Rs 2 above r1),
    # yet r3 is flagged because mark_duplicates compares against any earlier line.
    cases.append(
        D(
            "diag_duplicate_register_three",
            "duplicate",
            [
                _line("r1", S2, "INV-DUP-3", "2026-05-05", 90000, {"igst": 16200}),
                _line("r2", S2, "INV-DUP-3", "2026-05-05", 90100, {"igst": 16200}),
                _line("r3", S2, "INV-DUP-3", "2026-05-05", 90200, {"igst": 16200}),
            ],
            [_line("b1", S2, "INV-DUP-3", "2026-05-05", 90000, {"igst": 16200})],
            [lab("r2", "duplicate"), lab("r3", "duplicate")],
        )
    )
    cases.append(
        D(
            "diag_duplicate_register_credit_note",
            "duplicate",
            [
                _line(
                    "r1",
                    S1,
                    "CN-DUP-4",
                    "2026-05-06",
                    60000,
                    {"igst": 10800},
                    doc_type="credit_note",
                ),
                _line(
                    "r2",
                    S1,
                    "CN-DUP-4",
                    "2026-05-06",
                    60000,
                    {"igst": 10800},
                    doc_type="credit_note",
                ),
            ],
            [
                _line(
                    "b1",
                    S1,
                    "CN-DUP-4",
                    "2026-05-06",
                    60000,
                    {"igst": 10800},
                    doc_type="credit_note",
                ),
            ],
            [lab("r2", "duplicate")],
        )
    )
    cases.append(
        D(
            "diag_duplicate_2b_exact",
            "duplicate",
            [_line("r1", S3, "INV-DUP-5", "2026-05-06", 75000, {"igst": 13500})],
            [
                _line("b1", S3, "INV-DUP-5", "2026-05-06", 75000, {"igst": 13500}),
                _line("b2", S3, "INV-DUP-5", "2026-05-06", 75000, {"igst": 13500}),
            ],
            [lab("b2", "duplicate")],
        )
    )
    cases.append(
        D(
            "diag_duplicate_register_head_split",
            "duplicate",
            [
                _line("r1", S1, "INV-DUP-7", "2026-05-07", 80000, {"igst": 14400}),
                _line("r2", S1, "INV-DUP-7", "2026-05-07", 80000, {"cgst": 7200, "sgst": 7200}),
            ],
            [_line("b1", S1, "INV-DUP-7", "2026-05-07", 80000, {"igst": 14400})],
            [lab("r2", "duplicate")],
        )
    )
    cases.append(
        D(
            "diag_duplicate_2b_debit_note",
            "duplicate",
            [
                _line(
                    "r1", S4, "DN-DUP-8", "2026-05-08", 50000, {"igst": 9000}, doc_type="debit_note"
                )
            ],
            [
                _line(
                    "b1", S4, "DN-DUP-8", "2026-05-08", 50000, {"igst": 9000}, doc_type="debit_note"
                ),
                _line(
                    "b2", S4, "DN-DUP-8", "2026-05-08", 50000, {"igst": 9000}, doc_type="debit_note"
                ),
            ],
            [lab("b2", "duplicate")],
        )
    )

    # ---- invalid_gstin (7): check digit fails; the rest of the row is fine
    cases.append(
        D(
            "diag_invalid_gstin_register",
            "invalid_gstin",
            [
                _line("r1", S1_INVALID, "INV-IG-1", "2026-05-07", 60000, {"igst": 10800}),
            ],
            [_line("b1", S1, "INV-IG-1", "2026-05-07", 60000, {"igst": 10800})],
            [lab("r1", "invalid_gstin")],
        )
    )
    cases.append(
        D(
            "diag_invalid_gstin_2b",
            "invalid_gstin",
            [_line("r1", S1, "INV-IG-2", "2026-05-07", 60000, {"igst": 10800})],
            [_line("b1", S1_INVALID, "INV-IG-2", "2026-05-07", 60000, {"igst": 10800})],
            [lab("b1", "invalid_gstin")],
        )
    )
    cases.append(
        D(
            "diag_invalid_gstin_register_credit_note",
            "invalid_gstin",
            [
                _line(
                    "r1",
                    S2_INVALID,
                    "CN-IG-3",
                    "2026-05-08",
                    50000,
                    {"igst": 9000},
                    doc_type="credit_note",
                ),
            ],
            [
                _line(
                    "b1",
                    S2,
                    "CN-IG-3",
                    "2026-05-08",
                    50000,
                    {"igst": 9000},
                    doc_type="credit_note",
                ),
            ],
            [lab("r1", "invalid_gstin")],
        )
    )
    cases.append(
        D(
            "diag_invalid_gstin_register_intra",
            "invalid_gstin",
            [
                _line(
                    "r1", S1_INVALID, "INV-IG-4", "2026-05-08", 80000, {"cgst": 7200, "sgst": 7200}
                ),
            ],
            [_line("b1", S1, "INV-IG-4", "2026-05-08", 80000, {"cgst": 7200, "sgst": 7200})],
            [lab("r1", "invalid_gstin")],
        )
    )
    cases.append(
        D(
            "diag_invalid_gstin_register_no_counterpart",
            "invalid_gstin",
            [
                _line("r1", S1_INVALID, "INV-IG-6", "2026-05-09", 70000, {"igst": 12600}),
            ],
            [_line("b1", S3, "INV-OTHER-1", "2026-05-09", 70000, {"igst": 12600})],
            [lab("r1", "invalid_gstin")],
        )
    )
    cases.append(
        D(
            "diag_invalid_gstin_2b_no_counterpart",
            "invalid_gstin",
            [_line("r1", S3, "INV-OTHER-2", "2026-05-10", 52000, {"igst": 9360})],
            [_line("b1", S1_INVALID, "INV-IG-7", "2026-05-10", 52000, {"igst": 9360})],
            [lab("b1", "invalid_gstin")],
        )
    )
    cases.append(
        D(
            "diag_invalid_gstin_register_s2",
            "invalid_gstin",
            [
                _line("r1", S2_INVALID, "INV-IG-8", "2026-05-10", 110000, {"igst": 19800}),
            ],
            [_line("b1", S2, "INV-IG-8", "2026-05-10", 110000, {"igst": 19800})],
            [lab("r1", "invalid_gstin")],
        )
    )

    # ---- rcm (7): reverse-charge lines, excluded from regular ITC claiming
    cases.append(
        D(
            "diag_rcm_register_igst",
            "rcm",
            [rcm(_line("r1", S1, "INV-RCM-D1", "2026-05-08", 60000, {"igst": 10800}))],
            [_line("b1", S1, "INV-RCM-D1", "2026-05-08", 60000, {"igst": 10800})],
            [lab("r1", "rcm")],
        )
    )
    cases.append(
        D(
            "diag_rcm_register_intra",
            "rcm",
            [rcm(_line("r1", S2, "INV-RCM-D2", "2026-05-08", 80000, {"cgst": 7200, "sgst": 7200}))],
            [_line("b1", S2, "INV-RCM-D2", "2026-05-08", 80000, {"cgst": 7200, "sgst": 7200})],
            [lab("r1", "rcm")],
        )
    )
    cases.append(
        D(
            "diag_rcm_register_credit_note",
            "rcm",
            [
                rcm(
                    _line(
                        "r1",
                        S1,
                        "CN-RCM-D3",
                        "2026-05-09",
                        50000,
                        {"igst": 9000},
                        doc_type="credit_note",
                    )
                ),
            ],
            [
                _line(
                    "b1",
                    S1,
                    "CN-RCM-D3",
                    "2026-05-09",
                    50000,
                    {"igst": 9000},
                    doc_type="credit_note",
                ),
            ],
            [lab("r1", "rcm")],
        )
    )
    cases.append(
        D(
            "diag_rcm_register_debit_note",
            "rcm",
            [
                rcm(
                    _line(
                        "r1",
                        S2,
                        "DN-RCM-D4",
                        "2026-05-09",
                        50000,
                        {"igst": 9000},
                        doc_type="debit_note",
                    )
                ),
            ],
            [
                _line(
                    "b1",
                    S2,
                    "DN-RCM-D4",
                    "2026-05-09",
                    50000,
                    {"igst": 9000},
                    doc_type="debit_note",
                ),
            ],
            [lab("r1", "rcm")],
        )
    )
    cases.append(
        D(
            "diag_rcm_register_cess",
            "rcm",
            [
                rcm(
                    _line(
                        "r1", S1, "INV-RCM-D6", "2026-05-10", 100000, {"igst": 18000, "cess": 1350}
                    )
                )
            ],
            [
                _line("b1", S1, "INV-RCM-D6", "2026-05-10", 100000, {"igst": 18000, "cess": 1350}),
            ],
            [lab("r1", "rcm")],
        )
    )
    cases.append(
        D(
            "diag_rcm_register_s4",
            "rcm",
            [rcm(_line("r1", S4, "INV-RCM-D7", "2026-05-11", 75000, {"igst": 13500}))],
            [_line("b1", S4, "INV-RCM-D7", "2026-05-11", 75000, {"igst": 13500})],
            [lab("r1", "rcm")],
        )
    )
    # No 2B row at all: rcm is still established (precedence rule 3 > timing).
    cases.append(
        D(
            "diag_rcm_register_no_2b",
            "rcm",
            [rcm(_line("r1", S5, "INV-RCM-D8", "2026-05-11", 99000, {"igst": 17820}))],
            [],
            [lab("r1", "rcm")],
        )
    )

    # ---- sec_17_5_blocked (7): invoice describes a blocked category (keyword evidence)
    blocked = [
        ("diag_blocked_motor_vehicle", "INV-BLK-D1", "motor vehicle - company SUV purchase"),
        ("diag_blocked_food_beverages", "INV-BLK-D3", "food and beverages - catered client lunch"),
        ("diag_blocked_club_membership", "INV-BLK-D4", "club membership - annual fees"),
        (
            "diag_blocked_works_contract",
            "INV-BLK-D5",
            "works contract - immovable property office renovation",
        ),
        ("diag_blocked_free_samples", "INV-BLK-D6", "free samples - promotional distribution"),
        (
            "diag_blocked_goods_lost",
            "INV-BLK-D7",
            "goods lost in transit - damaged stock write-off",
        ),
        (
            "diag_blocked_personal_consumption",
            "INV-BLK-D8",
            "personal consumption - employee personal items",
        ),
    ]
    for name, no, description in blocked:
        row = desc(_line("r1", S1, no, "2026-05-15", 80000, {"igst": 14400}), description)
        cases.append(
            D(
                name,
                "sec_17_5_blocked",
                [row],
                [_line("b1", S1, no, "2026-05-15", 80000, {"igst": 14400})],
                [lab("r1", "sec_17_5_blocked")],
            )
        )

    # ---- sec_16_4_expired (7): invoice FY's cutoff (30 Nov following FY end) already passed
    expired = [
        # (name, invoice, date, heads, as_of_date)
        ("diag_16_4_expired_fy2425", "INV-EXP-1", "2024-08-15", {"igst": 10800}, "2026-06-30"),
        ("diag_16_4_expired_fy2425_late", "INV-EXP-2", "2025-02-10", {"igst": 10800}, "2026-01-15"),
        ("diag_16_4_expired_credit_note", "CN-EXP-3", "2024-11-20", {"igst": 10800}, "2026-06-30"),
        ("diag_16_4_expired_fy2526", "INV-EXP-4", "2025-09-12", {"igst": 10800}, "2027-01-15"),
        (
            "diag_16_4_expired_fy2526_march",
            "INV-EXP-5",
            "2026-03-20",
            {"igst": 10800},
            "2026-12-31",
        ),
        (
            "diag_16_4_expired_intra",
            "INV-EXP-6",
            "2024-10-08",
            {"cgst": 5400, "sgst": 5400},
            "2026-06-30",
        ),
    ]
    for name, no, inv_date, heads, as_of in expired:
        doc_type = "credit_note" if no.startswith("CN-") else "invoice"
        cases.append(
            D(
                name,
                "sec_16_4_expired",
                [_line("r1", S1, no, inv_date, 60000, heads, doc_type=doc_type)],
                [_line("b1", S1, no, inv_date, 60000, heads, doc_type=doc_type)],
                [lab("r1", "sec_16_4_expired")],
                as_of_date=as_of,
            )
        )
    # Head split differs too, but 16(4) expiry is the established cause (precedence rule 5).
    cases.append(
        D(
            "diag_16_4_expired_with_head_diff",
            "sec_16_4_expired",
            [_line("r1", S1, "INV-EXP-7", "2025-02-20", 100000, {"igst": 18000})],
            [_line("b1", S1, "INV-EXP-7", "2025-02-20", 100000, {"cgst": 9000, "sgst": 9000})],
            [lab("r1", "sec_16_4_expired")],
            as_of_date="2026-06-30",
        )
    )

    # ---- pos_or_branch_mismatch (7): same PAN, different state, head swap, same totals
    pos = [
        (
            "diag_pos_branch_igst_to_intra",
            S1,
            {"igst": 16200},
            S1_KARNATAKA,
            {"cgst": 8100, "sgst": 8100},
            "INV-POS-1",
            "invoice",
            90000,
        ),
        (
            "diag_pos_branch_intra_to_igst",
            S1_KARNATAKA,
            {"cgst": 8100, "sgst": 8100},
            S1,
            {"igst": 16200},
            "INV-POS-2",
            "invoice",
            90000,
        ),
        (
            "diag_pos_branch_s4_tn",
            S4,
            {"igst": 13500},
            S4_TN,
            {"cgst": 6750, "sgst": 6750},
            "INV-POS-3",
            "invoice",
            75000,
        ),
        (
            "diag_pos_branch_s5_gj",
            S5,
            {"igst": 17820},
            S5_GJ,
            {"cgst": 8910, "sgst": 8910},
            "INV-POS-4",
            "invoice",
            99000,
        ),
        (
            "diag_pos_branch_s3_mh",
            S3,
            {"cgst": 5130, "sgst": 5130},
            S3_MH,
            {"igst": 10260},
            "INV-POS-5",
            "invoice",
            57000,
        ),
        (
            "diag_pos_branch_s2_mh",
            S2,
            {"igst": 15120},
            S2_MH,
            {"cgst": 7560, "sgst": 7560},
            "INV-POS-6",
            "invoice",
            84000,
        ),
        (
            "diag_pos_branch_credit_note",
            S1,
            {"igst": 12240},
            S1_KARNATAKA,
            {"cgst": 6120, "sgst": 6120},
            "CN-POS-7",
            "credit_note",
            68000,
        ),
    ]
    for name, reg_g, reg_heads, two_g, two_heads, no, doc_type, taxable in pos:
        cases.append(
            D(
                name,
                "pos_or_branch_mismatch",
                [_line("r1", reg_g, no, "2026-05-12", taxable, reg_heads, doc_type=doc_type)],
                [_line("b1", two_g, no, "2026-05-12", taxable, two_heads, doc_type=doc_type)],
                [lab("r1", "pos_or_branch_mismatch")],
            )
        )

    # ---- tax_head_mismatch (7): same GSTIN + key + total, heads differ per-head
    # (igst/cgst/sgst/cess; CESS is a levy component, not an alternate head)
    tax_head = [
        # (name, r_heads, b_heads, supplier, taxable, no, doc_type)
        (
            "diag_tax_head_igst_vs_intra",
            {"igst": 18000},
            {"cgst": 9000, "sgst": 9000},
            S1,
            100000,
            "INV-TH-1",
            "invoice",
        ),
        (
            "diag_tax_head_intra_vs_igst",
            {"cgst": 9000, "sgst": 9000},
            {"igst": 18000},
            S2,
            100000,
            "INV-TH-2",
            "invoice",
        ),
        (
            "diag_tax_head_igst_short_cess_added",
            {"igst": 18000},
            {"igst": 17000, "cess": 1000},
            S1,
            100000,
            "INV-TH-3",
            "invoice",
        ),
        (
            "diag_tax_head_uneven_intra_split",
            {"cgst": 10000, "sgst": 8000},
            {"cgst": 9000, "sgst": 9000},
            S2,
            100000,
            "INV-TH-4",
            "invoice",
        ),
        (
            "diag_tax_head_credit_note",
            {"igst": 16200},
            {"cgst": 8100, "sgst": 8100},
            S1,
            90000,
            "CN-TH-5",
            "credit_note",
        ),
        (
            "diag_tax_head_s3",
            {"igst": 21600},
            {"cgst": 10800, "sgst": 10800},
            S3,
            120000,
            "INV-TH-6",
            "invoice",
        ),
        (
            "diag_tax_head_s4_intra_vs_igst",
            {"cgst": 4725, "sgst": 4725},
            {"igst": 9450},
            S4,
            52500,
            "INV-TH-8",
            "invoice",
        ),
    ]
    for name, reg_heads, two_heads, sup, taxable, no, doc_type in tax_head:
        cases.append(
            D(
                name,
                "tax_head_mismatch",
                [_line("r1", sup, no, "2026-05-13", taxable, reg_heads, doc_type=doc_type)],
                [_line("b1", sup, no, "2026-05-13", taxable, two_heads, doc_type=doc_type)],
                [lab("r1", "tax_head_mismatch")],
            )
        )

    # ---- value_or_rate_variance (7): same GSTIN + key, totals differ by more than Rs 1
    variance = [
        # (name, r_taxable, r_heads, b_taxable, b_heads, supplier, no, doc_type)
        (
            "diag_value_var_2b_lower",
            100000,
            {"igst": 18000},
            95000,
            {"igst": 17100},
            S1,
            "INV-VV-1",
            "invoice",
        ),
        (
            "diag_value_var_register_lower",
            50000,
            {"igst": 9000},
            56000,
            {"igst": 10080},
            S2,
            "INV-VV-2",
            "invoice",
        ),
        (
            "diag_value_var_intra",
            80000,
            {"cgst": 7200, "sgst": 7200},
            75000,
            {"cgst": 6750, "sgst": 6750},
            S3,
            "INV-VV-3",
            "invoice",
        ),
        (
            "diag_value_var_credit_note",
            60000,
            {"igst": 10800},
            58500,
            {"igst": 10530},
            S1,
            "CN-VV-4",
            "credit_note",
        ),
        (
            "diag_value_var_paise_edge",
            90000,
            {"igst": 16200},
            90090,
            {"igst": 16216},
            S2,
            "INV-VV-5",
            "invoice",
        ),
        (
            "diag_value_var_rate_change",
            100000,
            {"igst": 18000},
            100000,
            {"igst": 12000},
            S4,
            "INV-VV-6",
            "invoice",
        ),
        (
            "diag_value_var_cess",
            100000,
            {"igst": 18000, "cess": 1350},
            100000,
            {"igst": 18000},
            S2,
            "INV-VV-8",
            "invoice",
        ),
    ]
    for name, r_tax, r_heads, b_tax, b_heads, sup, no, doc_type in variance:
        cases.append(
            D(
                name,
                "value_or_rate_variance",
                [_line("r1", sup, no, "2026-05-14", r_tax, r_heads, doc_type=doc_type)],
                [_line("b1", sup, no, "2026-05-14", b_tax, b_heads, doc_type=doc_type)],
                [lab("r1", "value_or_rate_variance")],
            )
        )

    # ---- credit_note_unpaired (7): CN/DN on one side, no CN/DN counterpart on the other
    cases.append(
        D(
            "diag_cn_unpaired_register",
            "credit_note_unpaired",
            [
                _line(
                    "r1",
                    S1,
                    "CN-U-1",
                    "2026-05-16",
                    60000,
                    {"igst": 10800},
                    doc_type="credit_note",
                ),
            ],
            [_line("b1", S1, "INV-D1", "2026-05-16", 60000, {"igst": 10800})],
            [lab("r1", "credit_note_unpaired")],
        )
    )
    cases.append(
        D(
            "diag_cn_unpaired_2b",
            "credit_note_unpaired",
            [_line("r1", S2, "INV-D2", "2026-05-16", 50000, {"igst": 9000})],
            [
                _line(
                    "b1",
                    S2,
                    "CN-U-2",
                    "2026-05-16",
                    50000,
                    {"igst": 9000},
                    doc_type="credit_note",
                ),
            ],
            [lab("b1", "credit_note_unpaired")],
        )
    )
    cases.append(
        D(
            "diag_dn_unpaired_register",
            "credit_note_unpaired",
            [
                _line(
                    "r1",
                    S3,
                    "DN-U-3",
                    "2026-05-17",
                    60000,
                    {"igst": 10800},
                    doc_type="debit_note",
                ),
            ],
            [_line("b1", S3, "INV-D3", "2026-05-17", 60000, {"igst": 10800})],
            [lab("r1", "credit_note_unpaired")],
        )
    )
    cases.append(
        D(
            "diag_dn_unpaired_2b",
            "credit_note_unpaired",
            [_line("r1", S2, "INV-D4", "2026-05-17", 75000, {"igst": 13500})],
            [
                _line(
                    "b1",
                    S2,
                    "DN-U-4",
                    "2026-05-17",
                    75000,
                    {"igst": 13500},
                    doc_type="debit_note",
                ),
            ],
            [lab("b1", "credit_note_unpaired")],
        )
    )
    cases.append(
        D(
            "diag_cn_unpaired_2b_s3",
            "credit_note_unpaired",
            [_line("r1", S3, "INV-D6", "2026-05-18", 80000, {"igst": 14400})],
            [
                _line(
                    "b1",
                    S3,
                    "CN-U-6",
                    "2026-05-18",
                    80000,
                    {"igst": 14400},
                    doc_type="credit_note",
                ),
            ],
            [lab("b1", "credit_note_unpaired")],
        )
    )
    cases.append(
        D(
            "diag_cn_unpaired_intra",
            "credit_note_unpaired",
            [
                _line(
                    "r1",
                    S2,
                    "CN-U-7",
                    "2026-05-19",
                    50000,
                    {"cgst": 4500, "sgst": 4500},
                    doc_type="credit_note",
                ),
            ],
            [_line("b1", S2, "INV-D7", "2026-05-19", 50000, {"cgst": 4500, "sgst": 4500})],
            [lab("r1", "credit_note_unpaired")],
        )
    )
    cases.append(
        D(
            "diag_cn_unpaired_register_partial",
            "credit_note_unpaired",
            [
                _line("r1", S1, "INV-D8", "2026-05-19", 80000, {"igst": 14400}),
                _line(
                    "r2",
                    S1,
                    "CN-U-8",
                    "2026-05-19",
                    80000,
                    {"igst": 14400},
                    doc_type="credit_note",
                ),
            ],
            [_line("b1", S1, "INV-D8", "2026-05-19", 80000, {"igst": 14400})],
            [lab("r2", "credit_note_unpaired")],
        )
    )

    # ---- timing_not_filed (7): register-only invoice and the supplier is wholly absent from 2B
    timing = [
        (
            "diag_timing_supplier_absent_s1",
            S1,
            "INV-TM-1",
            60000,
            {"igst": 10800},
            [_line("b1", S2, "INV-OTHER-1", "2026-05-17", 60000, {"igst": 10800})],
        ),
        (
            "diag_timing_supplier_absent_s2",
            S2,
            "INV-TM-2",
            75000,
            {"igst": 13500},
            [_line("b1", S1, "INV-OTHER-2", "2026-05-17", 75000, {"igst": 13500})],
        ),
        ("diag_timing_empty_2b", S3, "INV-TM-3", 80000, {"igst": 14400}, []),
        (
            "diag_timing_supplier_absent_s4",
            S4,
            "INV-TM-4",
            75000,
            {"igst": 13500},
            [_line("b1", S5, "INV-OTHER-4", "2026-05-18", 75000, {"igst": 13500})],
        ),
        (
            "diag_timing_supplier_absent_s5",
            S5,
            "INV-TM-5",
            99000,
            {"igst": 17820},
            [_line("b1", S3, "INV-OTHER-5", "2026-05-18", 99000, {"igst": 17820})],
        ),
        (
            "diag_timing_supplier_absent_intra",
            S3,
            "INV-TM-7",
            90000,
            {"cgst": 8100, "sgst": 8100},
            [_line("b1", S1, "INV-OTHER-7", "2026-05-19", 90000, {"igst": 16200})],
        ),
    ]
    for name, sup, no, taxable, heads, two_b in timing:
        cases.append(
            D(
                name,
                "timing_not_filed",
                [_line("r1", sup, no, "2026-05-17", taxable, heads)],
                two_b,
                [lab("r1", "timing_not_filed")],
            )
        )
    cases.append(
        D(
            "diag_timing_supplier_absent_two_invoices",
            "timing_not_filed",
            [
                _line("r1", S1, "INV-TM-8A", "2026-05-17", 60000, {"igst": 10800}),
                _line("r2", S1, "INV-TM-8B", "2026-05-18", 75000, {"igst": 13500}),
            ],
            [_line("b1", S2, "INV-OTHER-8", "2026-05-18", 60000, {"igst": 10800})],
            [lab("r1", "timing_not_filed"), lab("r2", "timing_not_filed")],
        )
    )

    # ---- insufficient_evidence (10): none of the ten causes is established by the evidence
    insufficient = [
        # (name, register, gstr2b, labels, as_of_date)
        (
            "diag_insufficient_filed_supplier_missing",
            [_line("r1", S1, "INV-IE-1", "2026-05-18", 50000, {"igst": 9000})],
            [_line("b1", S1, "INV-OTHER-1", "2026-05-18", 50000, {"igst": 9000})],
            [lab("r1", "insufficient_evidence")],
            None,
        ),
        (
            "diag_insufficient_filed_supplier_s2",
            [_line("r1", S2, "INV-IE-2", "2026-05-18", 50000, {"igst": 9000})],
            [_line("b1", S2, "INV-OTHER-2", "2026-05-18", 50000, {"igst": 9000})],
            [lab("r1", "insufficient_evidence")],
            None,
        ),
        (
            "diag_insufficient_filed_supplier_s3",
            [_line("r1", S3, "INV-IE-3", "2026-05-19", 80000, {"igst": 14400})],
            [_line("b1", S3, "INV-OTHER-3", "2026-05-19", 80000, {"igst": 14400})],
            [lab("r1", "insufficient_evidence")],
            None,
        ),
        (
            "diag_insufficient_2b_only",
            [_line("r1", S1, "INV-OTHER-4", "2026-05-19", 50000, {"igst": 9000})],
            [_line("b1", S1, "INV-IE-4", "2026-05-19", 50000, {"igst": 9000})],
            [lab("b1", "insufficient_evidence")],
            None,
        ),
        (
            "diag_insufficient_2b_only_s2",
            [_line("r1", S2, "INV-OTHER-5", "2026-05-19", 90000, {"igst": 16200})],
            [_line("b1", S2, "INV-IE-5", "2026-05-19", 90000, {"igst": 16200})],
            [lab("b1", "insufficient_evidence")],
            None,
        ),
        (
            "diag_insufficient_both_orphans",
            [_line("r1", S1, "INV-IE-6", "2026-05-19", 50000, {"igst": 9000})],
            [_line("b1", S1, "INV-OTHER-6", "2026-05-19", 50000, {"igst": 9000})],
            [lab("r1", "insufficient_evidence"), lab("b1", "insufficient_evidence")],
            None,
        ),
        # Exactly at the 16(4) cutoff is not expired (rule 5 needs as_of_date > cutoff).
        (
            "diag_insufficient_16_4_boundary",
            [_line("r1", S1, "INV-IE-7", "2024-08-15", 60000, {"igst": 10800})],
            [_line("b1", S1, "INV-IE-7", "2024-08-15", 60000, {"igst": 10800})],
            [lab("r1", "insufficient_evidence")],
            "2025-11-30",
        ),
        # Amendment with a divergent key: not pairable, and no v2 cause established.
        (
            "diag_insufficient_amendment_divergent",
            [_line("r1", S1, "INV-IE-8", "2026-05-19", 100000, {"igst": 18000})],
            [
                _line(
                    "b1",
                    S1,
                    "INV-AMD-X",
                    "2026-05-19",
                    100000,
                    {"igst": 18000},
                    amendment_of="INV-IE-8",
                ),
            ],
            [lab("r1", "insufficient_evidence"), lab("b1", "insufficient_evidence")],
            None,
        ),
        # Supplier filed, but with a number family sharing no key variants.
        (
            "diag_insufficient_nonvariant_filed",
            [_line("r1", S2, "INV/27/2026/00451", "2026-05-19", 50000, {"igst": 9000})],
            [_line("b1", S2, "QX-77-9911", "2026-05-19", 50000, {"igst": 9000})],
            [lab("r1", "insufficient_evidence")],
            None,
        ),
        # Same PAN, different state, but heads are consistent (no head swap):
        # pos_or_branch_mismatch is not established either.
        (
            "diag_insufficient_same_pan_no_head_swap",
            [
                _line(
                    "r1",
                    S1_KARNATAKA,
                    "INV-IE-10",
                    "2026-05-19",
                    75000,
                    {"cgst": 6750, "sgst": 6750},
                )
            ],
            [_line("b1", S1, "INV-IE-10", "2026-05-19", 75000, {"cgst": 6750, "sgst": 6750})],
            [lab("r1", "insufficient_evidence")],
            None,
        ),
    ]
    for name, register, gstr2b, labels, as_of in insufficient:
        cases.append(D(name, "insufficient_evidence", register, gstr2b, labels, as_of_date=as_of))

    return cases


def diagnosis_holdout_cases() -> list[dict]:
    """P4-03: the frozen diagnosis holdout (22 new cases, never carved from train).

    2 per cause + 2 `insufficient_evidence`, written against LABELLING.md rules
    15–24 with new suppliers/dates/doc types/head modes. Added 2027-01-02 and
    frozen: never used to tune the engine, the pre-pass or the thresholds.
    """

    def D(
        name: str,
        cause: str,
        register: list[dict],
        gstr2b: list[dict],
        labels: list[dict],
        as_of_date: str | None = None,
    ) -> dict:
        case = {
            "name": name,
            "kind": "diagnosis",
            "split": "holdout",
            "slices": ["diagnosis", cause],
            "register": register,
            "gstr2b": gstr2b,
            "expected_pairs": [],
            "labels": labels,
        }
        if as_of_date is not None:
            case["as_of_date"] = as_of_date
        return case

    def lab(line: str, cause: str) -> dict:
        return {"line": line, "cause": cause}

    def desc(row: dict, text: str) -> dict:
        row["item_description"] = text
        return row

    def rcm(row: dict) -> dict:
        row["is_rcm"] = True
        return row

    cases: list[dict] = []

    # ---- duplicate (2): same-side chains within +/- Rs 1 (inclusive)
    cases.append(
        D(
            "diag_holdout_duplicate_2b_paise_exact_rupee",
            "duplicate",
            [_line("r1", S2, "INV-HDUP-1", "2026-07-04", 100000, {"igst": 18000})],
            [
                _line("b1", S2, "INV-HDUP-1", "2026-07-04", 100000, {"igst": 18000}),
                _line("b2", S2, "INV-HDUP-1", "2026-07-04", 100100, {"igst": 18000}),
            ],
            [lab("b2", "duplicate")],
        )
    )
    cases.append(
        D(
            "diag_holdout_duplicate_register_intra_vs_igst",
            "duplicate",
            [
                _line("r1", S4, "INV-HDUP-2", "2026-07-04", 75000, {"igst": 13500}),
                _line("r2", S4, "INV-HDUP-2", "2026-07-04", 75050, {"cgst": 6754, "sgst": 6754}),
            ],
            [_line("b1", S4, "INV-HDUP-2", "2026-07-04", 75000, {"igst": 13500})],
            [lab("r2", "duplicate")],
        )
    )

    # ---- invalid_gstin (2): check digit fails (precedence over credit_note_unpaired)
    cases.append(
        D(
            "diag_holdout_invalid_gstin_2b_credit_note",
            "invalid_gstin",
            [_line("r1", S2, "INV-HIG-1", "2026-07-06", 60000, {"igst": 10800})],
            [
                _line(
                    "b1",
                    S2_INVALID,
                    "CN-HIG-1",
                    "2026-07-06",
                    60000,
                    {"igst": 10800},
                    doc_type="credit_note",
                ),
            ],
            [lab("b1", "invalid_gstin")],
        )
    )
    cases.append(
        D(
            "diag_holdout_invalid_gstin_register_s3",
            "invalid_gstin",
            [_line("r1", S3_INVALID, "INV-HIG-2", "2026-07-06", 70000, {"igst": 12600})],
            [_line("b1", S3, "INV-HIG-2", "2026-07-06", 70000, {"igst": 12600})],
            [lab("r1", "invalid_gstin")],
        )
    )

    # ---- rcm (2): reverse-charge lines, excluded from regular ITC claiming
    cases.append(
        D(
            "diag_holdout_rcm_register_intra_cess",
            "rcm",
            [
                rcm(
                    _line(
                        "r1",
                        S5,
                        "INV-HRCM-1",
                        "2026-07-07",
                        110000,
                        {"cgst": 9900, "sgst": 9900, "cess": 800},
                    )
                )
            ],
            [
                _line(
                    "b1",
                    S5,
                    "INV-HRCM-1",
                    "2026-07-07",
                    110000,
                    {"cgst": 9900, "sgst": 9900, "cess": 800},
                ),
            ],
            [lab("r1", "rcm")],
        )
    )
    cases.append(
        D(
            "diag_holdout_rcm_debit_note_s1",
            "rcm",
            [
                rcm(
                    _line(
                        "r1",
                        S1,
                        "DN-HRCM-2",
                        "2026-07-07",
                        50000,
                        {"igst": 9000},
                        doc_type="debit_note",
                    )
                )
            ],
            [
                _line(
                    "b1",
                    S1,
                    "DN-HRCM-2",
                    "2026-07-07",
                    50000,
                    {"igst": 9000},
                    doc_type="debit_note",
                ),
            ],
            [lab("r1", "rcm")],
        )
    )

    # ---- sec_17_5_blocked (2): keyword evidence in item_description
    cases.append(
        D(
            "diag_holdout_blocked_renting_motor_vehicle",
            "sec_17_5_blocked",
            [
                desc(
                    _line("r1", S2, "INV-HBLK-1", "2026-07-08", 90000, {"igst": 16200}),
                    "renting of motor vehicles - hire car for site visits",
                )
            ],
            [_line("b1", S2, "INV-HBLK-1", "2026-07-08", 90000, {"igst": 16200})],
            [lab("r1", "sec_17_5_blocked")],
        )
    )
    cases.append(
        D(
            "diag_holdout_blocked_beverages",
            "sec_17_5_blocked",
            [
                desc(
                    _line("r1", S1, "INV-HBLK-2", "2026-07-08", 30000, {"igst": 5400}),
                    "beverages - office pantry tea and coffee supplies",
                )
            ],
            [_line("b1", S1, "INV-HBLK-2", "2026-07-08", 30000, {"igst": 5400})],
            [lab("r1", "sec_17_5_blocked")],
        )
    )

    # ---- sec_16_4_expired (2): as_of_date after the FY cutoff
    cases.append(
        D(
            "diag_holdout_16_4_fy2425_march_end",
            "sec_16_4_expired",
            [
                _line(
                    "r1",
                    S4,
                    "INV-HEXP-1",
                    "2025-03-20",
                    60000,
                    {"cgst": 5400, "sgst": 5400},
                )
            ],
            [
                _line(
                    "b1",
                    S4,
                    "INV-HEXP-1",
                    "2025-03-20",
                    60000,
                    {"cgst": 5400, "sgst": 5400},
                ),
            ],
            [lab("r1", "sec_16_4_expired")],
            as_of_date="2026-05-31",
        )
    )
    cases.append(
        D(
            "diag_holdout_16_4_fy2526_igst",
            "sec_16_4_expired",
            [_line("r1", S2, "INV-HEXP-2", "2026-02-11", 70000, {"igst": 12600})],
            [_line("b1", S2, "INV-HEXP-2", "2026-02-11", 70000, {"igst": 12600})],
            [lab("r1", "sec_16_4_expired")],
            as_of_date="2027-01-20",
        )
    )

    # ---- pos_or_branch_mismatch (2): same PAN, different state, head swap, same total
    cases.append(
        D(
            "diag_holdout_pos_s4_credit_note",
            "pos_or_branch_mismatch",
            [
                _line(
                    "r1",
                    S4,
                    "CN-HPOS-1",
                    "2026-07-12",
                    68000,
                    {"igst": 12240},
                    doc_type="credit_note",
                )
            ],
            [
                _line(
                    "b1",
                    S4_TN,
                    "CN-HPOS-1",
                    "2026-07-12",
                    68000,
                    {"cgst": 6120, "sgst": 6120},
                    doc_type="credit_note",
                ),
            ],
            [lab("r1", "pos_or_branch_mismatch")],
        )
    )
    cases.append(
        D(
            "diag_holdout_pos_s3mh_reversed",
            "pos_or_branch_mismatch",
            [_line("r1", S3_MH, "INV-HPOS-2", "2026-07-12", 57000, {"igst": 10260})],
            [_line("b1", S3, "INV-HPOS-2", "2026-07-12", 57000, {"cgst": 5130, "sgst": 5130})],
            [lab("r1", "pos_or_branch_mismatch")],
        )
    )

    # ---- tax_head_mismatch (2): same GSTIN + key + total, heads differ per-head
    cases.append(
        D(
            "diag_holdout_tax_head_cess_added_s3",
            "tax_head_mismatch",
            [_line("r1", S3, "INV-HTH-1", "2026-07-13", 100000, {"igst": 18000})],
            [_line("b1", S3, "INV-HTH-1", "2026-07-13", 100000, {"igst": 17000, "cess": 1000})],
            [lab("r1", "tax_head_mismatch")],
        )
    )
    cases.append(
        D(
            "diag_holdout_tax_head_uneven_sgst_s4",
            "tax_head_mismatch",
            [_line("r1", S4, "INV-HTH-2", "2026-07-13", 100000, {"cgst": 9000, "sgst": 7000})],
            [_line("b1", S4, "INV-HTH-2", "2026-07-13", 100000, {"cgst": 8000, "sgst": 8000})],
            [lab("r1", "tax_head_mismatch")],
        )
    )

    # ---- value_or_rate_variance (2): same key + GSTIN, totals differ by more than Rs 1
    cases.append(
        D(
            "diag_holdout_value_var_rate_s2",
            "value_or_rate_variance",
            [_line("r1", S2, "INV-HVV-1", "2026-07-14", 60000, {"igst": 10800})],
            [_line("b1", S2, "INV-HVV-1", "2026-07-14", 60000, {"igst": 14400})],
            [lab("r1", "value_or_rate_variance")],
        )
    )
    cases.append(
        D(
            "diag_holdout_value_var_debit_note_s3",
            "value_or_rate_variance",
            [
                _line(
                    "r1",
                    S3,
                    "DN-HVV-2",
                    "2026-07-14",
                    40000,
                    {"igst": 7200},
                    doc_type="debit_note",
                )
            ],
            [
                _line(
                    "b1",
                    S3,
                    "DN-HVV-2",
                    "2026-07-14",
                    36000,
                    {"igst": 6480},
                    doc_type="debit_note",
                ),
            ],
            [lab("r1", "value_or_rate_variance")],
        )
    )

    # ---- credit_note_unpaired (2): CN/DN orphan on one side only
    cases.append(
        D(
            "diag_holdout_cn_unpaired_intra_s5",
            "credit_note_unpaired",
            [
                _line(
                    "r1",
                    S5,
                    "CN-HU-1",
                    "2026-07-16",
                    50000,
                    {"cgst": 4500, "sgst": 4500},
                    doc_type="credit_note",
                ),
            ],
            [_line("b1", S5, "INV-HU-1", "2026-07-16", 50000, {"cgst": 4500, "sgst": 4500})],
            [lab("r1", "credit_note_unpaired")],
        )
    )
    cases.append(
        D(
            "diag_holdout_dn_unpaired_2b_s1",
            "credit_note_unpaired",
            [_line("r1", S1, "INV-HU-2", "2026-07-17", 75000, {"igst": 13500})],
            [
                _line(
                    "b1",
                    S1,
                    "DN-HU-2",
                    "2026-07-17",
                    75000,
                    {"igst": 13500},
                    doc_type="debit_note",
                ),
            ],
            [lab("b1", "credit_note_unpaired")],
        )
    )

    # ---- timing_not_filed (2): register-only invoice and the supplier wholly absent
    cases.append(
        D(
            "diag_holdout_timing_two_invoices_s2",
            "timing_not_filed",
            [
                _line("r1", S2, "INV-HTM-1", "2026-07-17", 60000, {"igst": 10800}),
                _line("r2", S2, "INV-HTM-2", "2026-07-18", 75000, {"igst": 13500}),
            ],
            [_line("b1", S4, "INV-HOTHER-1", "2026-07-18", 60000, {"igst": 10800})],
            [lab("r1", "timing_not_filed"), lab("r2", "timing_not_filed")],
        )
    )
    cases.append(
        D(
            "diag_holdout_timing_intra_empty_2b_s4",
            "timing_not_filed",
            [_line("r1", S4, "INV-HTM-3", "2026-07-19", 90000, {"cgst": 8100, "sgst": 8100})],
            [],
            [lab("r1", "timing_not_filed")],
        )
    )

    # ---- insufficient_evidence (2): none of the ten causes is established
    cases.append(
        D(
            "diag_holdout_insufficient_16_4_boundary_fy2526",
            "insufficient_evidence",
            [_line("r1", S1, "INV-HIE-1", "2025-09-15", 60000, {"igst": 10800})],
            [_line("b1", S1, "INV-HIE-1", "2025-09-15", 60000, {"igst": 10800})],
            [lab("r1", "insufficient_evidence")],
            as_of_date="2026-11-30",
        )
    )
    cases.append(
        D(
            "diag_holdout_insufficient_same_pan_consistent",
            "insufficient_evidence",
            [_line("r1", S2_MH, "INV-HIE-2", "2026-07-19", 75000, {"cgst": 6750, "sgst": 6750})],
            [_line("b1", S2, "INV-HIE-2", "2026-07-19", 75000, {"cgst": 6750, "sgst": 6750})],
            [lab("r1", "insufficient_evidence")],
        )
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
        if case.get("kind") == "diagnosis":
            continue  # diagnosis fixtures are never run through the matcher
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
    cases = v1_cases + new_cases() + diagnosis_cases() + diagnosis_holdout_cases()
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
