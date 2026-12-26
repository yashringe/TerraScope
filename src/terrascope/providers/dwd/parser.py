"""Parser for DWD "daily KL" station archives.

Each ZIP archive holds one data file and several metadata files. Three properties of the
format decide the design:

* A missing value is written as -999, but a day without any observation usually has no row at
  all. The parser reports what the file contains. Finding absent days belongs to the
  completeness check.
* A station that does not measure a variable still has the column, filled with -999. Such
  placeholders have no documented measurement rule, so they are left out and counted.
* The daily measurement window is stated only in the station's metadata, and it changes over
  time. The parser reads it from there and refuses text it does not know.
"""

import csv
import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from terrascope.domain.errors import ParseError
from terrascope.domain.observations import Quality, to_observation_table
from terrascope.domain.periods import DailyWindow, DatePeriod
from terrascope.domain.variables import AIR_TEMPERATURE_MEAN, PRECIPITATION_SUM
from terrascope.providers.base import LocationPeriod, MeasurementRegime, ParsedData

EARLIEST_SUPPORTED = date(1987, 1, 1)
"""Before 1987 many stations used local solar time, which this parser does not convert."""

_MISSING = -999.0
_ENCODING = "latin-1"
_MAX_MEMBER_BYTES = 50_000_000
_FULLY_CHECKED_LEVEL = 3
"""DWD quality levels 1 and 2 are formal or partial checks. From 3 on, checks are complete."""


@dataclass(frozen=True, slots=True)
class _Column:
    """How one DWD column maps to a canonical variable."""

    source: str
    quality: str
    variable: str
    windows: dict[str, DailyWindow]


def _window(*, hours: int, minutes: int = 0) -> DailyWindow:
    return DailyWindow(timedelta(hours=hours, minutes=minutes))


_UTC_DAY = _window(hours=0)
_CET_DAY = _window(hours=-1)

_COLUMNS = (
    _Column(
        source="TMK",
        quality="QN_4",
        variable=AIR_TEMPERATURE_MEAN.name,
        windows={
            "arithm.Mittel aus mind. 21 Stundenwerten": _UTC_DAY,
            "arithm.Mittel aus 4 oder 8 Terminwerten": _UTC_DAY,
            "TMK=(TT1+TT2+(TT3*2))/4": _CET_DAY,
        },
    ),
    _Column(
        source="RSK",
        quality="QN_4",
        variable=PRECIPITATION_SUM.name,
        windows={
            "06:00 - 06:00 FT. UTC (05:51-05:50 FT.UTC)": _window(hours=5, minutes=50),
            "06:00 -06:00 FT. UTC": _window(hours=6),
            "07:30 - 07:30 FT. MEZ (bis 1986 MOZ)": _window(hours=6, minutes=30),
        },
    ),
)


def parse_archive(content: bytes, location_id: str, period: DatePeriod) -> ParsedData:
    """Convert one DWD station archive to canonical observations.

    Args:
        content: The ZIP archive as downloaded.
        location_id: Five-digit DWD station ID, checked against the file.
        period: Days to keep, by the date DWD assigns to each value.

    Raises:
        ParseError: If the archive differs from the documented format in any way that could
            change the meaning of a value.
    """
    if period.start < EARLIEST_SUPPORTED:
        raise ParseError(f"DWD data before {EARLIEST_SUPPORTED} is not supported")

    data = _read_member(content, "produkt_klima_tag_")
    regimes = _parse_regimes(_read_member(content, "Metadaten_Parameter_klima_tag_"))
    locations = _parse_locations(_read_member(content, "Metadaten_Geographie_"))

    frame = _read_data(data, location_id)
    in_period = (frame["day"] >= pd.Timestamp(period.start)) & (
        frame["day"] < pd.Timestamp(period.end)
    )
    frame = frame[in_period]
    parts = [
        _to_canonical(frame, column, [r for r in regimes if r.variable == column.variable])
        for column in _COLUMNS
    ]
    return ParsedData(
        observations=to_observation_table(pd.concat(parts, ignore_index=True)),
        regimes=tuple(regimes),
        location_history=tuple(locations),
        unmeasured_rows={
            column.variable: len(frame) - len(part)
            for column, part in zip(_COLUMNS, parts, strict=True)
        },
    )


