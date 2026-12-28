"""Stateless reconciliation orchestration: parse, match, explain.

Files are processed in memory for a single response. Nothing is persisted.
The AI layer is intentionally absent: this module only calls the deterministic
engine (T0-T2) and attaches rule-based explanations to its outcomes.
"""

from __future__ import annotations

from typing import Any

from taxrecon import __version__
from taxrecon.engine.matching import MatchOutcome, load_thresholds, match
from taxrecon.engine.normalise import InvoiceLine, mark_duplicates
from taxrecon.engine.parsers import parse_gstr2b, parse_register
from taxrecon.engine.parsers.register import ParsedFile

BUCKET_ORDER = ("matched", "matched_with_diff", "open", "missing", "ambiguous", "rcm")

DISCLAIMER = (
    "Engine-only pass: deterministic matching T0-T2 on the files or synthetic ledger provided. "
    "No AI model is called, nothing is stored, and this is not tax advice."
)

_BUCKET_META: dict[str, tuple[str, str]] = {
    "matched": ("matched", "Matched"),
    "matched_with_diff": ("tax_head_diff", "Matched, tax heads differ"),
    "open": ("missing_in_2b", "In register, not in 2B"),
    "missing": ("not_in_register", "In 2B, not in register"),
    "ambiguous": ("ambiguous_match", "Ambiguous - review"),
    "rcm": ("rcm_excluded", "RCM - excluded"),
}

_BUCKET_ACTIONS: dict[str, str] = {
    "matched": "No review needed in this pass.",
    "matched_with_diff": (
        "Compare the tax-head split with the invoice. Eligible taxable value is capped at the "
        "lower of the two sides."
    ),
    "open": (
        "Ask the supplier whether the invoice was filed. If it appears in a later GSTR-2B, "
        "reconcile it then."
    ),
    "missing": (
        "Check whether this invoice or note was missed in the books; record it before claiming "
        "the credit."
    ),
    "ambiguous": (
        "Open the candidate rows and match manually on invoice number, date and tax heads."
    ),
    "rcm": "Review RCM treatment separately; this pass does not evaluate RCM credit eligibility.",
}


def line_payload(line: InvoiceLine) -> dict[str, Any]:
    """Serialise an InvoiceLine for the API, keeping the source row as evidence."""
    return {
        "line_id": line.line_id,
        "side": line.side,
        "gstin": line.gstin,
        "gstin_valid": line.gstin_valid,
        "pan": line.pan,
        "state": line.state,
        "party_name": line.party_name,
        "invoice_no": line.invoice_no,
        "invoice_key": line.invoice_key,
        "invoice_date": line.invoice_date,
        "period": line.period,
        "doc_type": line.doc_type,
        "taxable_paise": line.taxable_paise,
        "igst_paise": line.igst_paise,
        "cgst_paise": line.cgst_paise,
        "sgst_paise": line.sgst_paise,
        "cess_paise": line.cess_paise,
        "total_paise": line.total_paise,
        "is_rcm": line.is_rcm,
        "is_duplicate": line.is_duplicate,
        "source_row": line.source_row,
        "raw": line.raw,
    }


def _row_flags(reg: InvoiceLine | None, two: InvoiceLine | None) -> list[str]:
    flags: list[str] = []
    if reg is not None:
        if reg.is_duplicate:
            flags.append("duplicate_in_register")
        if not reg.gstin_valid:
            flags.append("invalid_gstin_in_register")
    if two is not None:
        if two.is_duplicate:
            flags.append("duplicate_in_gstr2b")
        if not two.gstin_valid:
            flags.append("invalid_gstin_in_gstr2b")
    return flags


def _paired_row(ln: InvoiceLine, two: InvoiceLine, outcome: MatchOutcome) -> dict[str, Any]:
    eligible = outcome.eligible_paise
    if eligible is None:
        eligible = min(ln.taxable_paise, two.taxable_paise)
    return {
        "id": ln.line_id,
        "bucket": outcome.bucket,
        "tier": outcome.tier,
        "score": outcome.score,
        "method": outcome.method,
        "register": line_payload(ln),
        "gstr2b": line_payload(two),
        "tax_diff": outcome.tax_diff,
        "eligible_paise": eligible,
        "flags": _row_flags(ln, two),
        "related_line_ids": [],
        "notes": list(outcome.notes),
        "label": None,
        "is_exception": False,
    }


def _single_row(
    row_id: str,
    bucket: str,
    reg: InvoiceLine | None,
    two: InvoiceLine | None,
    outcome: MatchOutcome,
) -> dict[str, Any]:
    method = outcome.method or ("multiple_candidates" if bucket == "ambiguous" else "")
    return {
        "id": row_id,
        "bucket": bucket,
        "tier": outcome.tier,
        "score": outcome.score,
        "method": method,
        "register": line_payload(reg) if reg is not None else None,
        "gstr2b": line_payload(two) if two is not None else None,
        "tax_diff": outcome.tax_diff,
        "eligible_paise": None,
        "flags": _row_flags(reg, two),
        "related_line_ids": [],
        "notes": list(outcome.notes),
        "label": None,
        "is_exception": False,
    }


