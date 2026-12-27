"""Raw provider responses, stored once per content and recorded once per retrieval."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from terrascope.storage.files import FileStore
from terrascope.storage.schema import raw_object, raw_retrieval

RAW_LOCK = 7_301_001
"""Advisory lock that keeps clean-up from deleting an object while it is being registered."""


class RawStore:
    """Keeps the bytes a run downloaded, so they can be parsed again without the provider."""

    def __init__(self, engine: sa.Engine, files: FileStore) -> None:
        self._engine = engine
        self._files = files

    def save(
        self, run_id: UUID, url: str, role: str, content: bytes, sha256: str, retrieved_at: datetime
    ) -> None:
        """Store a response. The row is committed first, so no file lacks an owner."""
        with self._engine.begin() as connection:
            connection.execute(sa.select(sa.func.pg_advisory_xact_lock(RAW_LOCK)))
            connection.execute(
                insert(raw_object)
                .values(sha256=sha256, size_bytes=len(content))
                .on_conflict_do_nothing()
            )
            values = {"role": role, "sha256": sha256, "retrieved_at": retrieved_at}
            connection.execute(
                insert(raw_retrieval)
                .values(run_id=run_id, url=url, **values)
                .on_conflict_do_update(index_elements=["run_id", "url"], set_=values)
            )
        self._files.put_raw(content)

    def load(self, run_id: UUID, url: str) -> tuple[bytes, datetime] | None:
        """Return what an earlier attempt of this run downloaded, if it is still intact."""
        return self._load(raw_retrieval.c.run_id == run_id, url)

    def load_from_any_run(self, url: str) -> tuple[bytes, datetime] | None:
        """Return the newest download of an address whose content never changes."""
        return self._load(sa.true(), url)

    def _load(self, which: sa.ColumnElement[bool], url: str) -> tuple[bytes, datetime] | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                sa.select(raw_retrieval.c.sha256, raw_retrieval.c.retrieved_at)
                .where(which, raw_retrieval.c.url == url)
                .order_by(raw_retrieval.c.retrieved_at.desc())
                .limit(1)
            ).one_or_none()
        content = self._files.get_raw(row.sha256) if row else None
        return (content, row.retrieved_at) if row and content is not None else None
