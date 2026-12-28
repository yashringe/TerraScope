"""The course of a conversation, one transition at a time.

Each call of ``advance`` does one thing and returns. The caller stores the state in between, so a
conversation continues where it was after a crash, and a calculation is never started twice.
"""

import logging
from collections.abc import Callable, Sequence
from datetime import date
from uuid import UUID

from pydantic import TypeAdapter

from terrascope.analytics.operations import Inputs
from terrascope.assistant.facts import Findings, describe_result
from terrascope.assistant.planning import ABILITIES, Plan, Question, Refusal, make_plan
from terrascope.assistant.proposal import require_plain
from terrascope.assistant.reader import BudgetError, Reader, UnreadableAnswerError
from terrascope.assistant.state import RESTING, Answer, Choice, Message, State, Status
from terrascope.assistant.words import StationInfo, contains, fold, is_no, is_yes
from terrascope.assistant.workbench import Outcome, Workbench
from terrascope.domain.errors import (
    MissingDataError,
    PermanentProviderError,
    ProviderError,
    QueueFullError,
)
from terrascope.domain.lifecycle import FINAL_RUN_STATUSES, RunStatus

logger = logging.getLogger(__name__)

MAX_MESSAGE = 2000
MAX_MESSAGES = 60

_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth")

_INPUTS: TypeAdapter[Inputs] = TypeAdapter(Inputs)


def check_message(text: str) -> str:
    """Return the text of a user if it can be used.

    Raises:
        ValueError: If it is empty, too long or contains control characters.
    """
    if not text.strip():
        raise ValueError("the message is empty")
    if len(text) > MAX_MESSAGE:
        raise ValueError(f"the message is longer than {MAX_MESSAGE} characters")
    return require_plain(text)


def receive(state: State, text: str) -> None:
    """Add a message of the user, and decide where the conversation continues."""
    state.messages.append(Message(role="user", text=text))
    offer, choice = state.offer, state.choice
    if state.status is not Status.WAITING:
        _start_request(state)
    state.asks, state.offer, state.choice, state.steps = [], None, None, []
    state.answer = None
    if offer and is_yes(text):
        if offer.substitution:
            state.substitutions.append(offer.substitution)
        state.retrievals += offer.retrievals
        state.status = Status.RETRIEVING if offer.retrievals else Status.PLANNING
        return
    if offer and is_no(text):
        state.reply(Status.REFUSED, "All right, I will leave it. You can ask me something else.")
        return
    if choice and (chosen := _pick(text, choice)):
        location_id, alone = chosen
        state.chosen[choice.words] = location_id
        if alone:
            state.status = Status.PLANNING
            return
    state.proposal = None
    state.status = Status.COLLECTING


def _start_request(state: State) -> None:
    """Forget the agreements of the last request. They were not made for this one."""
    state.request_start = len(state.messages) - 1
    state.substitutions, state.retrievals, state.chosen, state.notes = [], [], {}, []


def _pick(text: str, choice: Choice) -> tuple[str, bool] | None:
    """Return the chosen station, and whether the reply says nothing else."""
    reply = fold(text)
    # "The second one", "number 2" and "2." all mean the same.
    place = " ".join(w for w in reply.split() if w not in ("the", "one", "number", "option"))
    for number, option in enumerate(choice.options, 1):
        ordinal = _ORDINALS[number - 1] if number <= len(_ORDINALS) else ""
        if place in (str(number), ordinal) or reply in (fold(option.name), option.location_id):
            return option.location_id, True
    named = [option for option in choice.options if contains(text, option.name)]
    return (named[0].location_id, False) if len(named) == 1 else None


