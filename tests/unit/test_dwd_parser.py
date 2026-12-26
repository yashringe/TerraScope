from datetime import date

import pandas as pd
import pytest

from terrascope.domain.errors import ParseError, SchemaError
from terrascope.domain.periods import DatePeriod
from terrascope.providers.dwd.merge import merge_releases
from terrascope.providers.dwd.parser import parse_archive
from tests.conftest import (
    HEADER,
    MODERN_RAIN,
    MODERN_TEMPERATURE,
    ArchiveBuilder,
    data_row,
    regime_row,
)

ALL = DatePeriod(date(1991, 1, 1), date(2027, 1, 1))
TEMPERATURE, RAIN = "air_temperature_mean", "precipitation_sum"


def series(content: bytes, variable: str, station: str = "00123") -> pd.DataFrame:
    frame = parse_archive(content, station, ALL).observations.to_pandas()
    return frame[frame["variable"] == variable].reset_index(drop=True)


# Real data


def test_real_values_match_the_source_file(historical_sample: bytes) -> None:
    # Row for 30 December 2025 in the DWD file: TMK -1.8, RSK 0.0, QN_4 10.
    temperature = series(historical_sample, TEMPERATURE, "03164")
    row = temperature[temperature["interval_start"] == "2025-12-30T00:00Z"].iloc[0]
    assert (row["value"], row["quality"], row["source_flag"]) == (-1.8, "ok", "QN_4=10")


def test_rain_window_follows_the_station_history(historical_sample: bytes) -> None:
    starts = series(historical_sample, RAIN, "03164")["interval_start"]
    assert starts.min() == pd.Timestamp("2000-06-01T06:30Z")
    assert starts.max() == pd.Timestamp("2025-12-31T05:50Z")


def test_real_station_history_is_kept(historical_sample: bytes) -> None:
    parsed = parse_archive(historical_sample, "03164", ALL)
    methods = [r.method for r in parsed.regimes if r.variable == TEMPERATURE]
    assert methods == ["TMK=(TT1+TT2+(TT3*2))/4", "arithm.Mittel aus mind. 21 Stundenwerten"]
    assert parsed.location_history[-1].elevation_m == 187.0
    assert parsed.location_history[-1].last_day is None


def test_new_values_are_marked_unchecked(recent_sample: bytes) -> None:
    frame = series(recent_sample, TEMPERATURE, "03164")
    levels = frame["source_flag"].str.removeprefix("QN_4=").astype(int)
    assert ((frame["quality"] == "ok") == (levels >= 3)).all()


def test_historical_and_recent_samples_merge(
    historical_sample: bytes, recent_sample: bytes
) -> None:
    historical = parse_archive(historical_sample, "03164", ALL).observations
    recent = parse_archive(recent_sample, "03164", ALL).observations
    result = merge_releases(historical, recent)
    assert result.replaced_rows == 2 * 191  # 24 June to 31 December 2025, two variables
    assert result.changed_values == 0
    assert result.observations.num_rows == (
        historical.num_rows + recent.num_rows - result.replaced_rows
    )


# Synthetic archives


def test_minus_999_becomes_missing_and_zero_stays_zero(build_archive: ArchiveBuilder) -> None:
    content = build_archive([data_row("20200101", rain="-999"), data_row("20200102", rain="0.0")])
    rain = series(content, RAIN)
    assert rain["quality"].tolist() == ["missing", "ok"]
    assert pd.isna(rain.loc[0, "value"])
    assert rain.loc[1, "value"] == 0.0


def test_absent_day_stays_absent(build_archive: ArchiveBuilder) -> None:
    assert len(series(build_archive([data_row("20200101"), data_row("20200103")]), RAIN)) == 2


@pytest.mark.parametrize(
    ("level", "quality"), [("1", "unchecked"), ("3", "ok"), ("-999", "unchecked")]
)
def test_quality_level_mapping(build_archive: ArchiveBuilder, level: str, quality: str) -> None:
    content = build_archive([data_row("20200101", level=level)])
    assert series(content, RAIN)["quality"].tolist() == [quality]


def test_period_end_is_exclusive(build_archive: ArchiveBuilder) -> None:
    content = build_archive([data_row("20200101"), data_row("20200102")])
    period = DatePeriod(date(2020, 1, 1), date(2020, 1, 2))
    assert parse_archive(content, "00123", period).observations.num_rows == 2  # two variables


def test_newest_rule_stays_in_force_after_its_listed_end(build_archive: ArchiveBuilder) -> None:
    assert len(series(build_archive([data_row("20260601")]), RAIN)) == 1


