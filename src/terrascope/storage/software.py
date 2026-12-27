"""A record of the software that performs the work."""

import hashlib
import json
import platform
from functools import cache
from importlib.metadata import distributions, version
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

import terrascope
from terrascope.storage.schema import software


@cache
def describe_software() -> tuple[str, dict[str, Any]]:
    """Describe this process, and return the hash of the description with it."""
    packages = {
        item.metadata["Name"].lower(): item.version
        for item in distributions()
        if item.metadata["Name"]
    }
    details = {
        "terrascope": version("terrascope"),
        "source_hash": hash_source(Path(terrascope.__file__).parent),
        "python": platform.python_version(),
        "system": platform.system(),
        "machine": platform.machine(),
        "packages": dict(sorted(packages.items())),
    }
    return hashlib.sha256(json.dumps(details, sort_keys=True).encode()).hexdigest(), details


def hash_source(package: Path) -> str:
    """Hash the Python files of a package.

    The version number stays the same between releases. This changes with every edit, even one
    that was never committed. Line endings are ignored, because Git may convert them.
    """
    digest = hashlib.sha256()
    for path in sorted(package.rglob("*.py"), key=lambda path: path.relative_to(package).parts):
        content = path.read_bytes().replace(b"\r\n", b"\n")
        name = path.relative_to(package).as_posix().encode()
        digest.update(b"%d:%b%d:%b" % (len(name), name, len(content), content))
    return digest.hexdigest()


def record_software(connection: sa.Connection) -> str:
    """Store the description once, and return its hash."""
    identity, details = describe_software()
    connection.execute(
        insert(software).values(hash=identity, details=details).on_conflict_do_nothing()
    )
    return identity
