"""Files below the storage directory. This module knows nothing about the database.

Paths are built only from generated IDs, hashes and checked dataset IDs. Text from a
provider or a user never becomes part of a path.
"""

import hashlib
import os
import re
import shutil
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from terrascope.domain.errors import StorageError

PART = "part-0000.parquet"

_DATASET_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class FileFacts:
    """Size and checksum of one file."""

    size_bytes: int
    sha256: str


class FileStore:
    """Raw objects, staged versions and published versions in one directory tree.

    ``staging`` and ``curated`` share a volume, because only then is a rename atomic.
    """

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.staging = self.root / "staging"
        self.curated = self.root / "curated"
        self.raw = self.root / "raw"
        for directory in (self.staging, self.curated, self.raw):
            directory.mkdir(parents=True, exist_ok=True)
        self._id_file = self.root / "storage-id"

    def read_id(self) -> UUID | None:
        """Return the identity of this directory, or None if it is new."""
        try:
            return UUID(self._id_file.read_text().strip())
        except FileNotFoundError:
            return None

    def write_id(self, storage_id: UUID) -> None:
        """Give a new directory its identity."""
        self._id_file.write_text(f"{storage_id}\n")

    # Versions

    def staged_dir(self, version_id: UUID) -> Path:
        """Directory of a version that is not yet published."""
        return self.staging / str(version_id)

    def published_dir(self, dataset_id: str, version_id: UUID) -> Path:
        """Final directory of a version."""
        if not _DATASET_ID.fullmatch(dataset_id):
            raise StorageError(f"invalid dataset ID {dataset_id!r}")
        return self.curated / dataset_id / str(version_id)

    def stage(self, version_id: UUID, table: pa.Table) -> Path:
        """Write a table to the staging directory and flush it to disk."""
        directory = self.staged_dir(version_id)
        directory.mkdir()
        path = directory / PART
        with path.open("wb") as file:
            pq.write_table(table, file, compression="zstd", compression_level=3)
            file.flush()
            os.fsync(file.fileno())
        _sync_directory(directory)
        return path

    def publish(self, dataset_id: str, version_id: UUID) -> Path:
        """Move a staged version to its final path in one atomic step."""
        target = self.published_dir(dataset_id, version_id)
        self._move(self.staged_dir(version_id), target)
        return target / PART

    def restore(self, dataset_id: str, damaged: UUID, replacement: UUID) -> Path:
        """Replace the lost or damaged files of one version with identical content."""
        target = self.published_dir(dataset_id, damaged)
        remove_tree(target)
        self._move(self.published_dir(dataset_id, replacement), target)
        return target / PART

    def discard(self, dataset_id: str, version_id: UUID) -> None:
        """Delete every file of a version, staged or published. Repeating it is harmless."""
        remove_tree(self.staged_dir(version_id))
        remove_tree(self.published_dir(dataset_id, version_id))

    # Raw objects

    def raw_path(self, sha256: str) -> Path:
        """Location of a raw object, derived from its content."""
        if not _SHA256.fullmatch(sha256):
            raise StorageError(f"invalid SHA-256 {sha256!r}")
        return self.raw / sha256[:2] / sha256

    def put_raw(self, content: bytes) -> str:
        """Store bytes under their own hash. An intact copy is kept, a damaged one replaced."""
        sha256 = hashlib.sha256(content).hexdigest()
        if self.get_raw(sha256) is not None:
            return sha256
        temporary = self.staging / f"{uuid4()}.tmp"
        with temporary.open("wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        target = self.raw_path(sha256)
        target.parent.mkdir(exist_ok=True)
        temporary.replace(target)
        _sync_directory(target.parent)
        _sync_directory(self.raw)
        return sha256

    def get_raw(self, sha256: str) -> bytes | None:
        """Return the bytes, or None if they are absent or no longer match their hash."""
        try:
            content = self.raw_path(sha256).read_bytes()
        except FileNotFoundError:
            return None
        return content if hashlib.sha256(content).hexdigest() == sha256 else None

    # Inspection

    def relative(self, path: Path) -> str:
        """Path as recorded in the database: relative, with forward slashes."""
        return path.relative_to(self.root).as_posix()

    def walk(self) -> Iterator[Path]:
        """Yield every file below the storage directory."""
        for area in (self.staging, self.curated, self.raw):
            yield from (path for path in sorted(area.rglob("*")) if path.is_file())

    @staticmethod
    def facts(path: Path) -> FileFacts:
        """Measure a file."""
        with path.open("rb") as file:
            sha256 = hashlib.file_digest(file, "sha256").hexdigest()
        return FileFacts(path.stat().st_size, sha256)

    def _move(self, source: Path, target: Path) -> None:
        target.parent.mkdir(exist_ok=True)
        if target.exists():
            raise StorageError(f"{self.relative(target)} already exists")
        source.rename(target)
        _sync_directory(target.parent)
        _sync_directory(self.curated)


def remove_tree(directory: Path) -> None:
    """Delete a directory if it exists."""
    with suppress(FileNotFoundError):
        shutil.rmtree(directory)


def _sync_directory(directory: Path) -> None:
    """Flush a directory entry to disk, so a rename survives a power failure.

    Windows cannot open a directory for this. NTFS keeps its own journal of renames.
    """
    if os.name == "nt":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
