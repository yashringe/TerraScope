# 10. Quality reports find, and never change

**Status:** accepted, 27 December 2026

## Context

Environmental data has gaps, repeated rows and impossible values. A program that silently repairs
them produces clean files that nobody can check.

## Decision

**A report counts and names. It changes nothing.** It contains the values without a number, the
missing rows, duplicates, values outside the period, implausible values, long repetitions of one
value and the longest gap.

**Missing and absent are different.** Missing means that the provider delivered a row without a value.
Absent means that there is no row at all. Every expected interval is counted exactly once, so
values, missing and absent intervals add up.

**A finding is not a verdict.** A temperature above 45 °C is probably wrong, but 0 mm for three weeks is
a drought. Repeated zeros of an amount are therefore not reported.

**Reports are calculated on request.** A version never changes, so its report can only become
outdated by better rules. `rule_set` names the rules that were used.

**Sources are compared over the windows of the station.** Rain that a DWD station reports for 1 July
fell until 05:50 UTC on 2 July. Hourly values are added up over exactly that window. A sum needs 23
of the 24 hours and a mean 20, because a sum with a gap is always too small.

**Agreement is called internal consistency.** ERA5 has used station temperatures, so it cannot
confirm them independently. The result says so in the field `validation_type`.

## Alternatives

- **Removing or marking bad rows during ingestion.** Changing a rule would then change old data.
- **A framework such as Great Expectations.** Good for checking tables against rules. Here, most of
  the work is counting time intervals, which it does not do.

## Consequences

- Stored versions cannot contain duplicates, because publishing refuses them. The count matters once
  users can upload their own files.
- The limits for implausible values fit Germany. Other regions need their own.
