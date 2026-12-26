"""Shared fixtures."""

import io
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

SAMPLES = Path(__file__).parents[1] / "data" / "samples" / "dwd"

HEADER = (
    "STATIONS_ID;MESS_DATUM;QN_3;  FX;  FM;QN_4; RSK;RSKF; SDK;SHK_TAG;  NM; VPM;  PM; TMK;"
    " UPM; TXK; TNK; TGK;eor"
)
MODERN_RAIN = "06:00 - 06:00 FT. UTC (05:51-05:50 FT.UTC)"
MODERN_TEMPERATURE = "arithm.Mittel aus mind. 21 Stundenwerten"


def data_row(day: str, rain: str = "1.0", temperature: str = "10.0", level: str = "10") -> str:
    return (
        f"        123;{day};-999;-999;-999;{level:>5};{rain:>6};   4;-999;   0;-999;-999;-999;"
        f"{temperature:>7};-999;-999;-999;-999;eor"
    )


def regime_row(parameter: str, method: str, first: str = "20010401", last: str = "20251231") -> str:
    return f"123;{first};{last};Test;{parameter};text;unit;source;{method};;;eor;"


ArchiveBuilder = Callable[..., bytes]


@pytest.fixture
def build_archive() -> ArchiveBuilder:
    """Build a synthetic DWD archive for a fictional station 00123."""

    def build(
        rows: list[str],
        regimes: list[str] | None = None,
        header: str = HEADER,
        extra_members: dict[str, str] | None = None,
    ) -> bytes:
        if regimes is None:
            regimes = [regime_row("RSK", MODERN_RAIN), regime_row("TMK", MODERN_TEMPERATURE)]
        parameter_header = (
            "Stations_ID;Von_Datum;Bis_Datum;Stationsname;Parameter;Parameterbeschreibung;Einheit;"
            "Datenquelle;Zusatz-Info;Besonderheiten;Literaturhinweis;eor;"
        )
        geography = (
            "Stations_id;Stationshoehe;Geogr.Breite;Geogr.Laenge;von_datum;bis_datum;Stationsname\n"
            "  123;  240.00; 50.8113;  8.7698;20010401;        ;Test"
        )
        members = {
            "produkt_klima_tag_x_00123.txt": "\r\n".join([header, *rows, ""]),
            "Metadaten_Parameter_klima_tag_00123.txt": "\r\n".join(
                [parameter_header, *regimes, "generiert: 01.01.2026 -- DWD --"]
            ),
            "Metadaten_Geographie_00123.txt": geography,
        } | (extra_members or {})
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, text in members.items():
                archive.writestr(name, text.encode("latin-1"))
        return buffer.getvalue()

    return build


@pytest.fixture(scope="session")
def historical_sample() -> bytes:
    return (SAMPLES / "03164_historical.zip").read_bytes()


@pytest.fixture(scope="session")
def recent_sample() -> bytes:
    return (SAMPLES / "03164_recent.zip").read_bytes()
