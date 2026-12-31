"""Generate gold-v1.jsonl: gold-v0's 50 cases plus 106 new ones (plan 05 P1-09).

Run from the repo root:  python evals/gold_set/make_gold_v1.py
Deterministic (fixed seed); safe to re-run, output is byte-stable. The v0
cases pass through unchanged; new case names carry suffix families.
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
V0 = HERE / "gold-v0.jsonl"
OUT = HERE / "gold-v1.jsonl"

B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin(state: str, pan: str) -> str:
    g14 = f"{state}{pan}1Z"
    total = sum(B36.index(c) * (1 if i % 2 == 0 else 2) for i, c in enumerate(g14))
    return g14 + B36[(36 - total % 36) % 36]


S1 = gstin("27", "AAAPZ1234C")  # Maharashtra supplier
S2 = gstin("29", "BBBQU5678D")  # Karnataka supplier
S3 = gstin("07", "CCCPR9012E")  # Delhi supplier
S4 = gstin("24", "DDDCV1234F")  # Gujarat supplier
S5 = gstin("33", "EEEFR5678G")  # Tamil Nadu supplier
TYPO_S1 = gstin("27", "AAAPZ1234C")[:-1] + ("W" if gstin("27", "AAAPZ1234C")[-1] != "W" else "V")
TYPO_S2 = gstin("29", "BBBQU5678D")[:-1] + ("Q" if gstin("29", "BBBQU5678D")[-1] != "Q" else "P")
ALL_SUPPLIERS = [S1, S2, S3, S4, S5]


def row(
    line_id: str,
    g: str,
    no: str,
    date: str,
    taxable: int,
    *,
    igst: int = 0,
    cgst: int = 0,
    sgst: int = 0,
    cess: int = 0,
    doc_type: str = "invoice",
    amendment_of: str | None = None,
) -> dict:
    out = {
        "line_id": line_id,
        "gstin": g,
        "invoice_no": no,
        "invoice_date": date,
        "taxable_paise": taxable,
        "total_paise": taxable + igst + cgst + sgst + cess,
        "doc_type": doc_type,
    }
    if igst:
        out["igst_paise"] = igst
    if cgst:
        out["cgst_paise"] = cgst
    if sgst:
        out["sgst_paise"] = sgst
    if cess:
        out["cess_paise"] = cess
    if amendment_of is not None:
        out["amendment_of"] = amendment_of
    return out


def case(
    name: str, register: list[dict], gstr2b: list[dict], expected: list[tuple[str, str]]
) -> dict:
    return {
        "name": name,
        "register": register,
        "gstr2b": gstr2b,
        "expected_pairs": [{"register": r, "gstr2b": b} for r, b in expected],
    }


def igst_amount(taxable: int) -> int:
    return round(taxable * 0.18)


def new_cases() -> list[dict]:
    cases: list[dict] = []

    # A. 18 exact T0 matches across five suppliers, both taxation modes
    for i in range(18):
        n = i + 1
        g = ALL_SUPPLIERS[i % 5]
        date = f"2026-{(i % 6) + 4:02d}-{(i * 7) % 27 + 1:02d}"
        t = (1500 + 211 * i) * 100
        heads_a = igst_amount(t)
        heads_2b = heads_a
        if i % 2:  # intra-state: CGST + SGST both sides
            cgst, sgst = heads_a // 2, heads_a - heads_a // 2
            reg = [row("r1", g, f"T0X-{n:03d}", date, t, cgst=cgst, sgst=sgst)]
            two = [row("b1", g, f"T0X-{n:03d}", date, t, cgst=cgst, sgst=sgst)]
        else:
            reg = [row("r1", g, f"T0X-{n:03d}", date, t, igst=heads_a)]
            two = [row("b1", g, f"T0X-{n:03d}", date, t, igst=heads_2b)]
        cases.append(case(f"t0_exact_variant_{n}", reg, two, [("r1", "b1")]))

    # B. 12 intra-state matches with CGST+SGST split heads
    for i in range(12):
        g = ALL_SUPPLIERS[i % 4]
        t = (3000 + 173 * i) * 100
        heads = igst_amount(t)
        cgst, sgst = heads // 2, heads - heads // 2
        date = f"2026-{(i % 6) + 4:02d}-11"
        reg = [row("r1", g, f"INTRA-{i + 1}", date, t, cgst=cgst, sgst=sgst)]
        two = [row("b1", g, f"INTRA-{i + 1}", date, t, cgst=cgst, sgst=sgst)]
        cases.append(case(f"t0_intra_state_{i + 1}", reg, two, [("r1", "b1")]))

    # C. 12 new variant shapes (all expected to pair)
    variant_pairs = [
        ("GRN/51", "51/GRN"),
        ("PO-52/26", "PO-26-52"),
        ("VCH/0053/2627", "53-VCH"),
        ("DN/54", "54/DN"),
        ("MTD-55", "55-MTD"),
        ("BILL.77", "BILL/77"),
        ("TRV-78", "78/TRV"),
        ("CNV-79/A", "A-CNV-79"),
        ("SL/80", "80/SL"),
        ("EXP-81", "81-EXP"),
        ("STQ/82/2627", "82-STQ"),
        ("JV/83", "JV-83"),
    ]
    for i, (a, b) in enumerate(variant_pairs):
        g = ALL_SUPPLIERS[i % 5]
        t = (4000 + 311 * i) * 100
        reg = [row("r1", g, a, "2026-05-02", t, igst=igst_amount(t))]
        two = [row("b1", g, b, "2026-05-02", t, igst=igst_amount(t))]
        cases.append(case(f"t1_variant_more_{i + 1}", reg, two, [("r1", "b1")]))

    # D. 8 tax-head splits (matched_with_diff): IGST vs CGST+SGST, both directions
    head_splits = [
        ("THX-0", 100000, 118000, {"igst_paise": 18000}, {"cgst_paise": 9000, "sgst_paise": 9000}),
        (
            "THX-1",
            200000,
            236000,
            {"cgst_paise": 18000, "sgst_paise": 18000},
            {"igst_paise": 36000},
        ),
        (
            "THX-2",
            300000,
            357000,
            {"igst_paise": 54000},
            {"cgst_paise": 27000, "sgst_paise": 27000},
        ),
        (
            "THX-3",
            400000,
            472000,
            {"cgst_paise": 36000, "sgst_paise": 36000},
            {"igst_paise": 72000},
        ),
        (
            "THX-4",
            150000,
            177000,
            {"igst_paise": 27000},
            {"cgst_paise": 13500, "sgst_paise": 13500},
        ),
        (
            "THX-5",
            250000,
            295000,
            {"cgst_paise": 22500, "sgst_paise": 22500},
            {"igst_paise": 45000},
        ),
        (
            "THX-6",
            350000,
            413000,
            {"igst_paise": 63000},
            {"cgst_paise": 31500, "sgst_paise": 31500},
        ),
        (
            "THX-7",
            500000,
            590000,
            {"cgst_paise": 45000, "sgst_paise": 45000},
            {"igst_paise": 90000},
        ),
    ]
    for i, (no, taxable, total, heads_r, heads_b) in enumerate(head_splits):
        g = ALL_SUPPLIERS[i % 5]
        reg = [
            dict(
                line_id="r1",
                gstin=g,
                invoice_no=no,
                invoice_date="2026-06-01",
                taxable_paise=taxable,
                total_paise=total,
                doc_type="invoice",
                **heads_r,
            )
        ]
        two = [
            dict(
                line_id="b1",
                gstin=g,
                invoice_no=no,
                invoice_date="2026-06-01",
                taxable_paise=taxable,
                total_paise=total,
                doc_type="invoice",
                **heads_b,
            )
        ]
        cases.append(case(f"tax_head_diff_more_{i + 1}", reg, two, [("r1", "b1")]))

    # E. 4 rounding cases within Rs 1 (T1 tolerance)
    for i, base in enumerate([7341, 8267, 9123, 6789]):
        g = ALL_SUPPLIERS[i % 5]
        reg = [row("r1", g, f"RNDX-{i}", "2026-07-11", base * 100)]
        reg[0]["total_paise"] = base * 100 + 1
        two = [row("b1", g, f"RNDX-{i}", "2026-07-11", base * 100)]
        cases.append(case(f"rounding_more_{i + 1}", reg, two, [("r1", "b1")]))

    # F. 6 T2 fuzzy accepts: no shared variants, token ratio >= threshold
    fuzzy_pairs = [
        ("BT-901", "BU-902"),
        ("KX-44", "KY-45"),
        ("PW-18", "PX-19"),
        ("QA-311", "QB-312"),
        ("RD-55", "RE-56"),
        ("SF-20", "SG-21"),
    ]
    for i, (a, b) in enumerate(fuzzy_pairs):
        g = ALL_SUPPLIERS[i % 5]
        t = (6000 + 137 * i) * 100
        reg = [row("r1", g, a, "2026-08-05", t, igst=igst_amount(t))]
        two = [row("b1", g, b, "2026-08-05", t, igst=igst_amount(t))]
        cases.append(case(f"t2_fuzzy_accept_{i + 1}", reg, two, [("r1", "b1")]))

    # G. 4 cases with a distractor below the T2 gate: the fuzzy pair still wins
    distractor_cases = [
        ("AB-901", "AC-902", "ZZ-998"),
        ("BT-901", "BU-902", "YY-997"),
        ("KX-44", "KY-45", "WX-9981"),
        ("QA-311", "QB-312", "TT-9991"),
    ]
    for i, (reg_no, good, bad) in enumerate(distractor_cases):
        g = ALL_SUPPLIERS[i % 5]
        t = (7000 + 241 * i) * 100
        reg = [row("r1", g, reg_no, "2026-08-09", t, igst=igst_amount(t))]
        two = [
            row("b1", g, good, "2026-08-09", t, igst=igst_amount(t)),
            row("b2", g, bad, "2026-08-09", t * 3, igst=igst_amount(t * 3)),
        ]
        cases.append(case(f"t2_distractor_{i + 1}", reg, two, [("r1", "b1")]))

    # H. 4 margin-rule cases: two equal-scoring fuzzy candidates -> ambiguous
    margin_cases = [
        ("AB-901", "AC-902", "AD-903"),
        ("BT-901", "BU-902", "BV-903"),
        ("MF-71", "MG-72", "MH-73"),
        ("NX-15", "NY-16", "NZ-17"),
    ]
    for i, (reg_no, first, second) in enumerate(margin_cases):
        g = ALL_SUPPLIERS[i % 5]
        t = (8000 + 151 * i) * 100
        reg = [row("r1", g, reg_no, "2026-09-03", t, igst=igst_amount(t))]
        two = [
            row("b1", g, first, "2026-09-03", t, igst=igst_amount(t)),
            row("b2", g, second, "2026-09-03", t, igst=igst_amount(t)),
        ]
        cases.append(case(f"t2_margin_ambiguous_{i + 1}", reg, two, []))

    # I. 4 ambiguity cases: multiple register claimants on one 2B line
    claimant_cases = [
        ("AMBX-1-A", "AMBX-1-A", "AMBX-1-A"),
        ("AMBX-2-A", "AMBX-2-A", "AMBX-2-A"),
        ("AMBX-3-A", "AMBX-3-A", "AMBX-3-B"),
        ("AMBX-4-A", "AMBX-4-B", "AMBX-4-C"),
    ]
    for i, (n1, n2, b_no) in enumerate(claimant_cases):
        g = ALL_SUPPLIERS[i % 5]
        t = (9000 + 163 * i) * 100
        reg = [
            row("r1", g, n1, "2026-09-10", t, igst=igst_amount(t)),
            row("r2", g, n2, "2026-09-10", t, igst=igst_amount(t)),
        ]
        two = [row("b1", g, b_no, "2026-09-10", t, igst=igst_amount(t))]
        cases.append(case(f"ambiguous_more_{i + 1}", reg, two, []))

    # J. 4 duplicates: same key, totals within Rs 1
    for i in range(4):
        g = ALL_SUPPLIERS[i % 5]
        t = (4500 + 127 * i) * 100
        n = f"DUPX-{i + 1}"
        reg = [
            row("r1", g, n, "2026-04-21", t, igst=igst_amount(t)),
            row("r2", g, n.lower(), "2026-04-22", t + 50, igst=igst_amount(t + 50)),
        ]
        two = [row("b1", g, n, "2026-04-21", t, igst=igst_amount(t))]
        cases.append(case(f"duplicate_more_{i + 1}", reg, two, [("r1", "b1")]))

    # K. 8 more open/missing traps
    for i in range(4):
        g = ALL_SUPPLIERS[i % 5]
        t = (5000 + 101 * i) * 100
        cases.append(
            case(
                f"open_register_only_more_{i + 1}",
                [row("r1", g, f"OPENX-{i + 1}", "2026-05-17", t, igst=igst_amount(t))],
                [],
                [],
            )
        )
    for i in range(4):
        g = ALL_SUPPLIERS[i % 5]
        t = (6500 + 109 * i) * 100
        cases.append(
            case(
                f"missing_2b_only_more_{i + 1}",
                [],
                [row("b1", g, f"MISSX-{i + 1}", "2026-05-17", t, igst=igst_amount(t))],
                [],
            )
        )

    # L. 8 more credit/debit note cases
    note_families = [
        ("credit_note_exact_more_1", "CNX-1", "credit_note", "credit_note", [("r1", "b1")]),
        ("credit_note_exact_more_2", "CNX-2", "credit_note", "credit_note", [("r1", "b1")]),
        ("debit_note_exact_more_1", "DNX-1", "debit_note", "debit_note", [("r1", "b1")]),
        ("note_vs_note_type_mismatch", "DNX-2", "debit_note", "credit_note", []),
        ("credit_note_vs_invoice_more", "INVX-5", "invoice", "credit_note", []),
        ("debit_note_vs_invoice_more", "INVX-6", "invoice", "debit_note", []),
        ("credit_note_intra_exact", "CNX-7", "credit_note", "credit_note", [("r1", "b1")]),
        ("debit_note_intra_exact", "DNX-8", "debit_note", "debit_note", [("r1", "b1")]),
    ]
    for name, no, reg_type, two_type, expected in note_families:
        g = ALL_SUPPLIERS[len(name) % 5]
        t = (10000 + 277 * len(name)) * 100
        reg = [row("r1", g, no, "2026-06-19", t, igst=igst_amount(t), doc_type=reg_type)]
        two = [row("b1", g, no, "2026-06-19", t, igst=igst_amount(t), doc_type=two_type)]
        cases.append(case(name, reg, two, expected))

    # M. 4 amendment rows: never paired with the original document
    amendment_cases = [
        (
            "amendment_register_never_pairs",
            [row("r1", S1, "AMRX-1", "2026-07-01", 100000, igst=18000, amendment_of="INV-ORIG-1")],
            [row("b1", S1, "INV-ORIG-1", "2026-07-02", 100000, igst=18000)],
            [],
        ),
        (
            "amendment_2b_never_pairs",
            [row("r1", S2, "AMRX-2", "2026-07-01", 100000, igst=18000)],
            [row("b1", S2, "AMRX-2-A", "2026-07-02", 100000, igst=18000, amendment_of="AMRX-2")],
            [],
        ),
        (
            "amendment_both_sides_never_pair",
            [row("r1", S3, "AMRX-3", "2026-07-01", 100000, igst=18000, amendment_of="AMRX-3-ORIG")],
            [
                row(
                    "b1",
                    S3,
                    "AMRX-3-A",
                    "2026-07-02",
                    100000,
                    igst=18000,
                    amendment_of="AMRX-3-ORIG",
                )
            ],
            [],
        ),
        (
            "amendment_different_originals",
            [
                row(
                    "r1",
                    S4,
                    "AMRX-4",
                    "2026-07-01",
                    100000,
                    igst=18000,
                    amendment_of="AMRX-4-ORIG-A",
                )
            ],
            [
                row(
                    "b1",
                    S4,
                    "AMRX-4-A",
                    "2026-07-02",
                    100000,
                    igst=18000,
                    amendment_of="AMRX-4-ORIG-B",
                )
            ],
            [],
        ),
    ]
    for name, reg, two, expected in amendment_cases:
        cases.append(case(name, reg, two, expected))

    # N. 4 GSTIN-typo / different-supplier traps
    typo_cases = [
        ("gstin_typo_more_1", TYPO_S1, S1, 45000),
        ("gstin_typo_more_2", TYPO_S2, S2, 45000),
    ]
    for name, typo, original, t in typo_cases:
        reg = [row("r1", typo, f"TYPX-{name[-1]}", "2026-08-11", t, igst=igst_amount(t))]
        two = [row("b1", original, f"TYPX-{name[-1]}", "2026-08-11", t, igst=igst_amount(t))]
        cases.append(case(name, reg, two, []))
    reg = [row("r1", S1, "SUPX-1", "2026-08-11", 50000, igst=9000)]
    two = [row("b1", S2, "SUPX-1", "2026-08-11", 50000, igst=9000)]
    cases.append(case("same_invoice_different_suppliers_more", reg, two, []))
    reg = [
        row("r1", S1, "SUPX-2", "2026-08-11", 50000, igst=9000),
        row("r2", S2, "SUPX-2", "2026-08-11", 50000, igst=9000),
    ]
    two = [
        row("b1", S1, "SUPX-2", "2026-08-11", 50000, igst=9000),
        row("b2", S2, "SUPX-2", "2026-08-11", 50000, igst=9000),
    ]
    cases.append(case("same_invoice_two_suppliers_match", reg, two, [("r1", "b1"), ("r2", "b2")]))

    # O. 8 multi-line scenarios
    multi = [
        (
            "mixed_v1_two_pairs_one_open_one_missing",
            [
                row("r1", S1, "MIXV1-1", "2026-04-05", 100000, igst=18000),
                row("r2", S1, "MIXV1-2", "2026-04-06", 110000, igst=19800),
                row("r3", S2, "MIXV1-3", "2026-04-07", 120000, igst=21600),
                row("r4", S2, "MIXV1-4", "2026-04-08", 130000, igst=23400),
            ],
            [
                row("b1", S1, "MIXV1-1", "2026-04-05", 100000, igst=18000),
                row("b2", S1, "MIXV1-2", "2026-04-06", 110000, igst=19800),
                row("b3", S2, "MIXV1-3", "2026-04-07", 120000, igst=21600),
                row("b9", S3, "MIXV1-9", "2026-04-09", 90000, igst=16200),
            ],
            [("r1", "b1"), ("r2", "b2"), ("r3", "b3")],
        ),
        (
            "mixed_v2_all_three_match",
            [
                row("r1", S1, "MIXV2-1", "2026-04-05", 100000, igst=18000),
                row("r2", S2, "MIXV2-2", "2026-04-06", 110000, igst=19800),
                row("r3", S3, "MIXV2-3", "2026-04-07", 120000, igst=21600),
            ],
            [
                row("b1", S3, "MIXV2-3", "2026-04-07", 120000, igst=21600),
                row("b2", S1, "MIXV2-1", "2026-04-05", 100000, igst=18000),
                row("b3", S2, "MIXV2-2", "2026-04-06", 110000, igst=19800),
            ],
            [("r1", "b2"), ("r2", "b3"), ("r3", "b1")],
        ),
        (
            "mixed_v3_one_pair_plus_distractors",
            [
                row("r1", S1, "MIXV3-1", "2026-04-05", 100000, igst=18000),
                row("r2", S2, "MIXV3-2", "2026-04-06", 110000, igst=19800),
            ],
            [
                row("b1", S4, "MIXV3-1", "2026-04-05", 999900, igst=179982),
                row("b2", S2, "MIXV3-2", "2026-04-06", 110000, igst=19800),
            ],
            [("r2", "b2")],
        ),
        (
            "mixed_v4_credit_note_and_invoice_pairs",
            [
                row("r1", S1, "MIXV4-1", "2026-04-05", 100000, igst=18000),
                row("r2", S1, "MIXV4-CN", "2026-04-06", 40000, igst=7200, doc_type="credit_note"),
            ],
            [
                row("b1", S1, "MIXV4-1", "2026-04-05", 100000, igst=18000),
                row("b2", S1, "MIXV4-CN", "2026-04-06", 40000, igst=7200, doc_type="credit_note"),
            ],
            [("r1", "b1"), ("r2", "b2")],
        ),
        (
            "mixed_v5_amendment_excluded_from_pairs",
            [
                row("r1", S1, "MIXV5-1", "2026-04-05", 100000, igst=18000),
                row(
                    "r2", S1, "MIXV5-1-A", "2026-04-06", 100000, igst=18000, amendment_of="MIXV5-1"
                ),
            ],
            [
                row("b1", S1, "MIXV5-1", "2026-04-05", 100000, igst=18000),
                row(
                    "b2", S1, "MIXV5-1-A", "2026-04-06", 100000, igst=18000, amendment_of="MIXV5-1"
                ),
            ],
            [("r1", "b1")],
        ),
        (
            "mixed_v6_all_intra_state",
            [
                row("r1", S1, "MIXV6-1", "2026-04-05", 100000, cgst=9000, sgst=9000),
                row("r2", S2, "MIXV6-2", "2026-04-06", 110000, cgst=9900, sgst=9900),
                row("r3", S3, "MIXV6-3", "2026-04-07", 120000, cgst=10800, sgst=10800),
            ],
            [
                row("b1", S1, "MIXV6-1", "2026-04-05", 100000, cgst=9000, sgst=9000),
                row("b2", S2, "MIXV6-2", "2026-04-06", 110000, cgst=9900, sgst=9900),
                row("b3", S3, "MIXV6-3", "2026-04-07", 120000, cgst=10800, sgst=10800),
            ],
            [("r1", "b1"), ("r2", "b2"), ("r3", "b3")],
        ),
        (
            "mixed_v7_two_open_one_match",
            [
                row("r1", S1, "MIXV7-1", "2026-04-05", 100000, igst=18000),
                row("r2", S1, "MIXV7-2", "2026-04-06", 110000, igst=19800),
                row("r3", S1, "MIXV7-3", "2026-04-07", 120000, igst=21600),
            ],
            [
                row("b1", S1, "MIXV7-2", "2026-04-06", 110000, igst=19800),
            ],
            [("r2", "b1")],
        ),
        (
            "mixed_v8_supplier_chain_pairing",
            [
                row("r1", S1, "MIXV8-1", "2026-04-05", 100000, igst=18000),
                row("r2", S2, "MIXV8-2", "2026-04-06", 110000, igst=19800),
                row("r3", S3, "MIXV8-3", "2026-04-07", 120000, igst=21600),
                row("r4", S4, "MIXV8-4", "2026-04-08", 130000, igst=23400),
            ],
            [
                row("b1", S4, "MIXV8-4", "2026-04-08", 130000, igst=23400),
                row("b2", S3, "MIXV8-3", "2026-04-07", 120000, igst=21600),
                row("b3", S2, "MIXV8-2", "2026-04-06", 110000, igst=19800),
                row("b4", S1, "MIXV8-1", "2026-04-05", 100000, igst=18000),
            ],
            [("r1", "b4"), ("r2", "b3"), ("r3", "b2"), ("r4", "b1")],
        ),
    ]
    for name, reg, two, expected in multi:
        cases.append(case(name, reg, two, expected))

    # P. 2 date-boundary traps: keys share no invoice-key variants, so only T2
    # could pair them — and the date window blocks it (plan 05 §7.4).
    reg = [row("r1", S1, "XT-901", "2026-04-05", 100000, igst=18000)]
    two = [row("b1", S1, "YU-902", "2026-05-05", 100000, igst=18000)]
    cases.append(case("day_30_no_match", reg, two, []))
    reg = [row("r1", S1, "XT-903", "2026-04-05", 100000, igst=18000)]
    two = [row("b1", S1, "YU-904", "2026-05-21", 100000, igst=18000)]
    cases.append(case("day_46_no_match", reg, two, []))

    return cases


def main() -> None:
    v0_cases = [
        json.loads(line) for line in V0.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    cases = v0_cases + new_cases()
    lines = [json.dumps(c, ensure_ascii=False, sort_keys=True) for c in cases]
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        f"wrote {len(cases)} cases ({len(v0_cases)} v0 + {len(cases) - len(v0_cases)} new) to {OUT}"
    )


if __name__ == "__main__":
    main()
