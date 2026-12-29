# 19. Satellite images become one value for a state

**Status:** accepted, 28 December 2026

## Context

The vegetation index comes as images. Eleven years of Hesse have about 400,000 pixels in each of 252 images.
The other parts of TerraScope work with one value for a place and a time.

## Decision

**The images stay in the store of raw files, and only the average of a state enters the table.** All
calculations, reports of quality and records of origin then work without a change.

**Two satellites, two datasets.** The first choice was VIIRS on Suomi NPP, but the service has its images
only until June 2024. MODIS on Aqua covers 2015 to 2025 with one instrument, so it is the main dataset. Its
orbit drifts since December 2021. The older satellite is therefore checked with the newer one in the years
that both have. They are never joined.

**The subset service of ORNL DAAC instead of AppEEARS.** The plan named AppEEARS. It needs an account,
and its access token expires after two days. ORNL DAAC gives the same pixels of the same product without
an account. The price is that it returns only ten dates at once, and a rectangle around the state.

**The share of each pixel is calculated exactly,** by cutting the shape of the state with the squares of the
grid. This needs one small library (Shapely) and no reader for satellite formats.

**Files are read together.** The index and the quality of a pixel are in separate files. A provider now
gets all files of a request at once, instead of one by one.

**Months are weighted by days.** For the calculations, each day has the value of its composite. Then a month
with 16 days of one and 15 of another is averaged correctly. The operation `statistics` refuses the
index, because "the highest day" would have no meaning.

**The limit of half a state** is a compromise. A lower one lets a sunny corner speak for the whole state. A
higher one leaves out more composites with clouds.

**Years are compared from April to October.** With all twelve months, too many winters are missing, and no
change can be calculated. The variable itself carries this season, so no calculation can forget it. A result
says how many months of a year it uses.

**A third of its days is enough for a month.** At first it was half. Then a month was lost if one of the
two composites that share it had clouds. This rule was changed after seeing the gaps in real data.

## Consequences

- There is no map of single pixels, although the raw files would allow it.
- The panel of stations and the study of Germany do not use the index.
- The assistant does not understand questions about vegetation yet.
