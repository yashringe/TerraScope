"""A record of every download, which keeps TerraScope within the limits of its providers.

The record is in the database, so it also holds for several workers and after a restart.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta

import sqlalchemy as sa

from terrascope.storage.schema import provider_call

CALL_LOCK = 7_301_002
"""Advisory lock, so that two workers cannot use the last free call together."""


def reserve(
    engine: sa.Engine, host: str, cost: float, limits: Sequence[tuple[int, float]]
) -> tuple[int | None, float]:
    """Record a download before it starts, unless a limit would be exceeded.

    Args:
        engine: Database with the record.
        host: The provider's server.
        cost: How much of the limits the download uses.
        limits: Pairs of a span in seconds and the highest total cost within it.

    Returns:
        The ID of the record and 0, or None and the seconds until the download is possible.
    """
    with engine.begin() as connection:
        connection.execute(sa.select(sa.func.pg_advisory_xact_lock(CALL_LOCK)))
        now: datetime = connection.execute(sa.select(sa.func.clock_timestamp())).scalar_one()
        wait = max((_wait(connection, host, cost, now, limit) for limit in limits), default=0.0)
        if wait > 0:
            return None, wait
        call_id: int = connection.execute(
            sa.insert(provider_call)
            .values(host=host, cost=cost, called_at=now)
            .returning(provider_call.c.id)
        ).scalar_one()
        return call_id, 0.0


def _wait(
    connection: sa.Connection, host: str, cost: float, now: datetime, limit: tuple[int, float]
) -> float:
    """Return the seconds until enough old calls have left the span."""
    span, highest = timedelta(seconds=limit[0]), limit[1]
    calls = connection.execute(
        sa.select(provider_call.c.called_at, provider_call.c.cost)
        .where(provider_call.c.host == host, provider_call.c.called_at > now - span)
        .order_by(provider_call.c.called_at)
    ).all()
    excess = sum(call.cost for call in calls) + cost - highest
    if excess <= 0 or not calls:
        return 0.0
    for call in calls:
        excess -= call.cost
        if excess <= 0:
            break
    return max(0.001, (call.called_at + span - now).total_seconds())


def finish(engine: sa.Engine, call_id: int, outcome: str, seconds: float, size: int) -> None:
    """Record how a download ended."""
    with engine.begin() as connection:
        connection.execute(
            sa.update(provider_call)
            .where(provider_call.c.id == call_id)
            .values(outcome=outcome, seconds=seconds, size_bytes=size)
        )
