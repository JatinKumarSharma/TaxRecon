"""Health router (P0-02; readiness added with the P0-09 hosting spike)."""

from __future__ import annotations

from fastapi import APIRouter, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from taxrecon import __version__
from taxrecon.config import get_settings
from taxrecon.db.engine import make_engine

router = APIRouter()


@router.get("/health")
def health() -> dict[str, str]:
    settings = get_settings()
    return {"status": "ok", "version": __version__, "edition": settings.edition}


@router.get("/ready")
def ready(response: Response) -> dict[str, str]:
    """Readiness: the configured database is reachable (plan 05 P0-09 / §6.1)."""
    settings = get_settings()
    if not settings.database_url:
        response.status_code = 503
        return {"status": "not_ready", "db": "not_configured"}
    engine = make_engine(settings.database_url)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        response.status_code = 503
        return {"status": "not_ready", "db": "unavailable"}
    finally:
        engine.dispose()
    return {"status": "ok", "db": "ok"}
