# 8. The panel is chosen by a rule that never sees a trend

**Status:** accepted, 27 December 2026

## Context

Results for "Germany" depend on which stations are used. Choosing them by hand invites the
question whether they were chosen for their result.

## Decision

**All active stations are examined.** A run downloads the files of all stations that measured until
the end of the period, 561 at the moment, and stores the outcome for each of them.

**Criteria for 1991 to 2025.** For temperature and rainfall, at least 95% of the days must have a
value, and no gap may be longer than 31 days. All positions of the station must lie within 50 m of
elevation. 176 stations pass.

**Shares.** Each state gets one station, and the others follow the area of the states (Sainte-Laguë
method). Within a state, the elevation bands below 200 m, 200 to 500 m and above 500 m follow the
stations of the network.

**Ranking.** Completeness in whole percent, then fewer moves, then the largest distance to the
stations already chosen, and finally the ID. The same files always give the same panel.

**Weights.** A small state has more stations per area than a large one. For a national average, each
station gets a weight: the area of its state divided by its number of stations there.

**A panel is a run.** Its result holds the criteria, all stations and the reasons for each rejection.
There is no separate table that could disagree with it.

**Thin groups are named.** Fewer than three stations cannot speak for a group. The report lists such
groups, and results must not be extended to them.

## Definitions

- **Moved:** at least 100 m, or 5 m of elevation. Smaller changes in the files are corrections of
  the coordinates.
- **Coast:** within 50 km of the coast in Natural Earth 1:10 million.
- **Urban:** inside a built-up area of Natural Earth, mapped around 2002. This is a rough measure.
- **Climate:** the temperature part of the Köppen-Geiger classes, with 0 °C as the limit between C
  and D, from each station's own record.

## Alternatives

- **All 176 stations.** Better statistics, but almost four times as many calls for the second source.
  The size is a parameter, up to 200.
- **A random sample.** Free of preference, but it can leave out whole states.
- **PostGIS for distances.** Needed once users ask for regions. Here, 80 lines without any dependency
  do the same.

## Consequences

- Complete records are rare on high mountains. No station of the panel lies in the climates of the
  highest places.
- Two chosen stations can be neighbours, because completeness counts more than distance. Braunlage
  and Schierke are an example.
- A station that closes later stays in this panel. A new selection gives a new panel.
