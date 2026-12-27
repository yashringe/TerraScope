# 9. Limits of a provider are kept in the database

**Status:** accepted, 27 December 2026

## Context

Open-Meteo allows 10,000 calls a day, and the panel needs more. A program that only reacts to the
error of the provider has already broken the rule. One that counts in memory forgets everything
when it restarts.

## Decision

**Every download is recorded before it starts,** with its cost, in the table `provider_call`. A lock
makes checking and recording one step, so two workers cannot use the last free call together.

**TerraScope keeps to 90% of each limit,** because other programs may share the network address.

**A pause of up to 65 seconds is waited for. A longer one ends the attempt.** The run gets the status
`waiting` and a job for the time at which the budget allows its next download. The worker is free
for other work meanwhile. A pause is not a failure and does not count as one.

**One download is one calendar year of one station.** Finished years are stored, so an interruption
costs at most one download.

**Files that cannot change are downloaded once.** The name of a historical DWD file contains its
period. A year of ERA5 is final after 120 days. Other runs use the stored copy, and their provenance
shows the original time of the download.

**Repeating a panel command is safe.** It keeps every run that succeeded or is still at work, and
starts new ones only for stations that failed or were cancelled.

## Alternatives

- **Waiting inside the worker for hours.** It would block one of four places, and look like a hang.
- **One run for the whole panel.** A single unreadable file would stop 47 good stations.
- **An account with higher limits.** Costs money, and only moves the limit.

## Consequences

- The table grows by one row for each download. A full panel adds about 600 rows.
- The HTTP client repeats a failed download up to twice, which counts as one call. The 10% cover that.
- Another program at the same address can still use up the limit. Then the provider's own answer
  pauses the run.
