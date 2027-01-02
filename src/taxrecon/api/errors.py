"""Exception classes and the API error envelope (plan 05 §6)."""

from __future__ import annotations

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_413_REQUEST_ENTITY_TOO_LARGE,
    HTTP_422_UNPROCESSABLE_ENTITY,
    HTTP_429_TOO_MANY_REQUESTS,
    HTTP_500_INTERNAL_SERVER_ERROR,
    HTTP_502_BAD_GATEWAY,
    HTTP_503_SERVICE_UNAVAILABLE,
    HTTP_504_GATEWAY_TIMEOUT,
)

from taxrecon.llm.redact import redact
from taxrecon.obs.logging import request_id_var


class TaxReconError(Exception):
    """Base class for domain errors surfaced with a stable code."""

    status_code = HTTP_400_BAD_REQUEST
    code = "bad_request"

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class IngestError(TaxReconError):
    status_code = HTTP_422_UNPROCESSABLE_ENTITY
    code = "ingest_rejected"


class UploadTooLargeError(TaxReconError):
    status_code = HTTP_413_REQUEST_ENTITY_TOO_LARGE
    code = "upload_too_large"


class StorageLimitReachedError(TaxReconError):
    status_code = HTTP_413_REQUEST_ENTITY_TOO_LARGE
    code = "storage_limit_reached"


class RunInProgressError(TaxReconError):
    """Another queued/running recon run exists for the organisation."""

    status_code = HTTP_409_CONFLICT
    code = "run_in_progress"


class ExceptionNotFoundError(TaxReconError):
    """One or more exception ids do not exist in the organisation."""

    status_code = HTTP_404_NOT_FOUND
    code = "exception_not_found"


class ForbiddenError(TaxReconError):
    """The caller's role lacks the required capability (plan 05 §11.1)."""

    status_code = HTTP_403_FORBIDDEN
    code = "forbidden"


class InvalidSettingsError(TaxReconError):
    status_code = HTTP_422_UNPROCESSABLE_ENTITY
    code = "invalid_settings"


class LocalModeUnavailableError(TaxReconError):
    status_code = HTTP_422_UNPROCESSABLE_ENTITY
    code = "local_mode_unavailable"


class InvalidBaseUrlError(TaxReconError):
    status_code = HTTP_422_UNPROCESSABLE_ENTITY
    code = "invalid_base_url"


class UnsupportedModelError(TaxReconError):
    status_code = HTTP_422_UNPROCESSABLE_ENTITY
    code = "unsupported_model"


class ModelUnavailableError(TaxReconError):
    status_code = HTTP_422_UNPROCESSABLE_ENTITY
    code = "model_unavailable"


class KeyUnreadableError(TaxReconError):
    """The stored key cannot be decrypted with the current master key."""

    status_code = HTTP_409_CONFLICT
    code = "key_unreadable"


_PROVIDER_TEST_STATUS = {
    "invalid_key": HTTP_422_UNPROCESSABLE_ENTITY,
    "api_key_missing": HTTP_422_UNPROCESSABLE_ENTITY,
    "invalid_base_url": HTTP_422_UNPROCESSABLE_ENTITY,
    "model_unavailable": HTTP_422_UNPROCESSABLE_ENTITY,
    "unsupported_model": HTTP_422_UNPROCESSABLE_ENTITY,
    "invalid_request": HTTP_422_UNPROCESSABLE_ENTITY,
    "invalid_response": HTTP_422_UNPROCESSABLE_ENTITY,
    "no_model_configured": HTTP_422_UNPROCESSABLE_ENTITY,
    "quota_exhausted": HTTP_429_TOO_MANY_REQUESTS,
    "rate_limited": HTTP_429_TOO_MANY_REQUESTS,
    "timeout": HTTP_504_GATEWAY_TIMEOUT,
    "network_error": HTTP_503_SERVICE_UNAVAILABLE,
    "provider_unavailable": HTTP_503_SERVICE_UNAVAILABLE,
}
PROVIDER_TEST_CODES = frozenset(_PROVIDER_TEST_STATUS) | frozenset(
    {"invalid_base_url", "provider_test_failed"}
)


class ProviderTestError(TaxReconError):
    """A failed live connection test with the provider's stable error code."""

    status_code = HTTP_502_BAD_GATEWAY
    code = "provider_test_failed"

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, object] | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message, details=details)
        self.code = code
        self.status_code = status_code or _PROVIDER_TEST_STATUS.get(code, HTTP_502_BAD_GATEWAY)


def error_response(
    status_code: int, code: str, message: str, details: object = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details,
                "request_id": request_id_var.get(),
            }
        },
    )


async def domain_error_handler(request: Request, exc: TaxReconError) -> JSONResponse:
    return error_response(exc.status_code, exc.code, exc.message, exc.details)


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Validation errors can echo the submitted input; scrub credentials before
    # returning them (e.g. a write-only api_key in a malformed settings body).
    return error_response(
        HTTP_422_UNPROCESSABLE_ENTITY,
        "validation_error",
        "Request validation failed",
        redact(exc.errors()),
    )


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = "not_found" if exc.status_code == HTTP_404_NOT_FOUND else "http_error"
    return error_response(exc.status_code, code, str(exc.detail))


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return error_response(
        HTTP_500_INTERNAL_SERVER_ERROR, "internal_error", "Unexpected server error"
    )