def test_unmeasured_variable_is_left_out_and_counted(build_archive: ArchiveBuilder) -> None:
    content = build_archive(
        [data_row("20200101", temperature="-999")], [regime_row("RSK", MODERN_RAIN)]
    )
    parsed = parse_archive(content, "00123", ALL)
    assert parsed.unmeasured_rows == {TEMPERATURE: 1, RAIN: 0}
    assert set(parsed.observations["variable"].to_pylist()) == {RAIN}


def test_value_without_a_rule_is_an_error(build_archive: ArchiveBuilder) -> None:
    content = build_archive([data_row("20200101")], [regime_row("RSK", MODERN_RAIN)])
    with pytest.raises(ParseError, match="TMK has 1 values outside every documented"):
        parse_archive(content, "00123", ALL)


def test_unknown_rule_is_an_error(build_archive: ArchiveBuilder) -> None:
    regimes = [regime_row("TMK", MODERN_TEMPERATURE), regime_row("RSK", "09:00 - 09:00")]
    content = build_archive([data_row("20200101")], regimes)
    with pytest.raises(ParseError, match="unknown measurement rule for RSK"):
        parse_archive(content, "00123", ALL)


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([data_row("20200101").replace("eor", "")], "truncated"),
        ([data_row("20201301")], "unreadable value"),
        ([data_row("20200101", rain="wet")], "unreadable value"),
        ([data_row("20200101").replace("123;", "124;", 1)], "station other than"),
    ],
)
def test_damaged_rows_are_errors(
    build_archive: ArchiveBuilder, rows: list[str], message: str
) -> None:
    with pytest.raises(ParseError, match=message):
        parse_archive(build_archive(rows), "00123", ALL)


def test_renamed_column_is_an_error(build_archive: ArchiveBuilder) -> None:
    content = build_archive([data_row("20200101")], header=HEADER.replace("TMK", "TMX"))
    with pytest.raises(ParseError, match="lacks columns"):
        parse_archive(content, "00123", ALL)


def test_empty_data_file_is_an_error(build_archive: ArchiveBuilder) -> None:
    with pytest.raises(ParseError, match="unreadable data file"):
        parse_archive(build_archive([], header=""), "00123", ALL)


def test_ambiguous_archive_is_an_error(build_archive: ArchiveBuilder) -> None:
    content = build_archive([], extra_members={"produkt_klima_tag_second.txt": ""})
    with pytest.raises(ParseError, match="expected one"):
        parse_archive(content, "00123", ALL)


def test_non_archive_is_an_error() -> None:
    with pytest.raises(ParseError, match="not a valid ZIP"):
        parse_archive(b"<html>Maintenance</html>", "00123", ALL)


def test_expansion_limit(build_archive: ArchiveBuilder, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("terrascope.providers.dwd.parser._MAX_MEMBER_BYTES", 100)
    with pytest.raises(ParseError, match="expands beyond"):
        parse_archive(build_archive([data_row("20200101")]), "00123", ALL)


def test_period_before_1987_is_refused(build_archive: ArchiveBuilder) -> None:
    with pytest.raises(ParseError, match="not supported"):
        parse_archive(build_archive([]), "00123", DatePeriod(date(1950, 1, 1), date(1951, 1, 1)))


def test_damaged_metadata_is_an_error(build_archive: ArchiveBuilder) -> None:
    bad_regime = [regime_row("RSK", MODERN_RAIN, first="unknown")]
    with pytest.raises(ParseError, match="parameter metadata"):
        parse_archive(build_archive([], bad_regime), "00123", ALL)
    bad_place = {"Metadaten_Geographie_00123.txt": "Stations_id;x\n123;1"}
    with pytest.raises(ParseError, match="location metadata"):
        parse_archive(build_archive([], extra_members=bad_place), "00123", ALL)


def test_merge_prefers_historical_and_counts_changes(build_archive: ArchiveBuilder) -> None:
    def table(rows: list[str]) -> object:
        return parse_archive(build_archive(rows), "00123", ALL).observations

    historical = table([data_row("20200101", rain="2.0")])
    recent = table([data_row("20200101", rain="9.0", level="1"), data_row("20200102")])
    result = merge_releases(historical, recent)
    merged = result.observations.to_pandas()
    rain = merged[merged["variable"] == RAIN]["value"].tolist()
    assert rain == [2.0, 1.0]
    assert (result.replaced_rows, result.changed_values) == (2, 1)


def test_merge_refuses_duplicates(build_archive: ArchiveBuilder) -> None:
    rows = [data_row("20200101"), data_row("20200101")]
    table = parse_archive(build_archive(rows), "00123", ALL).observations
    with pytest.raises(SchemaError, match="duplicate"):
        merge_releases(table, table)