def _read_member(content: bytes, prefix: str) -> str:
    """Read the single text file with this prefix. Nothing is extracted to disk."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            matches = [
                info
                for info in archive.infolist()
                if info.filename.startswith(prefix) and info.filename.endswith(".txt")
            ]
            if len(matches) != 1:
                raise ParseError(f"expected one {prefix}*.txt in archive, found {len(matches)}")
            with archive.open(matches[0]) as member:
                text = member.read(_MAX_MEMBER_BYTES + 1)
    except zipfile.BadZipFile as error:
        raise ParseError(f"not a valid ZIP archive: {error}") from error
    if len(text) > _MAX_MEMBER_BYTES:
        raise ParseError(f"{matches[0].filename} expands beyond {_MAX_MEMBER_BYTES} bytes")
    return text.decode(_ENCODING)


def _read_data(text: str, location_id: str) -> pd.DataFrame:
    """Read the data file strictly. Every field stays text until it is converted explicitly."""
    try:
        frame = pd.read_csv(io.StringIO(text), sep=";", dtype=str, keep_default_na=False)
    except (pd.errors.ParserError, pd.errors.EmptyDataError) as error:
        raise ParseError(f"unreadable data file: {error}") from error
    frame.columns = frame.columns.str.strip()
    needed = {"STATIONS_ID", "MESS_DATUM", "eor"}
    needed |= {c.source for c in _COLUMNS} | {c.quality for c in _COLUMNS}
    if absent := sorted(needed - set(frame.columns)):
        raise ParseError(f"data file lacks columns {absent}")
    for name in frame.columns:
        frame[name] = frame[name].str.strip()

    if not (frame["eor"] == "eor").all():
        raise ParseError("a row does not end with 'eor', so the file may be truncated")
    if set(frame["STATIONS_ID"].str.zfill(5)) - {location_id}:
        raise ParseError(f"archive contains rows for a station other than {location_id}")
    try:
        frame["day"] = pd.to_datetime(frame["MESS_DATUM"], format="%Y%m%d")
        for name in sorted({n for c in _COLUMNS for n in (c.source, c.quality)}):
            frame[name] = pd.to_numeric(frame[name])
    except ValueError as error:
        raise ParseError(f"unreadable value in data file: {error}") from error
    return frame


def _to_canonical(
    frame: pd.DataFrame, column: _Column, regimes: list[MeasurementRegime]
) -> pd.DataFrame:
    """Turn one source column into canonical rows, regime by regime.

    A placeholder outside every regime is left out, because it has no measurement window. A real
    value there is an error, because its meaning would have to be guessed.
    """
    start = pd.Series(pd.NaT, index=frame.index, dtype="datetime64[us, UTC]")
    for regime in regimes:
        covered = frame["day"] >= pd.Timestamp(regime.first_day)
        if regime.last_day is not None:
            covered &= frame["day"] <= pd.Timestamp(regime.last_day)
        if not covered.any():
            continue
        window = column.windows.get(regime.method)
        if window is None:
            raise ParseError(f"unknown measurement rule for {column.source}: {regime.method!r}")
        start[covered] = window.start_of(frame.loc[covered, "day"])

    undocumented = start.isna()
    unmeasured = undocumented & (frame[column.source] == _MISSING)
    if (undocumented & ~unmeasured).any():
        days = frame.loc[undocumented & ~unmeasured, "day"].dt.date
        raise ParseError(
            f"{column.source} has {len(days)} values outside every documented measurement rule, "
            f"from {days.min()} to {days.max()}"
        )
    frame, start = frame[~unmeasured], start[~unmeasured]

    value = frame[column.source].astype("float64")
    level = frame[column.quality]
    missing = value == _MISSING
    quality = np.where(level >= _FULLY_CHECKED_LEVEL, Quality.OK.value, Quality.UNCHECKED.value)
    return pd.DataFrame(
        {
            "location_id": frame["STATIONS_ID"].str.zfill(5),
            "variable": column.variable,
            "interval_start": start,
            "interval_end": start + timedelta(days=1),
            "value": value.mask(missing),
            "quality": np.where(missing, Quality.MISSING.value, quality),
            "source_flag": column.quality + "=" + level.astype(str),
        }
    )


def _metadata_rows(text: str) -> list[dict[str, str]]:
    """Read a DWD metadata table, skipping the generation note at its end."""
    rows = csv.reader(io.StringIO(text), delimiter=";", quoting=csv.QUOTE_NONE)
    header = [name.strip() for name in next(rows, [])]
    return [
        dict(zip(header, (cell.strip() for cell in row), strict=False))
        for row in rows
        if row and row[0].strip().isdigit()
    ]


def _parse_regimes(text: str) -> list[MeasurementRegime]:
    variables = {column.source: column.variable for column in _COLUMNS}
    regimes: list[MeasurementRegime] = []
    try:
        for source, variable in variables.items():
            rows = [row for row in _metadata_rows(text) if row["Parameter"] == source]
            rows.sort(key=lambda row: row["Von_Datum"])
            for position, row in enumerate(rows):
                # Metadata is generated less often than data, so the newest rule stays in force.
                is_last = position == len(rows) - 1
                regimes.append(
                    MeasurementRegime(
                        variable=variable,
                        first_day=_day(row["Von_Datum"]),
                        last_day=None if is_last else _day(row["Bis_Datum"]),
                        method=row["Zusatz-Info"],
                    )
                )
    except (KeyError, ValueError) as error:
        raise ParseError(f"unreadable parameter metadata: {error!r}") from error
    return regimes


def _parse_locations(text: str) -> list[LocationPeriod]:
    try:
        return [
            LocationPeriod(
                first_day=_day(row["von_datum"]),
                last_day=_day(row["bis_datum"]) if row["bis_datum"] else None,
                latitude=float(row["Geogr.Breite"]),
                longitude=float(row["Geogr.Laenge"]),
                elevation_m=float(row["Stationshoehe"]),
            )
            for row in _metadata_rows(text)
        ]
    except (KeyError, ValueError) as error:
        raise ParseError(f"unreadable location metadata: {error!r}") from error


def _day(text: str) -> date:
    return datetime.strptime(text, "%Y%m%d").date()
