# Dataset card: hourly ERA5-Land temperature and ERA5 precipitation

| Property | Value |
|---|---|
| Producer | Copernicus Climate Change Service at ECMWF |
| Retrieved through | [Open-Meteo](https://open-meteo.com/en/docs/historical-weather-api), no account |
| TerraScope identifier | `era5-hourly` |
| Origin | Reanalysis: a weather model that was corrected with observations. **Not a measurement** |
| Resolution | One value per hour, for the grid cell at a position |
| Variables used | `air_temperature` in °C from ERA5-Land (0.1°), `precipitation_sum` in mm from ERA5 (0.25°) |
| Licence | CC BY 4.0. The free service of Open-Meteo is only for non-commercial use |
| Independent of the DWD stations? | No. ERA5 uses temperature observations of weather stations |

## Why two models

The first plan was to take both variables from ERA5-Land. Open-Meteo offers no rainfall for that model:
its values are all empty. ERA5 has rainfall, on a coarser grid. The two variables therefore describe
areas of different size, about 9 and 25 km across.

## What each value stands for

- **Temperature** is the value at the stated moment. It is given to the hour that starts then.
- **Rainfall** is the sum of the hour *before* the stated moment. The value at 07:00 belongs to
  06:00 to 07:00.

## Known limitations

- **No temperature at sea.** ERA5-Land covers only land. In the panel of 48 stations, five on the
  coast have no temperature: Arkona, Cuxhaven, List auf Sylt, Norderney and Rostock-Warnemünde. The
  values are stored as missing, and nothing from a neighbouring cell takes their place.
- **The elevation is that of the grid cell.** A mountain station lies higher than the mean of its
  surroundings, so the source is too warm there. Open-Meteo can correct this with an elevation model.
  TerraScope switches that off (`elevation=nan`), because a hidden correction would look like data.
- **A grid cell smooths rain.** It has more days with a little rain and fewer extremes than a rain gauge.
- **Recent values are provisional.** The last five to six days are missing, and ECMWF replaces the
  first version after two to three months. TerraScope downloads a file again unless it ended more
  than 120 days before.

## Limits of the service

Open-Meteo allows 600 calls in a minute, 5,000 in an hour and 10,000 in a day. More than two weeks at
one place count as several calls, so one station and year costs about 26. TerraScope keeps to 90%.
A panel of 48 stations over 11 years needs about 13,800 calls, so it takes a little more than a day.
