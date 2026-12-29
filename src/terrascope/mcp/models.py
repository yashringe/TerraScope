"""What the tools take and return, where the API has no model for it."""

from datetime import date
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from terrascope.domain.lifecycle import RunStatus


class DatasetQuery(BaseModel):
    """Which datasets to list."""

    model_config = ConfigDict(extra="forbid")

    variable: str | None = Field(
        default=None,
        max_length=64,
        description="Only datasets with this variable",
        examples=["air_temperature_mean"],
    )


class DatasetName(BaseModel):
    """One dataset."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: str = Field(max_length=64, examples=["dwd-daily-kl"])


class StationQuery(BaseModel):
    """Where to look for data."""

    model_config = ConfigDict(extra="forbid")

    place: str = Field(
        min_length=1,
        max_length=100,
        description="City, state or station ID in Germany, or Germany itself",
        examples=["Marburg", "03164", "Bavaria", "Germany"],
    )


class RunName(BaseModel):
    """One run."""

    model_config = ConfigDict(extra="forbid")

    run_id: UUID


class StoredData(BaseModel):
    """Data of one station, ready to be used."""

    dataset_id: str
    version_id: UUID = Field(description="Pass this to a calculation")
    start: date = Field(description="First day")
    end: date = Field(description="Day after the last day")


class Station(BaseModel):
    """A weather station."""

    location_id: str = Field(description="Pass this to a calculation")
    name: str
    state: str
    data: list[StoredData] = Field(description="Empty if nothing has been downloaded")


class State(BaseModel):
    """A German state, for which there can be values from satellite images."""

    location_id: str = Field(description="Pass this to a calculation")
    name: str
    data: list[StoredData] = Field(description="Empty if nothing has been downloaded")


class Panel(BaseModel):
    """The stations that together stand for Germany."""

    panel_id: UUID = Field(description="Pass this to regional_change or anomalies")
    start: date | None = Field(description="First day that all its stations have")
    end: date | None = Field(description="Day after the last day that all its stations have")


class Stations(BaseModel):
    """The stations that match a place."""

    message: str
    panel: Panel | None = Field(description="For questions about Germany as a whole")
    total: int = Field(description="Matching stations. The list can be shorter")
    stations: list[Station]
    states: list[State] = Field(description="The states of these stations, for vegetation_index")


class Outcome[Result: BaseModel](BaseModel):
    """The state of a calculation, and its result when it has ended."""

    run_id: UUID = Field(description="Pass this to get_run while the status is not final")
    status: RunStatus
    message: str = Field(description="What the status means, and what to do next")
    summary: list[str] = Field(description="The result in sentences")
    limitations: list[str] = Field(description="Tell the user about these")
    sources: list[str] = Field(description="The licence requires naming them with the result")
    result: Result | None = Field(description="Null if it is not ready, or too large to send here")
    result_uri: str | None = Field(description="Resource with the complete result")


class InvalidParameter(BaseModel):
    """A parameter that cannot be used."""

    name: str
    message: str


class ToolFailure(BaseModel):
    """Why a tool could not do its work. ``code`` is the same as in the API."""

    code: str
    message: str
    missing_parameters: list[str] = Field(default=[])
    invalid_parameters: list[InvalidParameter] = Field(default=[])
