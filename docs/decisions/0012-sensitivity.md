# 12. A finding is robust only if its direction survives other choices

**Status:** accepted, 27 December 2026

## Context

The interval of a slope covers the weather. It does not cover the choices of the person who made the
analysis: which stations, which years, which source.

## Decision

**One choice at a time.** The study repeats the estimate with each of these:

| Choice | Variants | Must agree |
|---|---|---|
| Individual stations | each station of the panel | 90% |
| States | one state left out at a time | all |
| Random panels | 500, with the same number for each state and elevation band | 90% |
| Less complete records | a panel from stations with 80% of the days and gaps up to a year | yes |
| Reference period | 1991 to 2020, and the analysed years | all |
| First and last year | each moved by one and two years | all |
| Data source | ERA5 and DWD at the same stations and days | all |

**Three verdicts.** `robust` if the direction holds everywhere, `sensitive` if a choice changes it, and
`incomplete` if nothing changes it but a comparison lacks its data. An incomplete test is never called
robust. A `sensitive` finding names the choice.

**Two expectations were written down before the first run.** The reference period should barely matter,
and the first and last year should matter most. For the average of Germany, both were right: another
reference period changes the slope by 4% for temperature and 11% for rain, while other years change it
by up to 70% and 130%. Single stations differ even more.

## Notes

- 90% is also enough for individual stations. With 48 of them, one contrary station would otherwise
  decide the verdict.
- Lowering the completeness to 80% alone admits no further station, because the limit of 31 days for a
  gap already excludes them. The relaxed panel therefore also allows gaps up to a year.
- `robust` is about the direction only. The interval can still include zero, and reports show both.

## Consequences

- The random panels need the data of all suitable stations, so they are retrieved as well.
- The versions are chosen when a study is submitted. Data that arrives later cannot change what it reads.
