"""Conversations as runs: each message of the user is work for the worker.

This gives the assistant what every run has: it survives a crash, can be cancelled and tries again
if the language model is overloaded. The calculations it starts are runs of their own.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from terrascope.assistant.chat import LanguageModel, Reply
from terrascope.assistant.reader import BudgetError, ModelReader, Purpose, Reader
from terrascope.assistant.rules import RuleReader
from terrascope.assistant.state import RESTING, State, Status
from terrascope.assistant.workflow import MAX_MESSAGES, Workflow, check_message, receive
from terrascope.domain.errors import RunConflictError, RunPausedError
from terrascope.domain.lifecycle import FINAL_RUN_STATUSES, RunStatus
from terrascope.services.bench import SystemBench
from terrascope.services.execution import Checkpoint
from terrascope.storage import conversations, queue, runs

KIND = "assistant"

SESSION_TOKENS = 60_000
DAILY_TOKENS = 300_000

LONGEST_WAIT = 20.0
"""After this time, the assistant frees its place in the worker and looks again later."""

PAUSE = 5.0


@dataclass(frozen=True, slots=True)
class Conversation:
    """What a user can see of a conversation."""

    id: UUID
    status: Status
    state: State
    run_id: UUID
    tokens: int


class _Meter:
    """Counts the tokens in the database, so the limits hold for all workers and restarts."""

    def __init__(self, engine: sa.Engine, session_id: UUID, daily_tokens: int) -> None:
        self._engine = engine
        self._session_id = session_id
        self._daily_tokens = daily_tokens

    def require_budget(self) -> None:
        with self._engine.connect() as connection:
            used = conversations.count_tokens(connection, self._session_id)
            today = conversations.count_tokens(connection, span=timedelta(days=1))
        if used >= SESSION_TOKENS:
            raise BudgetError(
                "this conversation has used all its tokens. Please start a new conversation"
            )
        if today >= self._daily_tokens:
            raise BudgetError("the language model has used all its tokens for 24 hours")

    def record(self, model: str, purpose: Purpose, reply: Reply, *, usable: bool) -> None:
        with self._engine.begin() as connection:
            conversations.record_call(
                connection,
                self._session_id,
                model=model,
                purpose=purpose,
                usable=usable,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
            )


class AssistantService:
    """Stores conversations and moves them forward.

    Args:
        engine: Database with the conversations.
        make_bench: Creates the access to data and calculations.
        model: The language model, or None to use fixed rules.
        daily_tokens: Limit for all conversations together within 24 hours.
        sleep: Replaceable for tests.
    """

    def __init__(
        self,
        engine: sa.Engine,
        make_bench: Callable[[], SystemBench],
        model: LanguageModel | None = None,
        daily_tokens: int = DAILY_TOKENS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._engine = engine
        self._make_bench = make_bench
        self._model = model
        self._daily_tokens = daily_tokens
        self._sleep = sleep

    def ask(self, text: str, session_id: UUID | None = None) -> UUID:
        """Add a message to a conversation, or start a new one.

        Raises:
            NotFoundError: If the conversation does not exist.
            ValueError: If the message is empty, too long or contains control characters.
            RunConflictError: If the assistant is still working, or the conversation is too long.
            QueueFullError: If too many runs are unfinished.
        """
        check_message(text)
        with self._engine.begin() as connection:
            state, number = State(), 1
            if session_id is not None:
                session = conversations.read(connection, session_id, lock=True)
                if session.run_status not in FINAL_RUN_STATUSES:
                    raise RunConflictError("the assistant is still working on the last message")
                state, number = State.model_validate(session.state), session.turn + 1
                if len(state.messages) >= MAX_MESSAGES:
                    raise RunConflictError("this conversation is too long, please start a new one")
            receive(state, text)
            document = state.model_dump(mode="json")
            if session_id is None:
                session_id = conversations.create(connection, state.status, document)
            else:
                conversations.save(connection, session_id, state.status, document)
            parameters = {"session_id": str(session_id), "turn": number}
            run_id, _ = runs.create_run(connection, KIND, parameters)
            runs.require_capacity(connection)
            conversations.add_turn(connection, session_id, number, run_id, text)
            queue.dispatch(connection, run_id)
        return session_id

    def conversation(self, session_id: UUID) -> Conversation:
        """Return a conversation.

        Raises:
            NotFoundError: If it does not exist.
        """
        with self._engine.connect() as connection:
            session = conversations.read(connection, session_id)
            tokens = conversations.count_tokens(connection, session_id)
        state = State.model_validate(session.state)
        status = state.status
        stopped = session.run_status in (RunStatus.FAILED, RunStatus.CANCELLED)
        if stopped and status not in RESTING:
            state.reply(Status.FAILED, "This message was not answered. Please try it again.")
            status = Status.FAILED
        return Conversation(session_id, status, state, session.run_id, tokens)

    def perform(
        self, attempt: runs.Attempt, parameters: dict[str, Any], checkpoint: Checkpoint
    ) -> None:
        """Move one conversation forward until the user is next."""
        session_id = UUID(parameters["session_id"])
        with self._engine.connect() as connection:
            state = State.model_validate(conversations.read(connection, session_id).state)
        bench = self._make_bench()
        reader: Reader = RuleReader(bench.stations, _today)
        if self._model is not None:
            reader = ModelReader(self._model, _Meter(self._engine, session_id, self._daily_tokens))
        workflow = Workflow(reader, bench, _today, f"assistant:{session_id}")
        waited = 0.0
        while state.status not in RESTING:
            checkpoint()
            if workflow.advance(state):
                self._save(attempt, session_id, state, reader.name)
                continue
            if waited >= LONGEST_WAIT:
                raise RunPausedError("the calculations are not finished yet", PAUSE)
            self._sleep(0.5)
            waited += 0.5

    def _save(self, attempt: runs.Attempt, session_id: UUID, state: State, reader: str) -> None:
        """Store the state. The last one ends the run in the same transaction."""
        document = state.model_dump(mode="json")
        with self._engine.begin() as connection:
            runs.require_current(connection, attempt)
            conversations.save(connection, session_id, state.status, document)
            if state.status in RESTING:
                reply = state.messages[-1].text
                conversations.end_turn(
                    connection,
                    attempt.run_id,
                    reader=reader,
                    proposal=document["proposal"],
                    steps=document["steps"],
                    status=state.status,
                    reply=reply,
                )
                result = {"status": state.status, "session_id": str(session_id)}
                runs.complete(connection, attempt, RunStatus.SUCCEEDED, result)


def _today() -> date:
    return datetime.now(UTC).date()
