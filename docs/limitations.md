# Limitations

This page lists what to know before trusting a result. The [dataset cards](datasets/) and
[findings](findings/) have the details.

## What the results can say

- **Eleven years are not a climate.** TerraScope calls a change over less than 30 years an observed change.
- **A correlation is not a cause.** Every result of `correlate` says so.
- **The panel is a sample.** 48 stations stand for Germany. TerraScope does not correct a
  series if its station moved or its surroundings changed.
- **The intervals are slightly too narrow.** In simulations with a known answer, the 95% interval of a change
  contained the truth in about 90 to 93% of cases.
- **The stations are not independent of ERA5.** ERA5 uses observations of weather stations, so agreement
  between the two is no proof.
- **The comparison with ERA5 for 2015 to 2025 is still missing,** so the main finding is preliminary.

## What the data can say

- **Germany only.** Daily temperature and precipitation, and the vegetation index of whole states.
- **No imputation.** Missing values stay missing. A month with too few days has no value.
- **Vegetation only from April to October,** because clouds hide most winters. The main satellite drifts since
  December 2021, and the effect on the index is not known.

## The dashboard

- **It only shows.** Downloads and calculations are started on the command line or through the API.
- **Everyone who can open the address can read it.** With the settings in `compose.yaml`, that is only your own
  computer. Conversations with the assistant are not shown.
- **The charts of a place show stored values.** They do not correct for moves and new instruments, but the page
  lists them. It does not refresh by itself.

## The assistant

- **It is often wrong in new situations.** In 30 conversations kept back from the development, 25 were right,
  with the rules and with a small language model. [Several targets were missed](findings/assistant.md).
- **It understands English** and questions about temperature and precipitation, and none about vegetation.
- **Names of places need a panel.** Before `panel select`, it only knows station numbers such as 03987.

## The software

- **One user on one computer.** There is one API key and no user accounts. Everyone who can reach the API can
  read. The ports are open to this computer only, and the API has no encryption (HTTPS).
- **No upload of own files.** NetCDF and GeoTIFF are not supported either.
- **It depends on free services.** Open-Meteo has a daily limit, and NASA's service can be slow. TerraScope
  waits or continues later, but cannot make them faster.
- **Tested automatically on Linux only.** On Windows and macOS, use Docker.
