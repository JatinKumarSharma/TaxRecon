"""Exception diagnosis endpoints (plan 05 §6.6, P4-04)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from taxrecon.api.deps import Principal, require
from taxrecon.config import get_settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.services.diagnosis import MAX_BATCH, DiagnosisService
from taxrecon.services.permissions import DIAGNOSE

router = APIRouter()


class DiagnoseBatchBody(BaseModel):
    """``POST /exceptions/diagnose`` body: the ids to diagnose."""

    model_config = ConfigDict(extra="forbid")

    ids: list[str] = Field(min_length=1, max_length=MAX_BATCH)


def get_diagnosis_service(request: Request) -> DiagnosisService:
    """Return the app's diagnosis service, creating it lazily on first use."""
    existing = getattr(request.app.state, "diagnosis_service", None)
    if isinstance(existing, DiagnosisService):
        return existing
    settings = get_settings()
    engine = make_engine(settings.database_url, data_dir=settings.data_dir)
    service = DiagnosisService(create_session_factory(engine), settings)
    request.app.state.diagnosis_service = service
    return service


def _org_id(principal: Principal, service: DiagnosisService) -> str:
    return principal.org_id or service.ensure_default_org()


@router.post("/exceptions/{exception_id}/diagnose")
async def diagnose_exception(
    exception_id: str,
    request: Request,
    principal: Annotated[Principal, Depends(require(DIAGNOSE))],
) -> dict[str, Any]:
    """Diagnose one exception (pre-pass first, model fallback, quota-checked)."""
    service = get_diagnosis_service(request)
    org_id = _org_id(principal, service)
    outcomes = await service.diagnose_many(org_id, [exception_id])
    return outcomes[0].to_dict()


@router.post("/exceptions/diagnose")
async def diagnose_exceptions(
    body: DiagnoseBatchBody,
    request: Request,
    principal: Annotated[Principal, Depends(require(DIAGNOSE))],
) -> dict[str, Any]:
    """Diagnose a batch of exceptions (at most ``MAX_BATCH`` ids)."""
    service = get_diagnosis_service(request)
    org_id = _org_id(principal, service)
    outcomes = await service.diagnose_many(org_id, body.ids)
    return {"results": [outcome.to_dict() for outcome in outcomes]}