def _build_rows(
    register: list[InvoiceLine],
    gstr2b: list[InvoiceLine],
    outcomes: dict[str, MatchOutcome],
) -> list[dict[str, Any]]:
    by_2b = {ln.line_id: ln for ln in gstr2b}
    used_reg: set[str] = set()
    used_2b: set[str] = set()
    rows: list[dict[str, Any]] = []

    for ln in register:
        outcome = outcomes.get(ln.line_id)
        if outcome is None or outcome.bucket not in ("matched", "matched_with_diff"):
            continue
        if not outcome.counterpart_line_id:
            continue
        two = by_2b.get(outcome.counterpart_line_id)
        if two is None or two.line_id in used_2b:
            continue
        used_reg.add(ln.line_id)
        used_2b.add(two.line_id)
        rows.append(_paired_row(ln, two, outcome))

    for ln in register:
        if ln.line_id in used_reg:
            continue
        outcome = outcomes.get(ln.line_id)
        if outcome is None:
            continue
        used_reg.add(ln.line_id)
        rows.append(_single_row(ln.line_id, outcome.bucket, ln, None, outcome))

    for ln in gstr2b:
        if ln.line_id in used_2b:
            continue
        outcome = outcomes.get(ln.line_id)
        if outcome is None:
            continue
        used_2b.add(ln.line_id)
        rows.append(_single_row(ln.line_id, outcome.bucket, None, ln, outcome))

    return rows


def _link_same_pan(rows: list[dict[str, Any]]) -> None:
    """Link unmatched register/2B lines that share a PAN but not a GSTIN.

    Purely an evidence hint for a human reviewer; it never changes buckets.
    """
    open_rows = [r for r in rows if r["bucket"] == "open" and r["register"] is not None]
    missing_rows = [r for r in rows if r["bucket"] == "missing" and r["gstr2b"] is not None]
    for open_row in open_rows:
        pan = open_row["register"]["pan"]
        if not pan:
            continue
        related = [m["id"] for m in missing_rows if m["gstr2b"]["pan"] == pan]
        if not related:
            continue
        open_row["related_line_ids"] = related
        if "same_pan_other_side" not in open_row["flags"]:
            open_row["flags"].append("same_pan_other_side")
        for missing in missing_rows:
            if missing["id"] not in related:
                continue
            if open_row["id"] not in missing["related_line_ids"]:
                missing["related_line_ids"].append(open_row["id"])
            if "same_pan_other_side" not in missing["flags"]:
                missing["flags"].append("same_pan_other_side")


def _link_ambiguous(rows: list[dict[str, Any]]) -> None:
    """Point ambiguous register lines at plausible 2B candidates with the same key.

    The engine refuses to auto-accept these; linking them makes the evidence
    panel actionable without changing any bucket.
    """
    ambiguous = [r for r in rows if r["bucket"] == "ambiguous"]
    regs = [r for r in ambiguous if r["register"] is not None]
    twos = [r for r in ambiguous if r["gstr2b"] is not None]

    def key_of(line: dict[str, Any]) -> tuple[str, str, str]:
        return (str(line["gstin"]), str(line["invoice_key"]), str(line["doc_type"]))

    for reg_row in regs:
        key = key_of(reg_row["register"])
        for two_row in twos:
            if key_of(two_row["gstr2b"]) != key:
                continue
            if two_row["id"] not in reg_row["related_line_ids"]:
                reg_row["related_line_ids"].append(two_row["id"])
            if reg_row["id"] not in two_row["related_line_ids"]:
                two_row["related_line_ids"].append(reg_row["id"])


def _method_sentence(method: str) -> str:
    if method == "t0_exact":
        return "Exact match on GSTIN, normalised invoice key, document type and total."
    if method.startswith("t1_variant"):
        return (
            "Invoice key matched through a normalised variant, with the same GSTIN and document "
            "type and total within ₹1."
        )
    if method == "t2_fuzzy":
        return (
            "Fuzzy match on supplier/PAN, amount, date and invoice-key similarity, above the "
            "engine score threshold."
        )
    if method == "pan_penalty":
        return "Similar invoice on a GSTIN sharing the same PAN; penalised and never auto-accepted."
    return "Matched by the deterministic engine."


def _flag_sentences(flags: list[str]) -> list[str]:
    sentences: list[str] = []
    if "duplicate_in_register" in flags:
        sentences.append(
            "This register line repeats another line (same supplier, invoice key and total bucket)."
        )
    if "duplicate_in_gstr2b" in flags:
        sentences.append("This GSTR-2B line repeats another GSTR-2B line.")
    if "invalid_gstin_in_register" in flags:
        sentences.append("The register GSTIN failed format, state-code or check-digit validation.")
    if "invalid_gstin_in_gstr2b" in flags:
        sentences.append("The GSTR-2B GSTIN failed format, state-code or check-digit validation.")
    if "same_pan_other_side" in flags:
        sentences.append(
            "An unmatched line on the other side shares this PAN with a different GSTIN; check "
            "for a typo or another registration."
        )
    return sentences


