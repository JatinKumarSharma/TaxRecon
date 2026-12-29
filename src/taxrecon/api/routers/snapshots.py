"""Snapshot upload endpoint (plan 05 P1-02)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile

from taxrecon.api.errors import IngestError, UploadTooLargeError
from taxrecon.config import get_settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.services.snapshots import (
    SnapshotStore,
    clean_filename,
    validate_snapshot_metadata,
)

router = APIRouter()


def get_snapshot_store(request: Request) -> SnapshotStore:
    """Return the app's snapshot store, creating it lazily on first use."""
    existing = getattr(request.app.state, "snapshot_store", None)
    if isinstance(existing, SnapshotStore):
        return existing
    settings = get_settings()
    engine = make_engine(settings.database_url, data_dir=settings.data_dir)
    store = SnapshotStore(create_session_factory(engine), settings)
    request.app.state.snapshot_store = store
    return store


@router.post("/snapshots", status_code=201)
async def upload_snapshot(
    response: Response,
    kind: Annotated[str, Form(description="register | gstr2b | gstr1 | gstr3b | ims")],
    period: Annotated[str, Form(description="Return period, YYYY-MM")],
    file: Annotated[UploadFile, File(description="Original file bytes to snapshot")],
    store: Annotated[SnapshotStore, Depends(get_snapshot_store)],
) -> dict[str, Any]:
    kind_value, period_value = validate_snapshot_metadata(kind, period)
    max_upload_bytes = store.max_upload_bytes
    content = await file.read(max_upload_bytes + 1)
    if len(content) > max_upload_bytes:
        raise UploadTooLargeError(
            f"File is larger than the {store.upload_limit_mb} MB limit",
            details={
                "limit_bytes": max_upload_bytes,
                "limit_mb": store.upload_limit_mb,
            },
        )
    if not content:
        raise IngestError("Uploaded file is empty")

    org_id = store.ensure_default_org()
    result = store.upload(
        org_id=org_id,
        kind=kind_value,
        period=period_value,
        filename=clean_filename(file.filename, f"{kind_value}.upload"),
        content=content,
    )
    if result.duplicate:
        response.status_code = 200
    return result.to_dict()
