"""FastAPI application entry point (plan 05 §P0-02)."""

from __future__ import annotations

import os

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from taxrecon import __version__
from taxrecon.api.errors import (
    TaxReconError,
    domain_error_handler,
    http_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from taxrecon.api.middleware import RequestIdMiddleware
from taxrecon.api.routers import demo, exceptions, health, reconcile, runs, snapshots
from taxrecon.api.routers import settings as settings_routes
from taxrecon.config import get_settings
from taxrecon.obs.logging import setup_logging


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)
    app = FastAPI(title="TaxRecon", version=__version__)
    app.add_middleware(RequestIdMiddleware)
    app.add_exception_handler(TaxReconError, domain_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, http_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, unhandled_error_handler)
    app.include_router(health.router, prefix="/api/v1", tags=["health"])
    app.include_router(reconcile.router, prefix="/api/v1", tags=["reconcile"])
    if not os.environ.get("VERCEL"):
        # The stateless Vercel demo has no database and no writable data dir, so
        # the DB-backed routes (snapshot store P1-02, runs P1-07) are not
        # registered there. The hosted edition (Render/Neon) and self-host keep
        # them.
        app.include_router(snapshots.router, prefix="/api/v1", tags=["snapshots"])
        app.include_router(runs.router, prefix="/api/v1", tags=["runs"])
        app.include_router(exceptions.router, prefix="/api/v1", tags=["exceptions"])
        app.include_router(settings_routes.router, prefix="/api/v1", tags=["settings"])
    app.include_router(demo.router, prefix="/api/v1", tags=["demo"])
    return app


app = create_app()
