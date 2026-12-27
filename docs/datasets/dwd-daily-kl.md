# Dataset card: DWD daily station observations (daily KL)

| Property | Value |
|---|---|
| Provider | Deutscher Wetterdienst (DWD) |
| Dataset identifier | `urn:wmo:md:de-dwd-cdc:obsgermany-climate-daily-kl` |
| TerraScope identifier | `dwd-daily-kl` |
| Coverage | Stations in Germany, from 1781. TerraScope accepts 1987 onwards |
| Resolution | One value per station and day |
| Variables used | `TMK` mean air temperature in °C, `RSK` precipitation in mm |
| Licence | CC BY 4.0 |
| Retrieval | ZIP files over HTTPS, no account |
| Independent of ERA5-Land? | No. ERA5 uses station observations of temperature |

## Releases

`historical` files are updated once a year after quality control. `recent` files cover about the
last 500 days, are updated daily and can still change. When both contain a day, the historical
value wins and the merge reports how many values differed.

## Known limitations

- **Missing days usually have no row.** Station 03164 lacks 2,985 days of precipitation by DWD's
  own count, but its file contains only 4 rows with the missing code -999.
- **The daily temperature mean changed method**, in April 2001 at most stations. Before, it was
  calculated from three readings as (T1 + T2 + 2 × T3) / 4. Since then it is the mean of at least
  21 hourly values. The change falls inside the 1991 to 2020 reference period. Its size was
  [measured](../findings/temperature-method-2001.md): 0.07 °C lower on average, more in summer.
- **The rainfall window changed as well**, from 07:30 CET to 05:50 UTC.
- **Stations move.** The archive lists coordinates and elevation for each span of time.
- **Some stations measure only one variable.** Their other columns contain only -999.

## Assumptions made by TerraScope

- The three-reading temperature mean is given the window 00:00 to 24:00 CET. The source states the
  formula but no exact window.
- The hourly temperature mean is given the window 00:00 to 24:00 UTC, which the source states for the
  daily minimum and maximum of the same period.
- DWD quality levels 1 and 2 become `unchecked`. Level 3 and above become `ok`.
- The newest measurement rule stays in force after its listed end, because the metadata is
  generated less often than the data.
