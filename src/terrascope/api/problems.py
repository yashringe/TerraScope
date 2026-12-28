"""Errors in the Problem Details format (RFC 9457)."""

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from terrascope.api.models import Problem
from terrascope.domain.errors import (
    MissingDataError,
    NotFoundError,
    PermanentProviderError,
    QueueFullError,
    RunConflictError,
    UnusableValueError,
    VersionUnavailableError,
)
from terrascope.storage.catalogue import InvalidCursorError
from terrascope.storage.database import DatabaseUnavailableError

logger = logging.getLogger(__name__)

KNOWN_ERRORS: Mapping[type[Exception], tuple[HTTPStatus, str]] = {
    NotFoundError: (HTTPStatus.NOT_FOUND, "not_found"),
    RunConflictError: (HTTPStatus.CONFLICT, "conflict"),
    VersionUnavailableError: (HTTPStatus.CONFLICT, "version_unavailable"),
    MissingDataError: (HTTPStatus.CONFLICT, "data_missing"),
    QueueFullError: (HTTPStatus.TOO_MANY_REQUESTS, "queue_full"),
    PermanentProviderError: (HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_request"),
    UnusableValueError: (HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_request"),
    InvalidCursorError: (HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_cursor"),
}


class ApiError(Exception):
    """An error that only exists at the HTTP level, such as a missing key."""

    def __init__(self, status: HTTPStatus, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code


def respond(
    status: HTTPStatus, code: str, detail: str, errors: list[dict[str, Any]] | None = None
) -> JSONResponse:
    """Build an error response."""
    problem = Problem(title=status.phrase, status=status, detail=detail, code=code, errors=errors)
    headers = {"WWW-Authenticate": "Bearer"} if status == HTTPStatus.UNAUTHORIZED else None
    return JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=status,
        headers=headers,
        media_type="application/problem+json",
    )


def install(app: FastAPI) -> None:
    """Register the handlers."""
    for kind, (status, code) in KNOWN_ERRORS.items():

        def handle(
            _: Request, error: Exception, status: HTTPStatus = status, code: str = code
        ) -> JSONResponse:
            return respond(status, code, str(error))

        app.add_exception_handler(kind, handle)

    @app.exception_handler(ApiError)
    def api_error(_: Request, error: ApiError) -> JSONResponse:
        return respond(error.status, error.code, str(error))

    @app.exception_handler(RequestValidationError)
    def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # The rejected input is left out, because it may be large or hold a secret.
        errors = [
            {"field": ".".join(str(part) for part in item["loc"]), "message": item["msg"]}
            for item in error.errors()
        ]
        detail = "the request is not valid"
        return respond(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_request", detail, errors)

    @app.exception_handler(HTTPException)
    def http_error(_: Request, error: HTTPException) -> JSONResponse:
        status = HTTPStatus(error.status_code)
        return respond(status, status.name.lower(), str(error.detail))

    @app.exception_handler(DatabaseUnavailableError)
    def no_database(_: Request, error: Exception) -> JSONResponse:
        logger.error("database unavailable: %s", type(error).__name__)
        detail = "the database cannot be reached"
        return respond(HTTPStatus.SERVICE_UNAVAILABLE, "database_unavailable", detail)

    @app.exception_handler(Exception)
    def unexpected(_: Request, __: Exception) -> JSONResponse:
        # The server logs the traceback. The client learns nothing about the internals.
        detail = "an unexpected error occurred"
        return respond(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", detail)
