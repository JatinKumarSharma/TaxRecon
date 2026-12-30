"""Snapshot upload and template endpoints (plan 05 P1-02, P1-04)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from starlette.status import HTTP_404_NOT_FOUND

from taxrecon.api.errors import IngestError, UploadTooLargeError
from taxrecon.config import get_settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.services.snapshots import (
    SnapshotStore,
    clean_filename,
    validate_snapshot_metadata,
)

router = APIRouter()


@dataclass(frozen=True)
class UploadTemplate:
    """A downloadable sample file for one snapshot kind (plan 05 §6.5)."""

    filename: str
    media_type: str
    body: bytes


_REGISTER_TEMPLATE = (
    b"GSTIN,Supplier Name,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,"
    b"Doc Type,Is RCM\n"
    b"27AAAPZ1234C1Z2,Example Suppliers Pvt Ltd,INV-001,2026-10-05,10000.00,1800.00,0.00,0.00,"
    b"0.00,11800.00,Invoice,No\n"
    b"29AAACR1234F1ZQ,Example Traders LLP,INV-002,2026-10-18,5000.00,0.00,450.00,450.00,0.00,"
    b"5900.00,Invoice,No\n"
    b"29AAACR1234F1ZQ,Example Traders LLP,CN-003,2026-10-21,2000.00,0.00,180.00,180.00,0.00,"
    b"2360.00,Credit Note,No\n"
)

_GSTR2B_TEMPLATE = (
    b"{\n"
    b'  "gstin": "27AAAPZ1234C1Z2",\n'
    b'  "fp": "202610",\n'
    b'  "dt": 5,\n'
    b'  "data": {\n'
    b'    "docdata": {\n'
    b'      "b2b": [\n'
    b"        {\n"
    b'          "ctin": "29AAACR1234F1ZQ",\n'
    b'          "inv": [\n'
    b"            {\n"
    b'              "inum": "INV-001",\n'
    b'              "idt": "2026-10-05",\n'
    b'              "val": 1180,\n'
    b'              "inv_typ": "B2B",\n'
    b'              "itm_det": [{"txval": 1000, "iamt": 180, "camt": 0, "samt": 0, "csamt": 0}]\n'
    b"            }\n"
    b"          ]\n"
    b"        }\n"
    b"      ]\n"
    b"    }\n"
    b"  }\n"
    b"}\n"
)

UPLOAD_TEMPLATES: dict[str, UploadTemplate] = {
    "register": UploadTemplate(
        filename="register-template.csv",
        media_type="text/csv",
        body=_REGISTER_TEMPLATE,
    ),
    "gstr2b": UploadTemplate(
        filename="gstr2b-template.json",
        media_type="application/json",
        body=_GSTR2B_TEMPLATE,
    ),
}


@router.get("/snapshots/template/{kind}")
def download_snapshot_template(kind: str) -> Response:
    """Serve the sample upload file for a kind (plan 05 §6.5, P1-04)."""
    template = UPLOAD_TEMPLATES.get(kind)
    if template is None:
        raise HTTPException(
            status_code=HTTP_404_NOT_FOUND,
            detail="unknown template kind; expected 'register' or 'gstr2b'",
        )
    return Response(
        content=template.body,
        media_type=template.media_type,
        headers={"Content-Disposition": f'attachment; filename="{template.filename}"'},
    )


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
