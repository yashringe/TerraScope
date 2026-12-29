"""From marked words to a checked plan, or to the one question that is still open.

Every place, date and dataset version is looked up here. Nothing that a reader claims is used
unless the words for it are in a message of the user.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from terrascope.analytics.change import TrendInputs
from terrascope.analytics.compare import CompareInputs
from terrascope.analytics.correlation import CorrelationInputs, Series
from terrascope.analytics.describe import SeasonalInputs, StatisticsInputs
from terrascope.analytics.study import MODEL, STATIONS, AnomalyInputs, ChangeInputs
from terrascope.assistant.periods import (
    PeriodWords,
    describe_period,
    find_periods,
    select_period,
)
from terrascope.assistant.proposal import MAX_STEPS, ProposedStep, Quantity, Task
from terrascope.assistant.state import (
    Answer,
    Ask,
    Choice,
    Offer,
    Option,
    Period,
    Retrieval,
    State,
    Step,
    Substitution,
)
from terrascope.assistant.words import (
    PlaceKind,
    StationInfo,
    contains,
    contains_each,
    find_known_places,
    find_place,
    names_variable,
)
from terrascope.assistant.workbench import Workbench
from terrascope.domain.periods import DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM

VARIABLE_NAMES = {
    Quantity.TEMPERATURE: AIR_TEMPERATURE_MEAN.name,
    Quantity.PRECIPITATION: PRECIPITATION_SUM.name,
}
PLAIN_NAMES = {name: str(quantity) for quantity, name in VARIABLE_NAMES.items()}

ABILITIES = (
    "I can describe how temperature or precipitation changed over Germany or at one weather"
    " station, find unusual months in Germany, and for single stations also give statistics, the"
    " usual course of the year, correlations and a comparison with ERA5."
)

_QUESTIONS = {
    Ask.TASK: "What would you like to know, for example the change over the years or statistics?",
    Ask.VARIABLE: "Is it about temperature, precipitation or both?",
    Ask.PLACE: "Which place do you mean, Germany as a whole or a single weather station{example}?",
    Ask.PERIOD: "Which period should I use, for example 2015 to 2025?",
}
_COUNTRY_TASKS = (Task.CHANGE, Task.UNUSUAL_MONTHS)


@dataclass(frozen=True, slots=True)
class Plan:
    """Calculations that can start now."""

    steps: list[Step]
    notes: list[str]


@dataclass(frozen=True, slots=True)
class Question:
    """What the user must decide."""

    asks: list[Ask]
    text: str
    offer: Offer | None = None
    choice: Choice | None = None


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why the request cannot be answered, and what is possible instead."""

    text: str


class _RefusedError(Exception):
    """Ends the planning at once, because no further answer could help."""


@dataclass(slots=True)
class _Resolved:
    """One step with everything looked up."""

    task: Task
    variables: list[str]
    country: bool = False
    stations: list[StationInfo] = field(default_factory=list)
    period: DatePeriod | None = None


def make_plan(state: State, bench: Workbench, today: date) -> Plan | Question | Refusal | Answer:
    """Turn the proposal of a state into the next thing to do."""
    try:
        return _Planner(state, bench, today).plan()
    except _RefusedError as refusal:
        return Refusal(str(refusal))


