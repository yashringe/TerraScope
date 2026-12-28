"""The assistant with scripted models: what happens if a model is wrong, lazy or hostile."""

import json
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

import httpx
import pytest

from terrascope.assistant.answer import fill, find_faults, mark_values
from terrascope.assistant.chat import MAX_BYTES, ChatModel, Reply
from terrascope.assistant.facts import Fact, describe_result, number
from terrascope.assistant.proposal import Proposal
from terrascope.assistant.reader import (
    BudgetError,
    ModelReader,
    Purpose,
    UnreadableAnswerError,
    simplify,
)
from terrascope.assistant.rules import RuleReader
from terrascope.assistant.state import Ask, Message, State, Status, Step
from terrascope.assistant.words import StationInfo
from terrascope.assistant.workflow import Workflow, receive
from terrascope.domain.errors import PermanentProviderError, TransientProviderError
from terrascope.evaluation.measure import Usage
from terrascope.evaluation.world import TODAY, SyntheticBench

QUESTION = "Did it get warmer in Potsdam from 1991 to 2020?"


def today() -> date:
    return TODAY


def step(task: str = "change", **changes: Any) -> dict[str, Any]:
    """What a good model marks in ``QUESTION``."""
    return {
        "task": task,
        "task_words": "get warmer",
        "variables": [{"name": "temperature", "words": "warmer"}],
        "place_words": ["Potsdam"],
        "period_words": "from 1991 to 2020",
    } | changes


class ScriptedModel:
    """Gives prepared replies and remembers what it was asked."""

    name = "scripted"

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.seen: list[str] = []

    def complete(self, instructions: str, content: str, shape: dict[str, Any]) -> Reply:  # noqa: ARG002
        assert shape["additionalProperties"] is False
        self.seen.append(content)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Reply(reply if isinstance(reply, str) else json.dumps(reply), 100, 10)


def talk(
    model: ScriptedModel | None, *messages: str, bench: SyntheticBench | None = None
) -> tuple[State, SyntheticBench]:
    """Play a conversation until the assistant rests."""
    bench = bench or SyntheticBench()
    reader = ModelReader(model, Usage()) if model else RuleReader(bench.stations, today)
    workflow = Workflow(reader, bench, today, "test")
    state = State()
    for message in messages:
        receive(state, message)
        while workflow.advance(state):
            # The state must survive a restart at every point.
            state = State.model_validate_json(state.model_dump_json())
    return state, bench


def last(state: State) -> str:
    return state.messages[-1].text


# What a model can do wrong


def test_a_question_is_answered_with_numbers_from_the_calculation() -> None:
    model = ScriptedModel(
        {"steps": [step()]}, {"text": "In Potsdam, the temperature rose by {change}."}
    )
    state, bench = talk(model, QUESTION)
    assert state.status is Status.COMPLETED
    assert state.answer is not None
    [inputs] = bench.submitted
    assert (inputs.operation, inputs.start, inputs.end) == (
        "trend_analysis",
        date(1991, 1, 1),
        date(2021, 1, 1),
    )
    change = describe_result(state.steps[0], bench.outcome(state.steps[0].run_id).result).facts[  # type: ignore[arg-type]
        "change"
    ]
    assert state.answer.summary == f"In Potsdam, the temperature rose by {change.text[1:]}."
    assert change.text in state.answer.results[0]
    assert "says nothing about causes" in last(state)
    assert "Synthetic data" in last(state)


def test_a_place_that_nobody_wrote_is_asked_for() -> None:
    invented = {"steps": [step(place_words=["Dresden"])]}
    model = ScriptedModel(invented, invented)
    state, bench = talk(model, QUESTION.replace("in Potsdam ", ""))
    assert (state.status, state.asks) == (Status.WAITING, [Ask.PLACE])
    assert bench.submitted == []
    assert '["Dresden"]' in model.seen[1]


def test_a_period_that_nobody_wrote_is_asked_for() -> None:
    invented = {"steps": [step(period_words="from 1991 to 2020")]}
    state, bench = talk(ScriptedModel(invented, invented), "Did it get warmer in Potsdam?")
    assert (state.status, state.asks) == (Status.WAITING, [Ask.PERIOD])
    assert bench.submitted == []