def _label_for(row: dict[str, Any]) -> dict[str, str]:
    bucket = row["bucket"]
    code, title = _BUCKET_META[bucket]
    if bucket in ("matched", "matched_with_diff"):
        if bucket == "matched":
            explanation = _method_sentence(row["method"])
        else:
            explanation = (
                "Invoice matched, but the IGST / CGST / SGST / cess split differs beyond the ₹1 "
                "tolerance."
            )
    elif bucket == "open":
        explanation = "Present in the purchase register, but no matching line appears in GSTR-2B."
    elif bucket == "missing":
        explanation = "Appears in GSTR-2B, but no matching line was found in the purchase register."
    elif bucket == "ambiguous":
        explanation = (
            "Multiple plausible counterparts were found (or the top two scores were too close to "
            "call), so no pair was auto-accepted."
        )
    else:  # rcm
        explanation = (
            "Marked as reverse charge (RCM) in the purchase register; excluded from matching in "
            "this pass."
        )
    extras = _flag_sentences(row["flags"])
    if extras:
        explanation = " ".join([explanation, *extras])
    return {
        "code": code,
        "title": title,
        "explanation": explanation,
        "action": _BUCKET_ACTIONS[bucket],
    }


def _build_summary(
    rows: list[dict[str, Any]], parsed_reg: ParsedFile, parsed_2b: ParsedFile
) -> dict[str, Any]:
    bucket_counts: dict[str, int] = {b: 0 for b in BUCKET_ORDER}
    tier_counts = {"t0": 0, "t1": 0, "t2": 0}
    eligible = 0
    unmatched_register = 0
    gstr2b_only = 0

    for row in rows:
        bucket = row["bucket"]
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
        if row["tier"] is not None:
            key = f"t{row['tier']}"
            if key in tier_counts:
                tier_counts[key] += 1
        if row["eligible_paise"] is not None:
            eligible += int(row["eligible_paise"])
        if bucket == "open" or (bucket == "ambiguous" and row["register"] is not None):
            unmatched_register += int(row["register"]["taxable_paise"])
        if bucket == "missing" or (bucket == "ambiguous" and row["gstr2b"] is not None):
            gstr2b_only += int(row["gstr2b"]["taxable_paise"])

    return {
        "rows": len(rows),
        "register_lines": len(parsed_reg.lines),
        "gstr2b_lines": len(parsed_2b.lines),
        "bucket_counts": bucket_counts,
        "tier_counts": tier_counts,
        "eligible_taxable_paise": eligible,
        "unmatched_register_taxable_paise": unmatched_register,
        "gstr2b_only_taxable_paise": gstr2b_only,
        "exception_count": sum(1 for row in rows if row["is_exception"]),
    }


def run_reconcile(
    *,
    register_bytes: bytes,
    register_filename: str,
    gstr2b_bytes: bytes,
    gstr2b_filename: str,
    period: str,
    demo: bool = False,
) -> dict[str, Any]:
    """Parse both files, match them and return a complete explanation payload."""
    parsed_reg = parse_register(register_bytes, register_filename, period)
    parsed_2b = parse_gstr2b(gstr2b_bytes, gstr2b_filename, period)

    mark_duplicates(parsed_reg.lines)
    mark_duplicates(parsed_2b.lines)
    result = match(parsed_reg.lines, parsed_2b.lines)

    rows = _build_rows(parsed_reg.lines, parsed_2b.lines, result.outcomes)
    _link_same_pan(rows)
    _link_ambiguous(rows)
    for row in rows:
        row["label"] = _label_for(row)
        row["is_exception"] = row["bucket"] != "matched" or bool(row["flags"])

    summary = _build_summary(rows, parsed_reg, parsed_2b)
    thresholds = load_thresholds()

    return {
        "demo": demo,
        "period": period,
        "disclaimer": DISCLAIMER,
        "engine": {
            "version": __version__,
            "tiers": "T0-T2",
            "ai_used": False,
            "files_stored": False,
        },
        "thresholds": {
            "t2_min_score": thresholds.t2_min_score,
            "t2_margin": thresholds.t2_margin,
            "date_window_days": thresholds.date_window_days,
            "amount_tolerance_paise": thresholds.amount_tolerance_paise,
            "tax_head_tolerance_paise": thresholds.tax_head_tolerance_paise,
        },
        "inputs": {
            "register": parsed_reg.report.to_dict(),
            "gstr2b": parsed_2b.report.to_dict(),
        },
        "summary": summary,
        "rows": rows,
    }
