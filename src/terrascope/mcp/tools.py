"""The tools and resources, without any knowledge of the protocol.

The calculations come from the registry of operations, so their inputs and results are the same as
in the API. Nothing here can download data, delete anything or use the assistant.
"""

import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import anyio
from anyio.to_thread import run_sync
from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from terrascope.analytics.operations import OPERATIONS, Inputs, Operation
from terrascope.analytics.study import STATIONS, PanelInputs
from terrascope.api import models as api
from terrascope.assistant.facts import describe_result
from terrascope.assistant.periods import describe_period
from terrascope.assistant.state import Step
from terrascope.assistant.words import PlaceKind, StationInfo, find_place
from terrascope.domain.errors import NotFoundError
from terrascope.domain.geography import Point, Region
from terrascope.domain.lifecycle import FINAL_RUN_STATUSES, RunStatus
from terrascope.domain.periods import DatePeriod
from terrascope.mcp.models import (
    DatasetName,
    DatasetQuery,
    Outcome,
    Panel,
    RunName,
    State,
    Station,
    StationQuery,
    Stations,
    StoredData,
)
from terrascope.reference import states
from terrascope.services.analysis import KIND
from terrascope.services.bench import SystemBench
from terrascope.services.system import System

LONGEST_WAIT = 15.0
"""A program that calls a tool often gives up after a minute, so this stays well below."""

POLL = 0.25
MAX_STATIONS = 20
MAX_RESULT = 20_000
"""Characters. A study of Germany has more than 80,000, which would fill the memory of a model."""

LEFT_OUT = frozenset({"mean"})
"""``statistics`` gives the same mean with its uncertainty."""

_RUNS = "terrascope://runs/"
_DATASETS = "terrascope://datasets/"


@dataclass(frozen=True, slots=True)
class Tool:
    """One tool with its typed arguments and answer."""

    name: str
    description: str
    arguments: type[BaseModel]
    answer: type[BaseModel]
    perform: Callable[[Any], Awaitable[BaseModel]]
    starts_run: bool = False

    def input_schema(self) -> dict[str, Any]:
        """Return the schema of the arguments. The name of the tool replaces ``operation``."""
        schema = self.arguments.model_json_schema()
        schema["properties"].pop("operation", None)
        return schema

    def output_schema(self) -> dict[str, Any]:
        """Return the schema of the answer."""
        return self.answer.model_json_schema(mode="serialization")

    def read(self, arguments: dict[str, Any]) -> BaseModel:
        """Check the arguments.

        Raises:
            ValidationError: If they do not fit.
        """
        return self.arguments.model_validate_json(json.dumps(arguments))