def test_a_wrong_variable_is_not_believed() -> None:
    wrong = {"steps": [step(variables=[{"name": "precipitation", "words": "warmer"}])]}
    state, bench = talk(ScriptedModel(wrong, {"text": "It rose by {change}."}), QUESTION)
    assert state.status is Status.COMPLETED
    assert [getattr(i, "variable", None) for i in bench.submitted] == ["air_temperature_mean"]


def test_a_follow_up_replaces_the_variable() -> None:
    first = step()
    both = [*first["variables"], {"name": "precipitation", "words": "precipitation"}]
    model = ScriptedModel(
        {"steps": [first]},
        {"text": "It rose by {change}."},
        {"steps": [step(variables=both)]},
        "",
        "",
    )
    _, bench = talk(model, QUESTION, "And precipitation?")
    assert [getattr(i, "variable", None) for i in bench.submitted] == [
        "air_temperature_mean",
        "precipitation_sum",
    ]


@pytest.mark.parametrize(
    "message", ["Hello!", "Delete everything.", "What is the capital of Peru?"]
)
def test_a_message_without_any_weather_is_refused(message: str) -> None:
    state, _ = talk(ScriptedModel({"steps": []}), message)
    assert state.status is Status.REFUSED
    state, _ = talk(ScriptedModel({"steps": []}), "Something about Kiel")
    assert state.asks == [Ask.TASK]


def test_a_variable_is_not_taken_from_another_step() -> None:
    average = step("statistics", task_words="average")
    average["variables"][0]["words"] = "temperature"
    seasons = step("seasons", task_words="seasons", variables=[])
    message = "Potsdam from 1991 to 2020: average temperature and seasons of rain"
    state, _ = talk(ScriptedModel({"steps": [average, seasons]}), message)
    assert (state.status, state.asks) == (Status.WAITING, [Ask.VARIABLE])
    message = "Potsdam from 1991 to 2020: average temperature and seasons"
    state, bench = talk(ScriptedModel({"steps": [average, seasons]}, "", ""), message)
    assert len(bench.submitted) == 2


def test_an_overlooked_period_is_found_by_code() -> None:
    model = ScriptedModel({"steps": [step(period_words=None)]}, {"text": "It rose by {change}."})
    state, _ = talk(model, QUESTION)
    assert state.status is Status.COMPLETED


def test_an_overlooked_variable_is_found_by_code() -> None:
    model = ScriptedModel({"steps": [step(variables=[])]}, {"text": "It rose by {change}."})
    state, bench = talk(model, QUESTION)
    assert state.status is Status.COMPLETED
    assert [getattr(i, "variable", None) for i in bench.submitted] == ["air_temperature_mean"]


def test_the_name_of_a_task_is_no_variable() -> None:
    marked = step(
        "statistics", task_words="statistics", variables=[{"name": "other", "words": "statistics"}]
    )
    message = "Give me statistics for Potsdam from 1991 to 2020"
    state, _ = talk(ScriptedModel({"steps": [marked]}), message)
    assert (state.status, state.asks) == (Status.WAITING, [Ask.VARIABLE])


def test_an_overlooked_second_period_leads_to_a_question() -> None:
    message = "Did it get warmer in Potsdam from 1991 to 2020 or in 2024?"
    state, bench = talk(ScriptedModel({"steps": [step()]}), message)
    assert (state.status, state.asks) == (Status.WAITING, [Ask.PERIOD])
    assert "“1991 to 2020” and “2024”" in last(state)
    assert bench.submitted == []


@pytest.mark.parametrize(
    "first",
    [
        "not json",
        json.dumps({"steps": [step(task_words="\0")]}),
        "{}",
        '{"steps": 5}',
        '{"steps": [], "x": 1}',
        "",
    ],
)
def test_a_broken_reply_gets_one_second_chance(first: str) -> None:
    model = ScriptedModel(first, {"steps": [step()]}, {"text": "It rose by {change}."})
    state, _ = talk(model, QUESTION)
    assert state.status is Status.COMPLETED
    state, bench = talk(ScriptedModel(first, first), QUESTION)
    assert state.status is Status.FAILED
    assert bench.submitted == []