class Workflow:
    """Moves conversations forward.

    Args:
        reader: Understands the messages.
        bench: Access to data and calculations.
        today: Returns the current day.
        key: Makes the keys that keep a calculation from being started twice.
    """

    def __init__(
        self, reader: Reader, bench: Workbench, today: Callable[[], date], key: str = ""
    ) -> None:
        self._reader = reader
        self._bench = bench
        self._today = today
        self._key = key

    def advance(self, state: State) -> bool:
        """Do the next thing.

        Returns:
            False if there is nothing to do now, because a run is not finished or the user is
            next. The caller should look again later in the first case.

        Raises:
            TransientProviderError: If the model cannot be reached now. The state is unchanged.
        """
        if state.status in RESTING:
            return False
        try:
            return self._advance(state)
        except BudgetError as error:
            state.reply(Status.FAILED, f"I had to stop: {error}.")
        except UnreadableAnswerError:
            state.reply(
                Status.FAILED, f"I did not understand this. Please say it differently. {ABILITIES}"
            )
        except PermanentProviderError as error:
            logger.warning("the language model cannot be used: %s", error)
            state.reply(Status.FAILED, f"I cannot use the language model: {error}.")
        return True

    def _advance(self, state: State) -> bool:
        match state.status:
            case Status.COLLECTING:
                state.proposal = self._reader.read(state.messages)
                state.status = Status.PLANNING
            case Status.PLANNING:
                self._plan(state)
            case Status.RETRIEVING:
                return self._retrieve(state)
            case Status.EXECUTING:
                return self._execute(state)
            case _:
                self._explain(state)
        return True

    def _plan(self, state: State) -> None:
        decision = make_plan(state, self._bench, self._today())
        match decision:
            case Plan():
                state.steps, state.notes = decision.steps, decision.notes
                state.status = Status.EXECUTING
            case Question():
                state.asks = decision.asks
                state.offer, state.choice = decision.offer, decision.choice
                state.reply(Status.WAITING, decision.text)
            case Refusal():
                state.reply(Status.REFUSED, decision.text)
            case Answer():
                state.answer = decision
                state.reply(Status.COMPLETED, decision.to_text())

    def _retrieve(self, state: State) -> bool:
        stations = {station.location_id: station for station in self._bench.stations()}
        started = False
        for number, item in enumerate(state.retrievals):
            if item.run_id is None:
                station: StationInfo = stations[item.location_id]
                key = f"{self._key}:{len(state.messages)}:retrieval:{number}"
                item.run_id = self._bench.retrieve(station, item.period.to_domain(), key)
                started = True
        if started:
            return True
        outcomes = self._look([item.run_id for item in state.retrievals])
        if outcomes is None:
            return False
        failed = [
            item.name
            for item, outcome in zip(state.retrievals, outcomes, strict=True)
            if outcome.status is not RunStatus.SUCCEEDED
        ]
        if failed:
            state.reply(
                Status.FAILED,
                f"The download failed for: {', '.join(failed)}. Nothing was calculated.",
            )
        else:
            state.status = Status.PLANNING
        return True

    def _execute(self, state: State) -> bool:
        started = False
        for number, step in enumerate(state.steps):
            if step.run_id is None:
                key = f"{self._key}:{len(state.messages)}:step:{number}"
                try:
                    step.run_id = self._bench.submit(_INPUTS.validate_python(step.inputs), key)
                except (MissingDataError, QueueFullError) as error:
                    state.reply(Status.FAILED, f"I cannot start the calculation: {error}.")
                    return True
                started = True
        if started:
            return True
        if self._look([step.run_id for step in state.steps]) is None:
            return False
        state.status = Status.EXPLAINING
        return True

    def _look(self, run_ids: Sequence[UUID | None]) -> list[Outcome] | None:
        """Return all outcomes, or None while a run is not finished."""
        outcomes = [self._bench.outcome(run_id) for run_id in run_ids if run_id is not None]
        finished = all(outcome.status in FINAL_RUN_STATUSES for outcome in outcomes)
        return outcomes if finished else None

    def _explain(self, state: State) -> None:
        outcomes = self._look([step.run_id for step in state.steps]) or []
        findings = Findings()
        sources: list[str] = []
        failed = 0
        for number, (step, outcome) in enumerate(zip(state.steps, outcomes, strict=True), 1):
            prefix = f"step{number}." if len(state.steps) > 1 else ""
            try:
                if outcome.result is None:
                    raise ValueError("no result")
                findings.add(describe_result(step, outcome.result), prefix)
            except ValueError:  # includes a result with a wrong form
                logger.warning("run %s of the assistant gave no usable result", step.run_id)
                findings.lines.append(f"{step.title}: the calculation failed, so I have no result.")
                failed += 1
                continue
            sources += [text for text in outcome.attributions if text not in sources]
        if failed == len(state.steps):
            state.reply(
                Status.FAILED, "The calculation failed, so I have no result. Please try it again."
            )
            return
        state.answer = Answer(
            summary=self._summarise(state, findings),
            results=findings.lines,
            limitations=[*state.notes, *findings.limitations],
            sources=sources,
            reports=[
                s.run_id for s in state.steps if s.operation == "regional_change" and s.run_id
            ],
        )
        state.reply(Status.COMPLETED, state.answer.to_text())

    def _summarise(self, state: State, findings: Findings) -> str | None:
        """Ask for a summary. The results are complete without it, so a failure costs nothing."""
        request = [m.text for m in state.messages[state.request_start :] if m.role == "user"]
        try:
            return self._reader.summarise(" ".join(request), findings.facts)
        except (BudgetError, ProviderError) as error:
            logger.warning("no summary: %s", error)
            return None