class _Planner:
    def __init__(self, state: State, bench: Workbench, today: date) -> None:
        self._state = state
        self._bench = bench
        self._today = today
        self._stations = bench.stations()
        self._messages = state.user_messages()
        self._missing: dict[Ask, str] = {}
        self._choice: Choice | None = None
        self._retrievals: dict[str, Retrieval] = {}
        self._substitution: tuple[Substitution, str] | None = None
        self._notes: list[str] = []
        self._used: list[str] = []
        self._reference: DatePeriod | None = None

    def plan(self) -> Plan | Question | Refusal | Answer:
        proposed = self._state.proposal.steps if self._state.proposal else []
        steps = [step for step in proposed if step.task is not Task.AVAILABLE_DATA]
        if proposed and not steps:
            return self._list_data(proposed)
        if not steps:
            if not any(self._is_about_weather(text) for _, text in self._messages):
                raise _RefusedError(f"I found no question about weather data in this. {ABILITIES}")
            self._ask(Ask.TASK)
        resolved = [self._resolve(step) for step in steps]
        self._require_all_periods()
        if len(self._missing) == len(_QUESTIONS) and not any(self._missing.values()):
            raise _RefusedError(f"I found no question about weather data in this. {ABILITIES}")
        if self._missing or self._choice:
            return self._question()

        planned: list[Step] = []
        for step in resolved:
            planned += self._build(step)
        if self._missing:
            return self._question()
        if self._substitution:
            substitution, text = self._substitution
            return Question([Ask.CONSENT], text, Offer(substitution=substitution))
        if self._retrievals:
            return self._offer_retrievals()
        planned = _merge(planned)
        if len(planned) > MAX_STEPS:
            raise _RefusedError(
                f"This would need {len(planned)} calculations, and {MAX_STEPS} is my limit."
                " Please ask for fewer stations or variables at once."
            )
        return Plan(planned, list(dict.fromkeys(self._notes)))

    # What the words mean

    def _is_about_weather(self, text: str) -> bool:
        return (
            any(names_variable(text, quantity) for quantity in VARIABLE_NAMES)
            or bool(find_periods(text, self._today))
            or bool(find_known_places(text, self._stations))
        )

    def _resolve(self, step: ProposedStep) -> _Resolved:
        task = step.task
        if not self._names_task(step):
            task = Task.UNCLEAR
        if task is Task.UNSUPPORTED:
            raise _RefusedError(f"I cannot help with “{step.task_words}”. {ABILITIES}")
        resolved = _Resolved(task, self._resolve_variables(step))
        for words in dict.fromkeys(step.place_words):
            self._resolve_place(words, resolved)
        if not (resolved.country or resolved.stations) and not self._choice:
            self._ask(Ask.PLACE)
        if task is Task.UNCLEAR:
            self._ask(Ask.TASK)
        resolved.period = self._resolve_period(step.period_words)
        return resolved

    def _find(self, words: str) -> tuple[int, str] | None:
        """Return the newest message of the user that contains the words."""
        for number, text in self._messages:
            if contains(text, words):
                return number, text
        return None

    def _names_task(self, step: ProposedStep) -> bool:
        return any(contains_each(text, step.task_words) for _, text in self._messages)

    def _resolve_variables(self, step: ProposedStep) -> list[str]:
        found: list[Quantity] = []
        newest = self._messages[0][1]
        # "And precipitation?" replaces the variable of the last question.
        replaced = any(names_variable(newest, v.name) for v in step.variables)
        for variable in step.variables:
            if replaced and not contains(newest, variable.words):
                continue
            message = self._find(variable.words)
            if message is None:
                continue
            if variable.name is Quantity.OTHER and contains(step.task_words, variable.words):
                continue  # The word names what to do, such as "statistics", and no variable.
            if variable.name is Quantity.OTHER:
                raise _RefusedError(
                    f"I cannot answer questions about “{variable.words}”, only about"
                    f" temperature and precipitation. {ABILITIES}"
                )
            if names_variable(variable.words, variable.name):
                found.append(variable.name)
                self._note_older(message, f"variable “{variable.words}”")
        if not found:
            found = self._find_overlooked(step)
        if not found:
            self._ask(Ask.VARIABLE)
        # A fixed order, so that the same question always makes the same plan.
        return [name for quantity, name in VARIABLE_NAMES.items() if quantity in found]

    def _find_overlooked(self, step: ProposedStep) -> list[Quantity]:
        """Look for variables in the newest message that the reader did not mark correctly.

        If other steps have other variables, nobody knows which one belongs to this step.
        """
        newest = self._messages[0][1]
        named = [quantity for quantity in VARIABLE_NAMES if names_variable(newest, quantity)]
        steps = self._state.proposal.steps if self._state.proposal else []
        others = {v.name for other in steps if other is not step for v in other.variables}
        return named if others in (set(), set(named)) else []

    def _resolve_place(self, words: str, resolved: _Resolved) -> None:
        message = self._find(words)
        if message is None:
            return
        self._note_older(message, f"place “{words}”")
        place = find_place(words, message[1], self._stations)
        if place.kind is PlaceKind.COUNTRY:
            resolved.country = True
        elif place.kind is PlaceKind.STATION:
            station = self._choose(words, place.stations)
            if station is not None and station not in resolved.stations:
                resolved.stations.append(station)
        elif place.kind is PlaceKind.UNKNOWN:
            self._ask(
                Ask.PLACE,
                f"I know no weather station called “{words}”, and I only have data from Germany.",
            )
        else:
            known = [s.name for s in place.stations if self._has_data(s)][:4]
            hint = f" Stations there with stored data: {', '.join(known)}." if known else ""
            self._ask(
                Ask.PLACE,
                f"I cannot answer for {place.name}, only for the whole of Germany or for single"
                f" stations.{hint}",
            )

    def _has_data(self, station: StationInfo) -> bool:
        return self._bench.station_period(STATIONS, station) is not None

    def _choose(self, words: str, stations: Sequence[StationInfo]) -> StationInfo | None:
        """Return the only possible station, or prepare the question which one is meant."""
        if len(stations) == 1:
            return stations[0]
        chosen = self._state.chosen.get(words)
        for station in stations:
            if station.location_id == chosen:
                return station
        stored = [station for station in stations if self._has_data(station)]
        if len(stored) == 1:
            self._notes.append(
                f"{len(stations)} stations match “{words}”. I used {stored[0].name}, the only one"
                " with stored data."
            )
            return stored[0]
        options = [
            Option(location_id=station.location_id, name=station.name)
            for station in [*stored, *(s for s in stations if s not in stored)][:8]
        ]
        self._choice = self._choice or Choice(words=words, options=options)
        return None

    def _resolve_period(self, words: str | None) -> DatePeriod | None:
        found: PeriodWords | None = None
        message = self._find(words) if words else None
        if words and message:
            found = select_period(words, find_periods(message[1], self._today))
            if found is None:
                self._ask(Ask.PERIOD, f"I cannot turn “{words}” into dates.")
                return None
        if found is None:
            # The reader may have missed the period. If there is just one, it is no guess.
            for number, text in self._messages:
                periods = [p for p in find_periods(text, self._today) if not p.is_reference]
                if periods and number >= self._state.request_start:
                    if len(periods) == 1:
                        found, message = periods[0], (number, text)
                    break
        if found is None or message is None:
            self._ask(Ask.PERIOD)
            return None
        self._used.append(found.text)
        if found.period is None:
            self._ask(Ask.PERIOD, f"I cannot use “{found.text.strip()}”: {found.problem}.")
            return None
        self._note_older(message, f"period {describe_period(found.period)}")
        if found.note:
            self._notes.append(found.note)
        asked = Period.of(found.period)
        for substitution in self._state.substitutions:
            if substitution.asked == asked:
                self._notes.append(
                    f"You asked for {describe_period(found.period)} and agreed to"
                    f" {describe_period(substitution.use.to_domain())}."
                )
                return substitution.use.to_domain()
        return self._require_past(found.period)

    def _require_past(self, period: DatePeriod) -> DatePeriod | None:
        """Refuse the future. A year that is not over can be left out if the user agrees."""
        if period.end <= self._today:
            return period
        complete = date(self._today.year, 1, 1)
        if period.start >= self._today or period.start >= complete:
            self._ask(
                Ask.PERIOD,
                f"{describe_period(period)} is not over yet, and I only have observations.",
            )
            return None
        self._offer_period(period, DatePeriod(period.start, complete), "is not over yet")
        return period

    def _offer_period(self, asked: DatePeriod, use: DatePeriod, because: str) -> None:
        if self._substitution is None:
            text = (
                f"The period {describe_period(asked)} {because}. Shall I use"
                f" {describe_period(use)} instead?"
            )
            substitution = Substitution(asked=Period.of(asked), use=Period.of(use))
            self._substitution = (substitution, text)

    def _require_all_periods(self) -> None:
        """Make sure that no year in the newest message with years was overlooked."""
        for _, text in self._messages:
            periods = find_periods(text, self._today)
            if not periods:
                continue
            for period in periods:
                if period.is_reference:
                    self._reference = period.period
            unused = [
                period.text.strip()
                for period in periods
                if not period.is_reference and period.text not in self._used
            ]
            if unused and Ask.PERIOD not in self._missing:
                named = " and ".join(f"“{p.text.strip()}”" for p in periods if not p.is_reference)
                self._ask(Ask.PERIOD, f"You named {named}, and I am not sure how to use them.")
            return

    def _note_older(self, message: tuple[int, str], what: str) -> None:
        if message[0] < self._state.request_start:
            self._notes.append(f"I kept the {what} from your earlier question.")

    # What can be calculated

    def _build(self, step: _Resolved) -> list[Step]:
        assert step.period is not None  # noqa: S101 - a missing period was asked for before
        if step.country and step.task not in _COUNTRY_TASKS:
            self._ask(
                Ask.PLACE,
                "I can calculate this for single weather stations, but not for all of Germany.",
            )
            return []
        if step.stations and step.task is Task.UNUSUAL_MONTHS:
            self._ask(
                Ask.PLACE,
                "I can look for unusual months in Germany as a whole, but not at one station,"
                " because I judge them by the stations around them.",
            )
            return []
        if step.task is Task.CORRELATION:
            return self._build_correlation(step, step.period)
        planned = self._build_country(step, step.period) if step.country else []
        if step.stations and self._require(step.period, "month"):
            for station in step.stations:
                for variable in step.variables:
                    planned += self._build_station(step, station, variable, step.period)
        return planned

    def _build_country(self, step: _Resolved, period: DatePeriod) -> list[Step]:
        panel_id = self._bench.panel_id()
        if panel_id is None:
            raise _RefusedError(
                "I have no panel of stations for Germany yet. Create one with:"
                " terrascope panel select"
            )
        if not self._require(period, "year"):
            return []
        fields = {
            "panel_id": panel_id,
            "variables": tuple(step.variables),
            "start": period.start,
            "end": period.end,
        }
        if self._reference is not None:
            if not self._require(self._reference, "year"):
                return []
            fields |= {
                "reference_start": self._reference.start,
                "reference_end": self._reference.end,
            }
        change = step.task is Task.CHANGE
        inputs = (ChangeInputs if change else AnomalyInputs)(**fields)
        if not self._covers_country(inputs, period, panel_id):
            return []
        names = " and ".join(PLAIN_NAMES[name] for name in step.variables)
        what = f"Observed change of {names}" if change else f"Unusual months of {names}"
        return [_step(inputs, f"{what} in Germany, {describe_period(period)}")]

    def _covers_country(
        self, inputs: ChangeInputs | AnomalyInputs, period: DatePeriod, panel_id: UUID
    ) -> bool:
        stored = self._bench.panel_period(STATIONS)
        if stored and _is_inside(inputs.widest(), stored):
            return True
        if stored and _is_inside(inputs.reference(), stored):
            shorter = _overlap(period, stored)
            if shorter and _is_whole(shorter, "year"):
                self._offer_period(period, shorter, "is not stored completely for Germany")
                return False
        widest = inputs.widest()
        raise _RefusedError(
            f"The stations for Germany have no complete data from {widest.start} to"
            f" {widest.end}. Retrieve them with: terrascope panel ingest {panel_id} {STATIONS}"
            f" {widest.start} {widest.end}"
        )

    def _build_station(
        self, step: _Resolved, station: StationInfo, variable: str, period: DatePeriod
    ) -> list[Step]:
        reads = period
        if step.task is Task.CHANGE and self._reference is not None:
            reads = DatePeriod(
                min(period.start, self._reference.start), max(period.end, self._reference.end)
            )
        version_id = self._require_version(station, reads)
        if version_id is None:
            return []
        name, span = PLAIN_NAMES[variable], describe_period(period)
        place = {"location_id": station.location_id, "variable": variable}
        days = {"start": period.start, "end": period.end}
        inputs: BaseModel
        if step.task is Task.SOURCE_COMPARISON:
            model_id = self._require_model(station, period)
            if model_id is None:
                return []
            inputs = CompareInputs.model_validate(
                {"station_version_id": version_id, "other_version_id": model_id, **place, **days}
            )
            return [_step(inputs, f"ERA5 and station {station.name}, {name}, {span}")]
        values = {"version_id": version_id, **place, **days}
        if step.task is Task.STATISTICS:
            inputs = StatisticsInputs.model_validate(values)
            return [_step(inputs, f"Statistics of {name} at {station.name}, {span}")]
        if step.task is Task.SEASONS:
            inputs = SeasonalInputs.model_validate(values)
            return [_step(inputs, f"Course of the year of {name} at {station.name}, {span}")]
        if self._reference is not None:
            values |= {
                "reference_start": self._reference.start,
                "reference_end": self._reference.end,
            }
        inputs = TrendInputs.model_validate(values)
        return [_step(inputs, f"Observed change of {name} at {station.name}, {span}")]

    def _build_correlation(self, step: _Resolved, period: DatePeriod) -> list[Step]:
        pairs = [(station, name) for station in step.stations for name in step.variables]
        if len(pairs) != 2:
            self._ask(
                Ask.VARIABLE if len(pairs) < 2 else Ask.PLACE,
                "A correlation needs exactly two series: two variables at one station, or one"
                " variable at two stations.",
            )
            return []
        if not self._require(period, "month"):
            return []
        series = []
        for station, name in pairs:
            version_id = self._require_version(station, period)
            if version_id is not None:
                series.append(
                    Series(version_id=version_id, location_id=station.location_id, variable=name)
                )
        if len(series) != 2:
            return []
        inputs = CorrelationInputs(
            first=series[0], second=series[1], start=period.start, end=period.end
        )
        names = " and ".join(f"{PLAIN_NAMES[name]} at {station.name}" for station, name in pairs)
        return [_step(inputs, f"Correlation of {names}, {describe_period(period)}")]

    def _require(self, period: DatePeriod, unit: str) -> bool:
        if _is_whole(period, unit):
            return True
        self._ask(
            Ask.PERIOD,
            f"This calculation needs whole {unit}s, and {describe_period(period)} does not"
            f" consist of whole {unit}s.",
        )
        return False

    def _require_version(self, station: StationInfo, period: DatePeriod) -> UUID | None:
        version_id = self._bench.find_version(STATIONS, station, period)
        if version_id is not None:
            return version_id
        for done in self._state.retrievals:
            if done.location_id == station.location_id and done.period == Period.of(period):
                raise _RefusedError(
                    f"The download of {station.name} brought no usable data for"
                    f" {describe_period(period)}."
                )
        self._retrievals[station.location_id] = Retrieval(
            location_id=station.location_id, name=station.name, period=Period.of(period)
        )
        return None

    def _require_model(self, station: StationInfo, period: DatePeriod) -> UUID | None:
        version_id = self._bench.find_version(MODEL, station, period)
        if version_id is not None:
            return version_id
        stored = self._bench.station_period(MODEL, station)
        shorter = _overlap(period, stored) if stored else None
        if shorter is None:
            raise _RefusedError(
                f"I have no ERA5 data for {station.name}. I do not download it on my own, because"
                " the free service has a daily limit."
            )
        self._offer_period(period, shorter, f"is not stored completely for ERA5 at {station.name}")
        return None

    # What to say

    def _ask(self, what: Ask, because: str = "") -> None:
        if not self._missing.get(what):
            self._missing[what] = because

    def _question(self) -> Question:
        """Ask for everything at once, so that the user has to answer only one time."""
        texts, asks = [], []
        if self._choice:
            asks.append(Ask.CHOICE)
            options = "\n".join(f"{n}. {o.name}" for n, o in enumerate(self._choice.options, 1))
            texts.append(
                f"Several stations match “{self._choice.words}”. Which one do you mean?\n{options}"
            )
        names = [s.name for s in self._stations if self._has_data(s)][:1]
        example = f", such as {names[0]}" if names else ""
        for what, text in _QUESTIONS.items():
            if what in self._missing:
                asks.append(what)
                texts.append(f"{self._missing[what]} {text.format(example=example)}".strip())
        return Question(asks, "\n".join(texts), choice=self._choice)

    def _offer_retrievals(self) -> Question:
        wanted = list(self._retrievals.values())
        names = ", ".join(f"{r.name} for {describe_period(r.period.to_domain())}" for r in wanted)
        text = f"I do not have this data yet: {names}. Shall I download it from DWD?"
        return Question([Ask.CONSENT], text, Offer(retrievals=wanted))

    def _list_data(self, proposed: Iterable[ProposedStep]) -> Question | Answer:
        if not any(self._names_task(step) for step in proposed):
            self._ask(Ask.TASK)
            return self._question()
        lines = []
        for item in self._bench.datasets():
            names = " and ".join(PLAIN_NAMES.get(v, v.replace("_", " ")) for v in item.variables)
            stored = (
                f"{item.versions} stored versions, {describe_period(item.period)}"
                if item.period
                else "nothing stored yet"
            )
            lines.append(f"{item.dataset_id}: {item.title} ({names}), {stored}.")
        stored_panel = self._bench.panel_period(STATIONS)
        if stored_panel:
            lines.append(f"For Germany as a whole, I can use {describe_period(stored_panel)}.")
        return Answer(
            summary=None,
            results=lines or ["There are no datasets yet."],
            limitations=[],
            sources=[],
        )