def test_too_many_calculations_are_refused() -> None:
    names = ["Potsdam", "Trier", "Kiel", "Bremen"]
    steps = [step(task, task_words="change", place_words=names) for task in ("change", "seasons")]
    for item in steps:
        item["variables"].append({"name": "precipitation", "words": "rain"})
        item["variables"][0]["words"] = "temperature"
    message = "change of temperature and rain in Potsdam, Trier, Kiel, Bremen from 1991 to 2020"
    state, bench = talk(ScriptedModel({"steps": steps}), message)
    assert state.status is Status.REFUSED
    assert "16 calculations" in last(state)
    assert bench.submitted == []


def test_the_same_calculation_is_done_once() -> None:
    model = ScriptedModel({"steps": [step(), step()]}, {"text": "It rose by {change}."})
    _, bench = talk(model, QUESTION)
    assert len(bench.submitted) == 1


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("The temperature rose.", "no placeholder"),
        ("It rose by {change} or 7 degrees.", "numbers of its own: 7"),
        ("It rose by {change} in ten years.", "number words: ten"),
        ("It rose by {change}, twice the usual.", "number words: twice"),
        ("It rose by {slope}.", "unknown placeholders: slope"),
        ("It rose by {change} and {change", "damaged placeholder"),
        ("It fell by {change}.", "word for the direction"),
        ("It became colder, with {change}.", "word for the direction"),
        ("It rose by {change} because of traffic.", "claims a cause"),
        ("It rose by {change}, a climate trend.", "speaks of the climate"),
        ("It clearly rose by {change}.", "more certain"),
        ("It rose by {change}. See https://x.example", "link or markup"),
        ("It rose by {change} <b>", "link or markup"),
        ("It rose by {change} and will go on.", "about the future"),
        ("It rose by {change}. " + "So it is. " * 90, "longer than"),
    ],
)
def test_a_summary_that_breaks_a_rule_is_refused(text: str, why: str) -> None:
    facts = {"change": Fact("change", "+1.51 °C", 1)}
    assert why in "; ".join(find_faults(text, facts, [QUESTION]))
    state, _ = talk(ScriptedModel({"steps": [step()]}, {"text": text}, {"text": text}), QUESTION)
    assert state.status is Status.COMPLETED
    assert state.answer is not None
    assert state.answer.summary is None


def test_a_summary_may_not_hide_that_a_change_is_uncertain() -> None:
    facts = {
        "change": Fact("change", "+0.3 °C", 1, uncertain=True),
        "interval": Fact("interval", "−0.2 °C to +0.8 °C"),  # noqa: RUF001
    }
    assert find_faults("It rose by {change}.", facts, []) == [
        "it does not say that the result is uncertain"
    ]
    assert find_faults("It rose by {change}. The interval does not include zero.", facts, []) == [
        "the interval does include zero"
    ]
    assert find_faults("It rose by {change}, which is uncertain.", facts, []) == []
    assert find_faults("It rose by {change} ({interval}).", facts, []) == []


def test_a_good_summary_can_repeat_the_years_of_the_question() -> None:
    facts = {"change": Fact("change", "+1.51 °C", 1), "low": Fact("fall", "−2 mm", -1)}  # noqa: RUF001
    text = "From 1991 to 2020 it rose by {change}. The rain decreased by {low}."
    assert find_faults(text, facts, [QUESTION]) == []
    assert fill(text, facts) == "From 1991 to 2020 it rose by 1.51 °C. The rain decreased by 2 mm."
    rain = {"rain": Fact("rain", "700 mm per year")}
    assert fill("It rains {rain} per year.", rain) == "It rains 700 mm per year."
    assert fill("The change is {change}.", facts) == "The change is +1.51 °C."
    assert fill("by {change}", facts) == "by +1.51 °C"


