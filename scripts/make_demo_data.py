"""Generate the deterministic synthetic demo fixtures (plan 05 section 19, demo scope).

Run from the repo root:  python scripts/make_demo_data.py
Writes register.csv, gstr2b.json and manifest.json under src/taxrecon/demo/fixtures/.
Every supplier, GSTIN, invoice and amount is invented; fixed values keep the output
byte-stable.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from taxrecon.engine.gstin import check_digit, is_valid  # noqa: E402

OUT_DIR = ROOT / "src" / "taxrecon" / "demo" / "fixtures"
PERIOD = "2026-10"
ORG_NAME = "Demo — Sharma Textiles & Trading (synthetic)"


def make_gstin(state: str, pan: str) -> str:
    first14 = f"{state}{pan}1Z"
    return first14 + check_digit(first14)


SUPPLIERS: dict[str, dict[str, str]] = {
    "S1": {"name": "Bharat Weaves Pvt Ltd", "state": "27", "pan": "AAAPZ1234C"},
    "S1_ALT": {"name": "Bharat Weaves Pvt Ltd", "state": "29", "pan": "AAAPZ1234C"},
    "S2": {"name": "Kaveri Packaging LLP", "state": "29", "pan": "BBBQU5678D"},
    "S3": {"name": "Indra Print House", "state": "07", "pan": "CCCPR9012E"},
    "S4": {"name": "Nilgiri Components", "state": "33", "pan": "DDDPS3456F"},
    "S5": {"name": "Sabarmati Polymers", "state": "24", "pan": "EEEPT7890G"},
    "S6": {"name": "Ganga Traders", "state": "09", "pan": "FFFPU2345H"},
    "S7": {"name": "Hooghly Logistics", "state": "19", "pan": "GGGPV6789J"},
    "S8": {"name": "Deccan Tooling Works", "state": "36", "pan": "HHHPW1234K"},
    "S9": {"name": "Konkan Services", "state": "27", "pan": "JJJPX9012L"},
}

GSTIN_BY_KEY = {key: make_gstin(info["state"], info["pan"]) for key, info in SUPPLIERS.items()}
for g in GSTIN_BY_KEY.values():
    assert is_valid(g), g

REGISTER_ROWS: list[dict[str, object]] = []


def add_register(
    supplier: str,
    invoice_no: str,
    invoice_date: str,
    taxable: int,
    *,
    igst: int = 0,
    cgst: int = 0,
    sgst: int = 0,
    cess: int = 0,
    doc_type: str = "Invoice",
    rcm: bool = False,
) -> None:
    total = taxable + igst + cgst + sgst + cess
    REGISTER_ROWS.append(
        {
            "gstin": GSTIN_BY_KEY[supplier],
            "party_name": SUPPLIERS[supplier]["name"],
            "invoice_no": invoice_no,
            "invoice_date": invoice_date,
            "taxable_value": taxable,
            "igst": igst,
            "cgst": cgst,
            "sgst": sgst,
            "cess": cess,
            "total": total,
            "doc_type": doc_type,
            "rcm": "Yes" if rcm else "No",
        }
    )


B2B_ENTRIES: list[dict[str, object]] = []
CDNR_ENTRIES: list[dict[str, object]] = []


def _items(taxable: int, igst: int, cgst: int, sgst: int, cess: int) -> list[dict[str, float]]:
    return [
        {
            "txval": float(taxable),
            "iamt": float(igst),
            "camt": float(cgst),
            "samt": float(sgst),
            "csamt": float(cess),
        }
    ]


def add_b2b(
    supplier: str,
    invoice_no: str,
    invoice_date: str,
    taxable: int,
    *,
    igst: int = 0,
    cgst: int = 0,
    sgst: int = 0,
    cess: int = 0,
) -> None:
    total = taxable + igst + cgst + sgst + cess
    B2B_ENTRIES.append(
        {
            "ctin": GSTIN_BY_KEY[supplier],
            "inv": {
                "inum": invoice_no,
                "idt": invoice_date,
                "inv_typ": "B2B",
                "val": float(total),
                "txval": float(taxable),
                "itm_det": _items(taxable, igst, cgst, sgst, cess),
            },
        }
    )


def add_note(
    supplier: str,
    ntty: str,
    note_no: str,
    note_date: str,
    taxable: int,
    *,
    igst: int = 0,
    cgst: int = 0,
    sgst: int = 0,
) -> None:
    total = taxable + igst + cgst + sgst
    CDNR_ENTRIES.append(
        {
            "ctin": GSTIN_BY_KEY[supplier],
            "nt": {
                "ntty": ntty,
                "nt_num": note_no,
                "nt_dt": note_date,
                "val": float(total),
                "txval": float(taxable),
                "itm_det": _items(taxable, igst, cgst, sgst, 0),
            },
        }
    )


# --- T0 exact matches (3) ------------------------------------------------
add_register("S1", "INV/0101/26-27", "2026-10-03", 10000, igst=1800)
add_b2b("S1", "INV/0101/26-27", "2026-10-03", 10000, igst=1800)

add_register("S2", "INV/0102/26-27", "2026-10-04", 25000, cgst=2250, sgst=2250)
add_b2b("S2", "INV/0102/26-27", "2026-10-04", 25000, cgst=2250, sgst=2250)

add_register("S3", "INV/0103/26-27", "2026-10-05", 4000, igst=720)
add_b2b("S3", "INV/0103/26-27", "2026-10-05", 4000, igst=720)

# --- T1 variant match (1) ------------------------------------------------
add_register("S4", "X/INV-204", "2026-10-06", 5000, igst=900)
add_b2b("S4", "INV-204", "2026-10-06", 5000, igst=900)

# --- T2 fuzzy match (1) --------------------------------------------------
add_register("S6", "INV-4127-A1", "2026-10-07", 12000, igst=2160)
add_b2b("S6", "INV-4127-A2", "2026-10-07", 12000, igst=2160)

# --- Tax-head split difference with tax-head difference (2) --------------
add_register("S1", "INV/0201/26-27", "2026-10-08", 20000, igst=3600)
add_b2b("S1", "INV/0201/26-27", "2026-10-08", 20000, cgst=1800, sgst=1800)

add_register("S3", "INV/0203/26-27", "2026-10-09", 10000, igst=1800)
add_b2b("S3", "INV/0203/26-27", "2026-10-09", 9998, igst=1802)

# --- Credit note and debit note matches (1 each) -------------------------
add_register("S7", "CN/0007/26-27", "2026-10-10", 1500, igst=270, doc_type="Credit Note")
add_note("S7", "C", "CN/0007/26-27", "2026-10-10", 1500, igst=270)

add_register("S8", "DN/0003/26-27", "2026-10-11", 2000, cgst=180, sgst=180, doc_type="Debit Note")
add_note("S8", "D", "DN/0003/26-27", "2026-10-11", 2000, cgst=180, sgst=180)

# --- RCM line excluded from matching (1) --------------------------------
add_register("S9", "RCM/001/26-27", "2026-10-05", 3000, igst=540, rcm=True)

# --- Open: in register, not in 2B (3, one with same-PAN counterpart) -----
add_register("S2", "INV/0401/26-27", "2026-10-12", 12000, cgst=1080, sgst=1080)
add_register("S1_ALT", "INV/0402/26-27", "2026-10-13", 7000, igst=1260)
add_b2b("S1", "INV/0402/26-27", "2026-10-13", 7000, igst=1260)
add_register("S6", "INV/0403/26-27", "2026-10-14", 4500, igst=810)

# --- Ambiguous: duplicate register lines vs one 2B line (3 lines) --------
add_register("S5", "INV/0601/26-27", "2026-10-15", 9000, igst=1620)
add_register("S5", "INV/0601/26-27", "2026-10-16", 9000, igst=1620)
add_b2b("S5", "INV/0601/26-27", "2026-10-15", 9000, igst=1620)

# --- Missing: 2B only, not in register (2 more; S1 line above is 1) ------
add_b2b("S8", "INV/0501/26-27", "2026-10-17", 6500, cgst=585, sgst=585)
add_b2b("S3", "INV/0502/26-27", "2026-10-18", 2200, igst=396)

MANIFEST: dict[str, object] = {
    "org_name": ORG_NAME,
    "period": PERIOD,
    "generated_by": "scripts/make_demo_data.py",
    "note": "Synthetic data: suppliers, GSTINs, invoices and amounts are invented.",
    "expected": {
        "register_rows_accepted": 15,
        "gstr2b_rows_accepted": 13,
        "rows": 19,
        "bucket_counts": {
            "matched": 7,
            "matched_with_diff": 2,
            "open": 3,
            "missing": 3,
            "ambiguous": 3,
            "rcm": 1,
        },
        "tier_counts": {"t0": 7, "t1": 1, "t2": 1},
        "exception_count": 12,
        "eligible_taxable_paise": 8949800,
        "same_pan_rows": 2,
    },
}


def _group_b2b(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    blocks: dict[str, dict[str, list[object]]] = {}
    for entry in entries:
        ctin = str(entry["ctin"])
        blocks.setdefault(ctin, {"inv": []})["inv"].append(entry["inv"])
    return [{"ctin": ctin, "inv": block["inv"]} for ctin, block in blocks.items()]


def _group_cdnr(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    blocks: dict[str, dict[str, list[object]]] = {}
    for entry in entries:
        ctin = str(entry["ctin"])
        blocks.setdefault(ctin, {"nt": []})["nt"].append(entry["nt"])
    return [{"ctin": ctin, "nt": block["nt"]} for ctin, block in blocks.items()]


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    csv_path = OUT_DIR / "register.csv"
    columns = [
        "GSTIN",
        "Supplier Name",
        "Invoice No",
        "Invoice Date",
        "Taxable Value",
        "IGST",
        "CGST",
        "SGST",
        "Cess",
        "Total",
        "Doc Type",
        "Is RCM",
    ]
    money_cols = {"Taxable Value", "IGST", "CGST", "SGST", "Cess", "Total"}
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(columns)
        for row in REGISTER_ROWS:
            out: list[str] = []
            for col in columns:
                if col == "GSTIN":
                    out.append(str(row["gstin"]))
                elif col == "Supplier Name":
                    out.append(str(row["party_name"]))
                elif col == "Invoice No":
                    out.append(str(row["invoice_no"]))
                elif col == "Invoice Date":
                    out.append(str(row["invoice_date"]))
                elif col in money_cols:
                    key = col.lower().replace(" ", "_")
                    out.append(f"{int(row[key]):.2f}")
                elif col == "Doc Type":
                    out.append(str(row["doc_type"]))
                else:
                    out.append(str(row["rcm"]))
            writer.writerow(out)

    doc = {
        "gstin": GSTIN_BY_KEY["S1"],
        "fp": "102026",
        "data": {
            "docdata": {
                "b2b": _group_b2b(B2B_ENTRIES),
                "cdnr": _group_cdnr(CDNR_ENTRIES),
            }
        },
    }
    (OUT_DIR / "gstr2b.json").write_text(
        json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (OUT_DIR / "manifest.json").write_text(
        json.dumps(MANIFEST, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(
        f"Wrote {len(REGISTER_ROWS)} register rows, {len(B2B_ENTRIES)} B2B invoices and "
        f"{len(CDNR_ENTRIES)} notes to {OUT_DIR}"
    )


if __name__ == "__main__":
    main()
