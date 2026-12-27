# 13. An unusual month gets a label with evidence, and stays in the data

**Status:** accepted, 27 December 2026

## Context

A score can say that a value is rare. It cannot say whether a sensor failed or the weather was extreme.

## Decision

**Finding.** Each month is compared with the median of the same calendar month at its station. The
distance is divided by the median deviation, so past extremes do not hide new ones. From a score of 3.5,
a month is unusual. For rain, the cube root is used, because wet months can be much further from normal
than dry ones.

**Weighing.**

| Evidence | Label |
|---|---|
| The five nearest stations show the same departure | `plausible_event` |
| The daily values are implausible or stuck, or the value fits another unit | `suspected_data_error` |
| Both, or neither | `undetermined` |

**ERA5 is named but does not decide.** It shares inputs with the stations, so it is weak support.

**Nothing is removed.** The label is information for a person.

## Consequences

- One wrong day inside a normal month is not found here. The quality report covers it.
- With thousands of station months, a few are unusual by chance. Reports say how many were examined.
- Summer rain can hit one station and miss its neighbours. Such months stay `undetermined`.