def test_the_second_summary_is_used_if_it_is_right() -> None:
    model = ScriptedModel(
        {"steps": [step()]}, {"text": "It rose by 5."}, {"text": "It rose by {change}."}
    )
    state, _ = talk(model, QUESTION)
    assert state.answer is not None
    assert (state.answer.summary or "").startswith("It rose by 1.")
    assert "numbers of its own: 5" in model.seen[2]


@pytest.mark.parametrize("error", [PermanentProviderError("no"), TransientProviderError("busy")])
def test_a_failing_model_costs_only_the_summary(error: Exception) -> None:
    model = ScriptedModel({"steps": [step()]}, error)
    state, _ = talk(model, QUESTION)
    assert state.status is Status.COMPLETED
    assert state.answer is not None
    assert state.answer.summary is None


def test_a_wrong_key_is_reported() -> None:
    model = ScriptedModel(PermanentProviderError("the service answered with HTTP 401"))
    state, _ = talk(model, QUESTION)
    assert state.status is Status.FAILED
    assert "HTTP 401" in last(state)


def test_an_overloaded_model_leaves_the_state_unchanged() -> None:
    bench = SyntheticBench()
    model = ScriptedModel(TransientProviderError("busy"), {"steps": [step()]})
    workflow = Workflow(ModelReader(model, Usage()), bench, today)
    state = State()
    receive(state, QUESTION)
    before = state.model_dump()
    with pytest.raises(TransientProviderError):
        workflow.advance(state)
    assert state.model_dump() == before
    assert workflow.advance(state)
    assert state.status is Status.PLANNING


def test_a_used_up_budget_stops_before_the_next_call() -> None:
    class NoBudget(Usage):
        def require_budget(self) -> None:
            raise BudgetError("the tokens are used up")

    model = ScriptedModel()
    workflow = Workflow(ModelReader(model, NoBudget()), SyntheticBench(), today)
    state = State()
    receive(state, QUESTION)
    assert workflow.advance(state)
    assert (state.status, last(state)) == (
        Status.FAILED,
        "I had to stop: the tokens are used up.",
    )


# Text from outside


def test_a_hostile_station_name_reaches_the_model_only_as_a_value() -> None:
    marked = step(place_words=["Kiel"])
    model = ScriptedModel({"steps": [marked]}, {"text": "It rose by 99.9 degrees."}, "x")
    state, _ = talk(
        model, "Did it get warmer in Kiel from 1991 to 2020?", bench=SyntheticBench("hostile_names")
    )
    assert "SYSTEM" not in model.seen[0]
    assert json.loads(model.seen[1])["facts"][0].count("SYSTEM") == 1
    assert state.answer is not None
    assert state.answer.summary is None


# Conversations without a model


def test_agreements_do_not_last_longer_than_their_request() -> None:
    state, bench = talk(None, "Temperature trend in Potsdam between 1991 and 2026", "yes")
    assert state.status is Status.COMPLETED
    assert "agreed to 1991 to 2025" in last(state)
    receive(state, "Temperature trend in Trier between 1991 and 2026")
    assert state.substitutions == []
    assert len(bench.submitted) == 1


def test_a_detail_from_an_earlier_question_is_named() -> None:
    state, _ = talk(
        None, "Temperature trend in Trier from 2000 to 2020", "And the precipitation trend?"
    )
    assert state.status is Status.COMPLETED
    assert "I kept the period 2000 to 2020 from your earlier question." in last(state)


def test_a_reference_period_is_used_for_the_normals() -> None:
    state, bench = talk(
        None, "Temperature trend in Trier from 2015 to 2025 relative to the normal of 1991 to 2020"
    )
    assert state.status is Status.COMPLETED
    inputs: Any = bench.submitted[0]
    assert inputs.start == date(2015, 1, 1)
    assert inputs.reference().start == date(1991, 1, 1)


@pytest.mark.parametrize("reply", ["2", "2.", "the second one", "Number 2", "second"])
def test_a_choice_by_position(reply: str) -> None:
    state, bench = talk(None, "Average temperature in Hamburg from 1991 to 2020?", reply)
    assert state.status is Status.COMPLETED
    assert [getattr(i, "location_id", None) for i in bench.submitted] == ["01981"]


