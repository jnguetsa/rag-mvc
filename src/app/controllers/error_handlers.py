"""Traduction des erreurs métier en réponses HTTP (rôle du contrôleur)."""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.errors import (
    AuthenticationError,
    ConflictError,
    DomainError,
    EmptyDocumentError,
    ExtractionError,
    FileTooLargeError,
    ForbiddenError,
    InvalidInputError,
    LLMUnavailableError,
    NotFoundError,
    RateLimitedError,
    RightsUnavailableError,
    UnsupportedMediaTypeError,
)

logger = logging.getLogger(__name__)

_STATUS: dict[type[DomainError], int] = {
    InvalidInputError: 400,
    AuthenticationError: 401,
    ForbiddenError: 403,
    NotFoundError: 404,
    ConflictError: 409,
    FileTooLargeError: 413,
    UnsupportedMediaTypeError: 415,
    EmptyDocumentError: 422,
    ExtractionError: 422,
    RateLimitedError: 429,
    LLMUnavailableError: 503,
    RightsUnavailableError: 503,
}


def status_for(exc: DomainError) -> int:
    for cls in type(exc).__mro__:
        if cls in _STATUS:
            return _STATUS[cls]
    return 400


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        status = status_for(exc)
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
        if isinstance(exc, RateLimitedError):
            headers = {"Retry-After": str(exc.retry_after)}
        return JSONResponse(
            {"error": type(exc).__name__, "detail": str(exc)}, status_code=status, headers=headers
        )

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Jamais de trace ni de message interne côté client.
        logger.exception("Erreur non gérée sur %s %s", request.method, request.url.path)
        return JSONResponse(
            {"error": "InternalError", "detail": "Erreur interne."}, status_code=500
        )
