# 7. Every result names its inputs and its software

**Status:** accepted, 27 December 2026

## Context

A number such as "10.41 degC" is worth little if nobody can say which data and which program
produced it. Reconstructing that later is impossible, because files, code and providers change.

## Decision

**Inputs are versions, not datasets.** An analysis names one dataset version, and the table
`run_input` stores that before the work starts. "The newest data" is not a valid input, because it
would mean something else tomorrow.

**The attempt records the software, not the request.** The worker does the calculation, and may run
other code than the API that accepted the request. The record holds the Python version, the operating
system, all installed packages and a hash of TerraScope's source files. The version number alone is
not enough, because it stays the same during development.

**Provenance is read, not written.** There is no provenance document that could disagree with the
database. The record is put together from the run, its inputs and its downloads when someone asks.

**Reproducibility is stated, not assumed.** `stored` means that everything the run read is still
there. `download_again` means that something was lost and only the provider can say whether it still
delivers the same file.

**Calculations are pure functions in a registry.** Each operation has a name, a typed input, a typed
result and a function. The API, the command line and the worker use the same entry.

## Rules for the mean

- Only variables that describe a state can be averaged. Rainfall is an amount, so it is refused.
- At least 80% of the days need a usable value. Otherwise there is a reason instead of a number.
- Nothing is filled in. Missing, rejected and absent days are counted separately.
- A gap of more than 31 days, a move of the station or a new measuring method gives a warning.

## Alternatives

- **Storing the Git commit.** It says nothing about uncommitted changes, and an installed package
  does not contain it. The source hash covers both.
- **A provenance standard such as W3C PROV.** Useful for exchange between systems. It can be
  generated from the same tables later.
- **A confidence interval for the mean.** The usual formula assumes independent days, but one warm
  day is often followed by another. It would look far too certain. A suitable method comes with the
  analyses in milestone 3.

## Consequences

- Finding the commit for a source hash means calculating the hash for candidate commits.
- Attempts from before this change have no software record, and the API returns null for them.
- 80% can still hide a missing season. The warning about long gaps makes that visible, but does not
  correct the mean.
