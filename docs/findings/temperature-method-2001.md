# Finding: the change of the daily mean temperature in 2001

**Question.** In April 2001, most DWD stations changed how they calculate the daily mean temperature.
How much of a later "warming" or "cooling" could come from that change alone?

**Method.** `scripts/measure_temperature_methods.py` applies both rules to the same hourly values:

- old: the readings at 07:30, 14:30 and 21:30 CET, with the last one counted twice, divided by 4
- new: the mean of all 24 hours

It used 16 stations of the panel, from the coast to the Wasserkuppe (920 m), and all days from 1996
to 2025 with 24 hourly values. That is about 10,900 days for each station, and 8,294 for Jena.

**Result.** New minus old method, in °C:

| | Jan | Feb | Mar | Apr | May | Jun | Jul | Aug | Sep | Oct | Nov | Dec | Year |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Mean of the stations | -0.08 | -0.08 | -0.05 | -0.09 | -0.15 | -0.20 | -0.13 | -0.01 | 0.05 | 0.00 | -0.04 | -0.07 | **-0.07** |
| Lowest station | -0.12 | -0.17 | -0.16 | -0.21 | -0.29 | -0.32 | -0.27 | -0.13 | -0.05 | -0.13 | -0.10 | -0.11 | -0.14 |
| Highest station | -0.03 | -0.02 | 0.04 | 0.00 | 0.01 | 0.04 | 0.06 | 0.13 | 0.19 | 0.08 | 0.02 | 0.00 | 0.01 |

**What it means.** The new rule gives lower temperatures at most stations, so the change hides a
small part of a warming instead of creating one. The effect differs between places and months. It is
almost zero on the coast and largest inland in June. One correction for all stations would therefore
be wrong.

**What follows for TerraScope.** Nothing is corrected. An analysis that crosses April 2001 gives a
warning. Anomalies in milestone 3 must state this effect, or use a period after 2001.

**Limits.** Hourly values exist for full hours only, so each reading is the mean of the two
neighbouring hours. Changes of instruments and moves are a separate matter, and are not measured here.