class Toolbox:
    """Everything that a connected program can use.

    Args:
        system: The running installation.
        longest_wait: Seconds to wait for a calculation before returning its run.
    """

    def __init__(self, system: System, longest_wait: float = LONGEST_WAIT) -> None:
        self._system = system
        self._longest_wait = longest_wait
        tools = [
            Tool(
                "search_datasets",
                "List the datasets with their variables, licences and extent.",
                DatasetQuery,
                api.Datasets,
                self._search_datasets,
            ),
            Tool(
                "get_dataset_metadata",
                "Return one dataset with its origin, licence and extent.",
                DatasetName,
                api.Dataset,
                self._get_dataset,
            ),
            Tool(
                "find_stations",
                "Find the weather stations of a place and the IDs that the calculations need."
                " For questions about Germany as a whole, use the panel in the answer.",
                StationQuery,
                Stations,
                self._find_stations,
            ),
            *(
                self._calculation(operation)
                for operation in OPERATIONS.values()
                if operation.name not in LEFT_OUT
            ),
            Tool(
                "get_run",
                "Return the state and the result of a calculation that was started before.",
                RunName,
                Outcome[BaseModel],
                self._get_run,
            ),
        ]
        self.tools = {tool.name: tool for tool in tools}

    def _calculation(self, operation: Operation) -> Tool:
        async def perform(inputs: Inputs) -> BaseModel:
            run_id = await run_sync(self._system.analysis.submit, inputs)
            return await self._follow(run_id)

        return Tool(
            operation.name,
            f"{operation.summary}. Starts a calculation and waits up to {self._longest_wait:.0f}"
            " seconds for it.",
            operation.inputs,
            Outcome[operation.result],  # type: ignore[name-defined]
            perform,
            starts_run=True,
        )

    async def _search_datasets(self, query: DatasetQuery) -> BaseModel:
        items = await run_sync(self._system.catalogue.datasets, query.variable)
        return api.Datasets.model_validate({"items": items})

    async def _get_dataset(self, query: DatasetName) -> BaseModel:
        record = await run_sync(self._system.catalogue.dataset, query.dataset_id)
        return api.Dataset.model_validate(record)

    async def _find_stations(self, query: StationQuery) -> BaseModel:
        return await run_sync(self._look_up, query.place)

    def _look_up(self, name: str) -> Stations:
        bench = self._system.bench()
        place = find_place(name, name, bench.stations())
        # Stations with data come first. The sorting keeps the order within both groups.
        ranked = sorted(place.stations, key=lambda s: bench.station_period(STATIONS, s) is None)
        found = [_describe_station(bench, station) for station in ranked[:MAX_STATIONS]]
        if place.kind is PlaceKind.COUNTRY:
            message = "Use the panel for Germany as a whole, or name a city or a state."
        elif place.kind is PlaceKind.PART:
            message = "Parts of Germany are not supported. Name a city or a state."
        elif not found:
            message = "No station is known for this place. TerraScope has only German stations."
        elif not any(station.data for station in found):
            message = "No data has been downloaded for these stations. Only the user can do that."
        else:
            message = f"Matching stations: {len(place.stations)}"
        return Stations(
            message=message,
            panel=_describe_panel(bench),
            total=len(place.stations),
            stations=found,
            states=[
                _describe_state(bench, region)
                for region in states().values()
                if region.name in {place.name, *(station.state for station in found)}
            ],
        )

    async def _get_run(self, query: RunName) -> BaseModel:
        return await self._follow(query.run_id)

    async def _follow(self, run_id: UUID) -> BaseModel:
        """Wait until a calculation ends, but not for too long."""
        deadline = anyio.current_time() + self._longest_wait
        while True:
            run = await run_sync(self._system.catalogue.run, run_id)
            if run["kind"] != KIND:
                raise NotFoundError(f"run {run_id} is not a calculation")
            if run["status"] in FINAL_RUN_STATUSES or anyio.current_time() >= deadline:
                return await run_sync(self._describe_run, run)
            await anyio.sleep(POLL)

    def _describe_run(self, run: dict[str, Any]) -> BaseModel:
        operation = OPERATIONS[run["parameters"]["operation"]]
        values: dict[str, Any] = {
            "run_id": run["id"],
            "status": run["status"],
            "message": self._explain(run),
            "summary": [],
            "limitations": [],
            "sources": [],
            "result": None,
            "result_uri": None,
        }
        if run["result"] is not None:
            values["result_uri"] = f"{_RUNS}{run['id']}/result"
            values["sources"] = self._system.analysis.attributions(run["id"])
            if len(json.dumps(run["result"])) <= MAX_RESULT:
                values["result"] = run["result"]
            else:
                values["message"] += " The complete result is large, so read result_uri for it."
            if operation.name not in LEFT_OUT:
                step = Step(
                    operation=operation.name,
                    inputs=run["parameters"],
                    title=_title(operation, run["parameters"]),
                )
                findings = describe_result(step, run["result"])
                values |= {"summary": findings.lines, "limitations": findings.limitations}
        return Outcome[operation.result].model_validate(values)  # type: ignore[name-defined]

    def _explain(self, run: dict[str, Any]) -> str:
        match RunStatus(run["status"]):
            case RunStatus.SUCCEEDED:
                return "The calculation has ended."
            case RunStatus.INSUFFICIENT_DATA:
                return "There is too little data for a result. The summary says why."
            case RunStatus.FAILED:
                return f"The calculation failed: {run['error']}"
            case RunStatus.CANCELLED:
                return "Somebody cancelled the calculation."
            case _:
                if self._system.statistics().workers == 0:
                    return "No worker is running. The user has to start one: terrascope worker"
                return "The calculation is not finished. Call get_run with this run_id."

    # Resources

    def datasets(self) -> list[api.Dataset]:
        """Return the datasets, which are also resources."""
        return [api.Dataset.model_validate(item) for item in self._system.catalogue.datasets()]

    def read_resource(self, uri: str) -> str:
        """Return the JSON text of a resource.

        Raises:
            NotFoundError: If there is no such resource.
        """
        document: Any = None
        if uri.startswith(_DATASETS):
            name = uri.removeprefix(_DATASETS)
            document = api.Dataset.model_validate(self._system.catalogue.dataset(name))
        elif uri.startswith(_RUNS):
            name, _, part = uri.removeprefix(_RUNS).partition("/")
            document = self._read_run(name, part)
        if document is None:
            raise NotFoundError("there is no such resource")
        return json.dumps(to_jsonable_python(document), ensure_ascii=False)

    def _read_run(self, name: str, part: str) -> Any:
        try:
            run_id = UUID(name)
        except ValueError:
            return None
        if part == "provenance":
            return api.Provenance.model_validate(self._system.provenance.of_run(run_id))
        if part == "result":
            run = self._system.catalogue.run(run_id)
            return run["result"] if run["kind"] == KIND else None
        return None


