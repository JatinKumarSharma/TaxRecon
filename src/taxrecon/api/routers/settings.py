"""AI model settings endpoints (plan 05 §6.7, P2-06)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from taxrecon.api.deps import Principal, require
from taxrecon.config import get_settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.services.ai_settings import (
    AIFallbackInput,
    AISettingsInput,
    AISettingsService,
    AITestInput,
)
from taxrecon.services.permissions import SETTINGS_AI, SETTINGS_AI_VIEW

router = APIRouter()

Mode = Literal["api", "local", "engine_only"]


class AIFallbackBody(BaseModel):
    """Optional second provider used when the active one fails (doc 03 §2)."""

    model_config = ConfigDict(extra="forbid")

    mode: Mode | None = None
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = Field(default=None, repr=False)


class AISettingsBody(BaseModel):
    """``PUT /settings/ai`` body. ``api_key`` is write-only."""

    model_config = ConfigDict(extra="forbid")

    mode: Mode
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = Field(default=None, repr=False)
    monthly_cap_usd: float | None = None
    fallback: AIFallbackBody | None = None


class AITestBody(BaseModel):
    """Optional overrides for ``POST /settings/ai/test`` (defaults to stored)."""

    model_config = ConfigDict(extra="forbid")

    mode: Mode | None = None
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = Field(default=None, repr=False)


def get_ai_settings_service(request: Request) -> AISettingsService:
    """Return the app's AI settings service, creating it lazily on first use."""
    existing = getattr(request.app.state, "ai_settings_service", None)
    if isinstance(existing, AISettingsService):
        return existing
    settings = get_settings()
    engine = make_engine(settings.database_url, data_dir=settings.data_dir)
    service = AISettingsService(create_session_factory(engine), settings)
    request.app.state.ai_settings_service = service
    return service


def _org_id(principal: Principal, service: AISettingsService) -> str:
    return principal.org_id or service.ensure_default_org()


@router.get("/settings/ai")
def get_ai_settings(
    request: Request,
    principal: Annotated[Principal, Depends(require(SETTINGS_AI_VIEW))],
) -> dict[str, Any]:
    """Return the organisation's AI settings, usage and platform allowance."""
    service = get_ai_settings_service(request)
    return service.get_settings(_org_id(principal, service))


@router.put("/settings/ai")
def put_ai_settings(
    body: AISettingsBody,
    request: Request,
    principal: Annotated[Principal, Depends(require(SETTINGS_AI))],
) -> dict[str, Any]:
    """Set mode, provider, write-only key, model, spend cap and fallback."""
    service = get_ai_settings_service(request)
    payload = AISettingsInput(
        mode=body.mode,
        provider=body.provider,
        model=body.model,
        base_url=body.base_url,
        api_key=body.api_key,
        monthly_cap_usd=body.monthly_cap_usd,
        fallback=(
            None
            if body.fallback is None
            else AIFallbackInput(
                mode=body.fallback.mode,
                provider=body.fallback.provider,
                model=body.fallback.model,
                base_url=body.fallback.base_url,
                api_key=body.fallback.api_key,
            )
        ),
    )
    return service.put_settings(_org_id(principal, service), payload)


@router.delete("/settings/ai/key")
def delete_ai_key(
    request: Request,
    principal: Annotated[Principal, Depends(require(SETTINGS_AI))],
) -> dict[str, Any]:
    """Forget the stored provider key (active and fallback)."""
    service = get_ai_settings_service(request)
    return service.delete_key(_org_id(principal, service))


@router.post("/settings/ai/test")
async def test_ai_connection(
    request: Request,
    principal: Annotated[Principal, Depends(require(SETTINGS_AI))],
    body: AITestBody | None = None,
) -> dict[str, Any]:
    """Make one minimal live call and report a distinct code on failure."""
    service = get_ai_settings_service(request)
    override = (
        None
        if body is None
        else AITestInput(
            mode=body.mode,
            provider=body.provider,
            model=body.model,
            base_url=body.base_url,
            api_key=body.api_key,
        )
    )
    return await service.test_connection(_org_id(principal, service), override)


@router.post("/settings/ai/smoke")
async def smoke_ai_settings(
    request: Request,
    principal: Annotated[Principal, Depends(require(SETTINGS_AI))],
) -> dict[str, Any]:
    """Run the 10-case smoke check and store a ``model_checks`` row."""
    service = get_ai_settings_service(request)
    return await service.run_smoke(_org_id(principal, service))


@router.get("/settings/ai/models")
async def list_ai_models(
    request: Request,
    principal: Annotated[Principal, Depends(require(SETTINGS_AI_VIEW))],
) -> dict[str, Any]:
    """Registry entries with tiers plus self-host local discovery results."""
    service = get_ai_settings_service(request)
    _org_id(principal, service)
    return await service.list_models()