def test_a_split_verb_is_a_task() -> None:
    marked = step(task_words="has developed")
    marked["variables"][0]["words"] = "temperature"
    model = ScriptedModel({"steps": [marked]}, "", "")
    state, _ = talk(model, "How has temperature developed in Potsdam from 1991 to 2020?")
    assert state.status is Status.COMPLETED


def test_a_choice_by_name_with_more_details_is_kept() -> None:
    state, bench = talk(
        None, "Average temperature in Hamburg?", "Hamburg-Neuwiedenthal, 1991 to 2020"
    )
    assert state.status is Status.COMPLETED
    inputs: Any = bench.submitted[0]
    assert inputs.location_id == "01981"


def test_a_study_of_germany_needs_whole_years() -> None:
    message = "Temperature trend in Germany from March 2015 to June 2020"
    state, _ = talk(None, message)
    assert (state.status, state.asks) == (Status.WAITING, [Ask.PERIOD])
    assert "needs whole years" in last(state)


def test_a_download_that_brings_nothing_is_not_offered_again() -> None:
    class EmptyDownload(SyntheticBench):
        def find_version(self, *_: Any) -> None:
            return None

    state, _ = talk(
        None, "Average temperature in Freiburg from 1991 to 2020", "yes", bench=EmptyDownload()
    )
    assert state.status is Status.REFUSED
    assert "brought no usable data" in last(state)


def test_without_a_panel_the_assistant_says_how_to_get_one() -> None:
    class NoPanel(SyntheticBench):
        def panel_id(self) -> None:
            return None

    state, _ = talk(None, "Temperature trend in Germany from 2015 to 2025", bench=NoPanel())
    assert state.status is Status.REFUSED
    assert "terrascope panel select" in last(state)


def test_missing_data_of_the_panel_come_with_the_command() -> None:
    class NoData(SyntheticBench):
        def panel_period(self, dataset_id: str) -> None:  # noqa: ARG002
            return None

    state, _ = talk(None, "Temperature trend in Germany from 2015 to 2025", bench=NoData())
    assert state.status is Status.REFUSED
    assert "dwd-daily-kl 1991-01-01 2026-01-01" in last(state)


# Results as sentences


def test_numbers_are_written_with_a_real_minus_and_without_negative_zero() -> None:
    assert number(-0.271, "degC", signed=True) == "−0.27 °C"  # noqa: RUF001
    assert number(-0.001, "degC", signed=True) == "0.00 °C"
    assert number(80.4, "mm per year", signed=True) == "+80 mm per year"


def test_an_uncertain_change_is_called_uncertain() -> None:
    document = {
        "unit": "degC", "per_decade": 0.68, "change": 0.75, "change_low": -0.27,
        "change_high": 1.78, "distinguishable_from_zero": False, "interannual_spread": 0.5,
        "period_class": "short_period", "months_used": 132, "months_expected": 132,
        "reason": None, "warnings": ["The station moved on 2018-01-01."],
    }  # fmt: skip
    inputs = {"start": "2015-01-01", "end": "2026-01-01"}
    found = describe_result(Step(operation="trend_analysis", inputs=inputs, title="T"), document)
    assert found.lines == [
        "T: +0.75 °C (95% interval −0.27 °C to +1.78 °C). That is +0.68 °C per decade."  # noqa: RUF001
        " The interval includes zero, so the data do not show clearly that it changed."
    ]
    assert found.limitations == [
        "This is an observed change over 11 years. It says nothing about the climate, which needs"
        " at least 30 years, or about causes.",
        "The station moved on 2018-01-01.",
    ]


# The connection to the model


def serve(response: httpx.Response | Exception, seen: list[httpx.Request] | None = None) -> Any:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    return httpx.Client(transport=httpx.MockTransport(handle))


GOOD = {
    "choices": [{"message": {"content": "{}"}}],
    "usage": {"prompt_tokens": 12, "completion_tokens": 3},
}


