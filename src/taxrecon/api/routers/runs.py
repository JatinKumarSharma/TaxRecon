"""Recon run endpoints (plan 05 §6.5, P1-07)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.status import HTTP_404_NOT_FOUND

from taxrecon.api.errors import TaxReconError
from taxrecon.services.runs import RunService

router = APIRouter()


class RunCreate(BaseModel):
    period: str = Field(description="Return period to reconcile, YYYY-MM")


def get_run_service(request: Request) -> RunService:
    """Return the app's run service, creating it lazily on first use."""
    existing = getattr(request.app.state, "run_service", None)
    if isinstance(existing, RunService):
        return existing
    from taxrecon.api.routers.snapshots import get_snapshot_store

    service = RunService(get_snapshot_store(request))
    request.app.state.run_service = service
    return service


@router.post("/runs", status_code=202)
def create_run(
    body: RunCreate, service: Annotated[RunService, Depends(get_run_service)]
) -> dict[str, Any]:
    org_id = service.store.ensure_default_org()
    return service.create_run(org_id, body.period)


@router.get("/runs/{run_id}")
def get_run(
    run_id: str, service: Annotated[RunService, Depends(get_run_service)]
) -> dict[str, Any]:
    org_id = service.store.ensure_default_org()
    run = service.get_run(org_id, run_id)
    if run is None:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail="run not found")
    return run


@router.get("/runs/{run_id}/results")
def get_run_results(
    run_id: str,
    service: Annotated[RunService, Depends(get_run_service)],
    bucket: str | None = None,
    tier: str | None = None,
    limit: int = 50,
    cursor: int = 0,
) -> dict[str, Any]:
    org_id = service.store.ensure_default_org()
    results = service.get_run_results(
        org_id, run_id, bucket=bucket, tier=tier, limit=limit, cursor=cursor
    )
    if results is None:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail="run not found")
    return results


@router.get("/runs/{run_id}/export")
def export_run(
    run_id: str,
    service: Annotated[RunService, Depends(get_run_service)],
    kind: Annotated[str, Query(description="buckets | exceptions")] = "buckets",
    fmt: Annotated[str, Query(alias="format", description="xlsx | csv")] = "xlsx",
) -> Response:
    allowed_kinds = ("buckets", "exceptions")
    allowed_formats = ("xlsx", "csv")
    if kind not in allowed_kinds or fmt not in allowed_formats:
        raise TaxReconError(
            "Unsupported export kind or format",
            details={
                "kind": kind,
                "format": fmt,
                "kinds": list(allowed_kinds),
                "formats": list(allowed_formats),
            },
        )
    org_id = service.store.ensure_default_org()
    built = service.get_export(org_id, run_id, kind=kind, fmt=fmt)
    if built is None:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail="run not found")
    content, filename, media_type = built
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
