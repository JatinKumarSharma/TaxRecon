"""Stateless reconciliation endpoint (upload register + GSTR-2B)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, UploadFile

from taxrecon.api.errors import IngestError
from taxrecon.services.reconcile import run_reconcile

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

router = APIRouter()


def _clean_filename(name: str | None, fallback: str) -> str:
    raw = Path(name or fallback).name.strip()
    return raw[:120] if raw else fallback


async def _read_limited(file: UploadFile, label: str) -> bytes:
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise IngestError(
            f"{label} file is larger than the 5 MB limit",
            details={"limit_bytes": MAX_UPLOAD_BYTES},
        )
    if not data:
        raise IngestError(f"{label} file is empty")
    return data


@router.post("/reconcile")
async def reconcile_upload(
    register_file: Annotated[UploadFile, File(description="Purchase register (.csv or .xlsx)")],
    gstr2b: Annotated[UploadFile, File(description="GSTR-2B JSON export (.json)")],
    period: Annotated[str, Form(description="Return period, YYYY-MM")],
) -> dict[str, Any]:
    period_value = period.strip()
    if not PERIOD_RE.fullmatch(period_value):
        raise IngestError(
            "Period must use YYYY-MM format (for example 2026-10)",
            details={"period": period},
        )
    register_bytes = await _read_limited(register_file, "Purchase register")
    gstr2b_bytes = await _read_limited(gstr2b, "GSTR-2B")
    return run_reconcile(
        register_bytes=register_bytes,
        register_filename=_clean_filename(register_file.filename, "register.csv"),
        gstr2b_bytes=gstr2b_bytes,
        gstr2b_filename=_clean_filename(gstr2b.filename, "gstr2b.json"),
        period=period_value,
    )