def _step(inputs: BaseModel, title: str) -> Step:
    values = inputs.model_dump(mode="json")
    return Step(operation=values["operation"], inputs=values, title=title)


def _merge(steps: list[Step]) -> list[Step]:
    """Join studies that differ only in the variable, and drop repeated steps."""
    merged: list[Step] = []
    for step in steps:
        same = next((other for other in merged if _without(other) == _without(step)), None)
        if same is None:
            merged.append(step)
        elif "variables" in step.inputs:
            both = {*same.inputs["variables"], *step.inputs["variables"]}
            variables = [name for name in VARIABLE_NAMES.values() if name in both]
            names = " and ".join(PLAIN_NAMES[name] for name in variables)
            old = " and ".join(PLAIN_NAMES[name] for name in same.inputs["variables"])
            same.title = same.title.replace(f"of {old} in", f"of {names} in")
            same.inputs["variables"] = variables
    return merged


def _without(step: Step) -> dict[str, Any]:
    return {key: value for key, value in step.inputs.items() if key != "variables"}


def _is_whole(period: DatePeriod, unit: str) -> bool:
    days = (period.start, period.end)
    return all(day.day == 1 and (unit == "month" or day.month == 1) for day in days)


def _is_inside(period: DatePeriod, other: DatePeriod) -> bool:
    return other.start <= period.start and period.end <= other.end


def _overlap(period: DatePeriod, other: DatePeriod) -> DatePeriod | None:
    start, end = max(period.start, other.start), min(period.end, other.end)
    return DatePeriod(start, end) if start < end else None
