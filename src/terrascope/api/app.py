"""The application and its routes."""

import hmac
from collections.abc import Callable
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from terrascope.analytics.operations import OPERATIONS, Inputs
from terrascope.api import metrics, models, problems
from terrascope.api.problems import ApiError
from terrascope.domain.lifecycle import RunStatus
from terrascope.domain.variables import VARIABLES
from terrascope.services import execution
from terrascope.services.system import System
from terrascope.storage.database import DatabaseUnavailableError, is_current

MAX_BODY_BYTES = 64 * 1024

Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=200)]
IdempotencyKey = Annotated[str | None, Header(min_length=1, max_length=200)]


def create_app(system: System, api_key: SecretStr | None) -> FastAPI:
    """Create the application.

    Args:
        system: The installation to serve.
        api_key: Needed for every request that changes something. None allows only reading.
    """
    app = FastAPI(
        title="TerraScope",
        summary="Validated environmental observations with their provenance",
        docs_url="/docs",
        redoc_url=None,
        responses={"4XX": {"model": models.Problem}, "5XX": {"model": models.Problem}},
    )
    problems.install(app)
    app.add_middleware(BodyLimit, max_bytes=MAX_BODY_BYTES)
    app.include_router(_reading(system), prefix="/api/v1")
    app.include_router(
        _writing(system), prefix="/api/v1", dependencies=[Depends(_key_check(api_key))]
    )

    @app.get("/metrics", include_in_schema=False)
    def read_metrics() -> Response:
        return Response(metrics.render(system.statistics), media_type="text/plain; version=0.0.4")

    return app


def _reading(system: System) -> APIRouter:
    router = APIRouter()
    catalogue = system.catalogue

    @router.get("/variables", tags=["catalogue"])
    def list_variables() -> models.Variables:
        """List the canonical variables and their units."""
        return models.Variables.model_validate(
            {
                "items": [
                    {"name": v.name, "unit": v.unit, "kind": v.kind} for v in VARIABLES.values()
                ]
            }
        )

    @router.get("/datasets", tags=["catalogue"])
    def list_datasets() -> models.Datasets:
        """List the datasets with their licences and extent."""
        return models.Datasets.model_validate({"items": catalogue.datasets()})

    @router.get("/datasets/{dataset_id}", tags=["catalogue"])
    def get_dataset(dataset_id: str) -> models.Dataset:
        """Return one dataset."""
        return models.Dataset.model_validate(catalogue.dataset(dataset_id))

    @router.get("/datasets/{dataset_id}/versions", tags=["catalogue"])
    def list_versions(dataset_id: str, limit: Limit = 20, cursor: Cursor = None) -> models.Versions:
        """List the ready versions of a dataset, newest first."""
        page = catalogue.versions(dataset_id, limit, cursor)
        return models.Versions.model_validate(
            {"items": page.items, "next_cursor": page.next_cursor}
        )

    @router.get("/dataset-versions/{version_id}", tags=["catalogue"])
    def get_version(version_id: UUID) -> models.VersionDetail:
        """Return one version with its files and origin."""
        return models.VersionDetail.model_validate(catalogue.version(version_id))

    @router.get("/runs", tags=["runs"])
    def list_runs(
        limit: Limit = 20, cursor: Cursor = None, status: RunStatus | None = None
    ) -> models.Runs:
        """List runs, newest first."""
        page = catalogue.runs(limit, cursor, status)
        return models.Runs.model_validate({"items": page.items, "next_cursor": page.next_cursor})

    @router.get("/runs/{run_id}", tags=["runs"])
    def get_run(run_id: UUID) -> models.RunDetail:
        """Return the status of a run and all its attempts."""
        return models.RunDetail.model_validate(catalogue.run(run_id))

    @router.get("/runs/{run_id}/provenance", tags=["provenance"])
    def get_run_provenance(run_id: UUID) -> models.Provenance:
        """Return the inputs, software and original downloads behind a run."""
        return models.Provenance.model_validate(system.provenance.of_run(run_id))

    @router.get("/dataset-versions/{version_id}/provenance", tags=["provenance"])
    def get_version_provenance(version_id: UUID) -> models.Provenance:
        """Return the provenance of the run that created a version."""
        return models.Provenance.model_validate(system.provenance.of_version(version_id))

    @router.get("/operations", tags=["catalogue"])
    def list_operations() -> models.Operations:
        """List the available calculations and their schemas."""
        items = [
            models.Operation(
                name=operation.name,
                summary=operation.summary,
                inputs=operation.inputs.model_json_schema(),
                result=operation.result.model_json_schema(),
            )
            for operation in OPERATIONS.values()
        ]
        return models.Operations(items=items)

    @router.get("/health/live", tags=["health"])
    def live() -> models.Health:
        """Tell whether the process responds. It checks nothing else."""
        return models.Health(status="ok", problems=[], workers=None)

    @router.get("/health/ready", tags=["health"], response_model=models.Health)
    def ready() -> JSONResponse:
        """Tell whether requests can be answered. No worker is not a problem of the API."""
        found, workers = [], None
        try:
            if is_current(system.engine):
                workers = system.statistics().workers
            else:
                found.append("the database is not up to date")
        except DatabaseUnavailableError:
            found.append("the database cannot be reached")
        if not system.files.curated.is_dir():
            found.append("the storage directory is missing")
        health = models.Health(
            status="unavailable" if found else "ok", problems=found, workers=workers
        )
        status = HTTPStatus.SERVICE_UNAVAILABLE if found else HTTPStatus.OK
        return JSONResponse(health.model_dump(), status_code=status)

    return router