def dataset_uri(dataset: api.Dataset) -> str:
    """Return the address of a dataset."""
    return f"{_DATASETS}{dataset.id}"


TEMPLATES = {
    f"{_DATASETS}{{dataset_id}}": "Origin, licence and extent of a dataset",
    f"{_RUNS}{{run_id}}/provenance": "Inputs, software and original downloads behind a run",
    f"{_RUNS}{{run_id}}/result": "The complete result of a calculation",
}


def _describe_station(bench: SystemBench, station: StationInfo) -> Station:
    return Station(
        location_id=station.location_id,
        name=station.name,
        state=station.state,
        data=_describe_data(bench, station),
    )


def _describe_state(bench: SystemBench, region: Region) -> State:
    # The version is found by the ID. The position is not used.
    place = StationInfo(region.region_id, region.name, region.name, Point(51.0, 10.0))
    return State(location_id=region.region_id, name=region.name, data=_describe_data(bench, place))


def _describe_data(bench: SystemBench, station: StationInfo) -> list[StoredData]:
    data = []
    for dataset in bench.datasets():
        period = bench.station_period(dataset.dataset_id, station)
        version_id = period and bench.find_version(dataset.dataset_id, station, period)
        if period and version_id:
            data.append(
                StoredData(
                    dataset_id=dataset.dataset_id,
                    version_id=version_id,
                    start=period.start,
                    end=period.end,
                )
            )
    return data


def _describe_panel(bench: SystemBench) -> Panel | None:
    panel_id = bench.panel_id()
    if panel_id is None:
        return None
    period = bench.panel_period(STATIONS)
    return Panel(panel_id=panel_id, start=period and period.start, end=period and period.end)


def _title(operation: Operation, parameters: dict[str, Any]) -> str:
    inputs: Any = operation.inputs.model_validate(parameters)
    period = describe_period(DatePeriod(inputs.start, inputs.end))
    if isinstance(inputs, PanelInputs):
        return f"{operation.name} in Germany, {period}"
    if operation.name == "correlation":
        series: Iterable[Any] = (inputs.first, inputs.second)
        names = " and ".join(f"{s.variable} at {s.location_id}" for s in series)
        return f"Correlation of {names}, {period}"
    return f"{inputs.variable} at station {inputs.location_id}, {period}"
