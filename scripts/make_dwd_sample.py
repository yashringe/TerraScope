"""Cut small test samples from full DWD archives.

Usage: make_dwd_sample.py SOURCE.zip TARGET.zip

Keeps the header, all metadata the parser reads and only the days listed below. Archive
timestamps are fixed so that the same source always gives the same bytes.
"""

import sys
import zipfile
from pathlib import Path

KEEP = (
    ("20000601", "20000731"),
    ("20060701", "20060831"),
    ("20250620", "20260131"),
)
MEMBERS = ("produkt_klima_tag_", "Metadaten_Parameter_klima_tag_", "Metadaten_Geographie_")


def _keep(line: bytes) -> bool:
    day = line.split(b";")[1].strip().decode()
    return not day.isdigit() or any(first <= day <= last for first, last in KEEP)


def main(source: Path, target: Path) -> None:
    """Write the reduced archive."""
    with zipfile.ZipFile(source) as full, zipfile.ZipFile(target, "w") as sample:
        for name in sorted(full.namelist()):
            if not (name.startswith(MEMBERS) and name.endswith(".txt")):
                continue
            content = full.read(name)
            if name.startswith("produkt_"):
                content = b"".join(row for row in content.splitlines(keepends=True) if _keep(row))
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            sample.writestr(info, content)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
