"""Conversations with the assistant, and how much of the language model they used.

The state is a document that this module does not interpret.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa

from terrascope.domain.errors import NotFoundError
from terrascope.storage.schema import assistant_session, assistant_turn, model_call, run


@dataclass(frozen=True, slots=True)
class Session:
    """A stored conversation with its newest turn."""

    id: UUID
    state: dict[str, Any]
    turn: int
    run_id: UUID
    run_status: str


def create(connection: sa.Connection, status: str, state: dict[str, Any]) -> UUID:
    """Store a new conversation."""
    session_id = uuid4()
    connection.execute(
        sa.insert(assistant_session).values(id=session_id, status=status, state=state)
    )
    return session_id


def read(connection: sa.Connection, session_id: UUID, *, lock: bool = False) -> Session:
    """Return a conversation.

    Raises:
        NotFoundError: If it does not exist.
    """
    query = sa.select(assistant_session.c.state).where(assistant_session.c.id == session_id)
    state = connection.execute(query.with_for_update() if lock else query).scalar_one_or_none()
    if state is None:
        raise NotFoundError(f"conversation {session_id} does not exist")
    turn = connection.execute(
        sa.select(assistant_turn.c.number, assistant_turn.c.run_id, run.c.status)
        .join(run)
        .where(assistant_turn.c.session_id == session_id)
        .order_by(assistant_turn.c.number.desc())
        .limit(1)
    ).one()
    return Session(session_id, state, turn.number, turn.run_id, turn.status)


def save(connection: sa.Connection, session_id: UUID, status: str, state: dict[str, Any]) -> None:
    """Replace the state."""
    connection.execute(
        sa.update(assistant_session)
        .where(assistant_session.c.id == session_id)
        .values(status=status, state=state, updated_at=sa.func.now())
    )


def add_turn(
    connection: sa.Connection, session_id: UUID, number: int, run_id: UUID, question: str
) -> None:
    """Record a message of the user and the run that answers it."""
    connection.execute(
        sa.insert(assistant_turn).values(
            session_id=session_id, number=number, run_id=run_id, question=question
        )
    )


def end_turn(connection: sa.Connection, run_id: UUID, **values: Any) -> None:
    """Record how a message was understood and answered."""
    connection.execute(
        sa.update(assistant_turn).where(assistant_turn.c.run_id == run_id).values(**values)
    )


def record_call(connection: sa.Connection, session_id: UUID, **values: Any) -> None:
    """Record one use of the language model."""
    connection.execute(sa.insert(model_call).values(session_id=session_id, **values))


def count_tokens(
    connection: sa.Connection, session_id: UUID | None = None, span: timedelta | None = None
) -> int:
    """Add up the tokens of a conversation, or of all of them, within a span."""
    query = sa.select(
        sa.func.coalesce(sa.func.sum(model_call.c.input_tokens + model_call.c.output_tokens), 0)
    )
    if session_id is not None:
        query = query.where(model_call.c.session_id == session_id)
    if span is not None:
        query = query.where(model_call.c.called_at > sa.func.now() - span)
    return int(connection.execute(query).scalar_one())