def _writing(system: System) -> APIRouter:
    router = APIRouter()

    @router.post("/ingestions", tags=["runs"], status_code=HTTPStatus.ACCEPTED)
    def start_ingestion(
        body: models.IngestionRequest, response: Response, idempotency_key: IdempotencyKey = None
    ) -> models.RunDetail:
        """Queue an ingestion.

        A request repeated with the same Idempotency-Key returns the original run.
        """
        run_id = system.ingestion.submit(body.to_domain(), idempotency_key)
        response.headers["Location"] = f"/api/v1/runs/{run_id}"
        return models.RunDetail.model_validate(system.catalogue.run(run_id))

    @router.post("/runs", tags=["runs"], status_code=HTTPStatus.ACCEPTED)
    def start_analysis(
        body: Inputs, response: Response, idempotency_key: IdempotencyKey = None
    ) -> models.RunDetail:
        """Queue a calculation. The run contains the result when it has ended."""
        run_id = system.analysis.submit(body, idempotency_key)
        response.headers["Location"] = f"/api/v1/runs/{run_id}"
        return models.RunDetail.model_validate(system.catalogue.run(run_id))

    @router.post("/runs/{run_id}/cancellation", tags=["runs"], status_code=HTTPStatus.ACCEPTED)
    def cancel_run(run_id: UUID) -> models.RunDetail:
        """Cancel a waiting run, or ask a running one to stop at its next checkpoint."""
        execution.cancel(system.engine, run_id)
        return models.RunDetail.model_validate(system.catalogue.run(run_id))

    return router


def _key_check(
    api_key: SecretStr | None,
) -> Callable[[HTTPAuthorizationCredentials | None], None]:
    """Build the check that protects every writing route."""
    scheme = HTTPBearer(auto_error=False, description="The value of TERRASCOPE_API_KEY")
    expected = api_key.get_secret_value().encode() if api_key else None

    def check(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(scheme)],
    ) -> None:
        if expected is None:
            detail = "this server has no API key, so it only allows reading"
            raise ApiError(HTTPStatus.FORBIDDEN, "read_only", detail)
        given = credentials.credentials.encode() if credentials else b""
        # The comparison takes equally long for every wrong key, so its time reveals nothing.
        if not hmac.compare_digest(given, expected):
            raise ApiError(
                HTTPStatus.UNAUTHORIZED, "invalid_key", "the API key is missing or wrong"
            )

    return check


class BodyLimit:
    """Rejects large request bodies while they arrive, whatever length they claim to have."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one request."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return
            body += message.get("body", b"")
            if len(body) > self._max_bytes:
                detail = f"the request body exceeds {self._max_bytes} bytes"
                status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE
                await problems.respond(status, "body_too_large", detail)(scope, receive, send)
                return
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self._app(scope, replay, send)
