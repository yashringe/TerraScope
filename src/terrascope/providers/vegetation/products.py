"""The satellite products that a vegetation index can come from."""

from dataclasses import dataclass
from datetime import date

NO_DATA = -1
WATER = -4


@dataclass(frozen=True, slots=True)
class Product:
    """One product of the subset service, and how its pixels are judged."""

    dataset_id: str
    name: str
    title: str
    citation: str
    documentation_url: str
    method: str
    prefix: str
    """Start of the names of its layers."""

    pixels_per_tile: int
    """Along one side of a tile. All products share the same tiles of about 1112 km."""

    pixels_per_km: int
    """The service counts with 500 m or 250 m, although the pixels have 463 m or 232 m."""

    first_composite: int
    """Day of the year on which the first composite starts."""

    first_day: date
    last_day: date
    ranks: dict[int, str]
    """The judgement of NASA for each pixel."""

    usable: tuple[int, ...]

    @property
    def ndvi(self) -> str:
        """Name of the layer with the index."""
        return f"{self.prefix}_NDVI"

    @property
    def reliability(self) -> str:
        """Name of the layer with the judgement."""
        return f"{self.prefix}_pixel_reliability"


AQUA = Product(
    dataset_id="modis-ndvi-16day",
    name="MYD13Q1",
    title="Vegetation index of the German states every 16 days, from Aqua MODIS",
    citation=(
        "Didan, K.: MODIS/Aqua Vegetation Indices 16-Day L3 Global 250m SIN Grid V061."
        " NASA LP DAAC. https://doi.org/10.5067/MODIS/MYD13Q1.061"
    ),
    documentation_url="https://doi.org/10.5067/MODIS/MYD13Q1.061",
    method="MYD13Q1 version 6.1, best observation of 16 days, pixels of 250 m",
    prefix="250m_16_days",
    pixels_per_tile=4800,
    pixels_per_km=4,
    first_composite=9,
    first_day=date(2002, 7, 4),
    last_day=date(2026, 12, 11),
    ranks={0: "good", 1: "marginal", 2: "snow or ice", 3: "cloud", NO_DATA: "no data"},
    usable=(0, 1),
)

SUOMI_NPP = Product(
    dataset_id="viirs-ndvi-16day",
    name="VNP13A1",
    title="Vegetation index of the German states every 16 days, from Suomi NPP VIIRS",
    citation=(
        "Didan, K., Barreto, A.: VIIRS/NPP Vegetation Indices 16-Day L3 Global 500m SIN Grid"
        " V002. NASA LP DAAC. https://doi.org/10.5067/VIIRS/VNP13A1.002"
    ),
    documentation_url="https://doi.org/10.5067/VIIRS/VNP13A1.002",
    method="VNP13A1 version 2, best observation of 16 days, pixels of 500 m",
    prefix="500_m_16_days",
    pixels_per_tile=2400,
    pixels_per_km=2,
    first_composite=1,
    first_day=date(2012, 1, 17),
    last_day=date(2024, 6, 9),
    ranks={
        0: "excellent",
        1: "good",
        2: "acceptable",
        3: "marginal",
        4: "pass",
        5: "questionable",
        6: "poor",
        7: "cloud shadow",
        8: "snow or ice",
        9: "cloud",
        10: "estimated",
        11: "long-term average",
        NO_DATA: "no data",
        WATER: "water",
    },
    usable=(0, 1, 2, 3),
)
"""The service has no images of this satellite after June 2024, although NASA made them."""

PRODUCTS = (AQUA, SUOMI_NPP)
