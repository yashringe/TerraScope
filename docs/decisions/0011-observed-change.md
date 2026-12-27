# 11. A change is a median slope with a block bootstrap interval

**Status:** accepted, 27 December 2026

## Context

The main question is how temperature and precipitation changed from 2015 to 2025. Monthly weather has
extremes, and a warm month is often followed by another one. The usual formula for the uncertainty of
a slope assumes that neither is the case.

## Decision

**Months, not days.** A monthly mean needs 80% of its days and a monthly sum 95%. Nothing is filled in.

**Anomalies.** Each value is compared with the normal of its station and calendar month. The region is
the average of these differences, weighted by the area of the states. If stations are missing in a
month, the others must stand for at least 80% of the weight.

**Theil-Sen slope.** The median of the slopes between all pairs of months. One extreme month hardly
moves it.

**Block bootstrap.** The deviations from the line are cut into blocks of twelve months and redrawn
1,000 times. The spread of the slopes, with a t distribution for the small number of blocks, gives the
95% interval. The start of the random numbers is stored, so a run can be repeated exactly.

**Wording.** Below 30 years, the result has the class `short_period`. Reports then speak of an observed
change, and never of a climate trend. The difference between single years is shown beside it.

**Means and correlations** account for the memory of a series by counting fewer independent months.
When several shifts are tested, all intervals become wider together.

## Checked

- `scripts/measure_intervals.py` measures how often the interval contains the true change. With eleven
  artificial years, it is 91.5 to 93.2%, depending on the weather. This is slightly less than 95%, and
  reports say so. A percentile interval without the t distribution reached only 87 to 89%.
- Slope, correlation and ranks equal those of SciPy, and the memory of a series that of statsmodels.
- A straight rise comes out 1% too small if the normals are taken from the same eleven years, and 4%
  with six years, because each normal then contains a part of the change.

## Alternatives

- **Least squares.** More precise for well-behaved data, but a few extreme months can turn the line.
- **Mann-Kendall test.** It says whether there is a change, but not how large it is.

## Consequences

- For rain, the slope describes typical months. A change only in extreme months would hardly show.
- The interval covers the weather, but no instrument errors and no effect of growing towns.
