"""Which tools another program is offered, and what they accept."""

import json
from typing import Any
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from terrascope.analytics.operations import OPERATIONS
from terrascope.mcp.tools import Toolbox

TOOLBOX = Toolbox(Mock())
CALCULATIONS = {name: OPERATIONS[name] for name in OPERATIONS if name != "mean"}


def test_nothing_that_downloads_or_deletes_is_offered() -> None:
    others = {"search_datasets", "get_dataset_metadata", "find_stations", "get_run"}
    assert set(TOOLBOX.tools) == others | set(CALCULATIONS)


@pytest.mark.parametrize("name", CALCULATIONS)
def test_a_calculation_has_the_parameters_of_the_api(name: str) -> None:
    schema = TOOLBOX.tools[name].input_schema()
    original = CALCULATIONS[name].inputs.model_json_schema()
    del original["properties"]["operation"]
    assert schema == original
    assert schema["additionalProperties"] is False
    assert "operation" not in schema.get("required", [])


@pytest.mark.parametrize("name", CALCULATIONS)
def test_the_answer_contains_the_result_of_the_api(name: str) -> None:
    result = CALCULATIONS[name].result.model_json_schema(mode="serialization")
    schema = TOOLBOX.tools[name].output_schema()
    assert schema["$defs"][CALCULATIONS[name].result.__name__]["properties"].keys() == (
        result["properties"].keys()
    )


def test_every_tool_and_its_parameters_are_explained() -> None:
    for tool in TOOLBOX.tools.values():
        assert tool.description
        assert tool.input_schema()["type"] == tool.output_schema()["type"] == "object"


@pytest.mark.parametrize(
    "arguments",
    [
        {"operation": "mean"},
        {"unknown": 1},
        {"version_id": "../../etc/passwd"},
        {"start": 5},
        {"location_id": ["a"]},
    ],
)
def test_arguments_are_checked_as_in_the_api(arguments: dict[str, Any]) -> None:
    valid = {
        "version_id": "d373b279-29ca-45a9-824e-d027ba4cfae2",
        "location_id": "dwd:00123",
        "variable": "air_temperature_mean",
        "start": "2015-01-01",
        "end": "2021-01-01",
    }
    tool = TOOLBOX.tools["statistics"]
    assert json.loads(tool.read(valid).model_dump_json())["location_id"] == "dwd:00123"
    with pytest.raises(ValidationError):
        tool.read(valid | arguments)