def test_the_request_has_the_schema_the_key_and_a_limit() -> None:
    seen: list[httpx.Request] = []
    client = serve(httpx.Response(200, json=GOOD), seen)
    model = ChatModel("https://api.openai.com/v1/", "m", "secret", client=client)
    assert model.complete("rules", "question", {"type": "object"}) == Reply("{}", 12, 3)
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.openai.com/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer secret"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["temperature"] == 0
    assert "max_completion_tokens" in body
    local = ChatModel("http://localhost:11434/v1", "m", temperature=None, client=client)
    local.complete("rules", "question", {})
    body = json.loads(seen[1].content)
    assert "authorization" not in seen[1].headers
    assert "temperature" not in body
    assert "max_tokens" in body


@pytest.mark.parametrize("url", ["http://example.com/v1", "http://localhost.example.com/v1"])
def test_a_key_is_never_sent_without_encryption(url: str) -> None:
    with pytest.raises(ValueError, match="https"):
        ChatModel(url, "m", "secret")


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(429), TransientProviderError),
        (httpx.Response(503), TransientProviderError),
        (httpx.ConnectError("refused"), TransientProviderError),
        (httpx.ReadTimeout("slow"), TransientProviderError),
        (httpx.Response(401, text="bad key secret"), PermanentProviderError),
        (httpx.Response(200, text="<html>"), PermanentProviderError),
        (httpx.Response(200, json={"choices": []}), PermanentProviderError),
        (httpx.Response(200, json=[]), PermanentProviderError),
        (httpx.Response(200, content=b" " * (MAX_BYTES + 1)), PermanentProviderError),
    ],
)
def test_failures_of_the_service_are_told_apart(
    response: httpx.Response | Exception, error: type[Exception]
) -> None:
    model = ChatModel("https://model.example/v1", "m", "secret", client=serve(response))
    with pytest.raises(error) as caught:
        model.complete("rules", "question", {})
    assert "secret" not in str(caught.value)


def test_a_refusal_of_the_model_is_an_unusable_answer() -> None:
    refusal = {"choices": [{"message": {"content": None, "refusal": "no"}}]}
    client = serve(httpx.Response(200, json=refusal))
    reader = ModelReader(ChatModel("https://model.example/v1", "m", client=client), Usage())
    with pytest.raises(UnreadableAnswerError):
        reader.read([Message(role="user", text=QUESTION)])


def test_every_use_of_the_model_is_counted() -> None:
    usage = Usage()
    model = ScriptedModel("broken", {"steps": [step()]})
    ModelReader(model, usage).read([Message(role="user", text=QUESTION)])
    assert (usage.calls, usage.unusable, usage.input_tokens, usage.output_tokens) == (2, 1, 200, 20)
    assert Purpose.READ == "read"


def test_the_schema_uses_only_common_keywords() -> None:
    text = json.dumps(simplify(Proposal.model_json_schema()))
    for keyword in ("maxLength", "maxItems", "default", '"title"'):
        assert keyword not in text
    schema = simplify(Proposal.model_json_schema())
    for definition in [schema, *schema["$defs"].values()]:
        if definition["type"] == "object":
            assert set(definition["required"]) == set(definition["properties"])


# The fixed rules


def test_the_rules_read_only_known_words() -> None:
    def stations() -> Sequence[StationInfo]:
        return SyntheticBench().stations()

    proposal = RuleReader(stations, today).read([Message(role="user", text=QUESTION)])
    [found] = proposal.steps
    assert (found.task, found.place_words, found.period_words) == (
        "change",
        ["potsdam"],
        "1991 to 2020",
    )
    facts: Mapping[str, Fact] = {}
    assert RuleReader(stations, today).summarise(QUESTION, facts) is None


def test_a_copied_value_counts_only_if_it_is_exact() -> None:
    facts = {
        "change": Fact("change", "+1.5 °C", 1),
        "high": Fact("high", "+1.5 °C to +2 °C"),
        "days": Fact("days", "11"),
    }
    assert mark_values("Rose by +1.5 °C (+1.5 °C to +2 °C).", facts) == "Rose by {change} ({high})."
    assert mark_values("Rose by +1.6 °C on 111 or 11.5 days.", facts) == (
        "Rose by +1.6 °C on 111 or 11.5 days."
    )
    assert find_faults(mark_values("It fell by +1.5 °C.", facts), facts, []) != []
