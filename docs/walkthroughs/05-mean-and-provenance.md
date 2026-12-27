# Walkthrough 5: a number and its origin

This step adds the first calculation. The mean itself is easy. The work is in saying honestly what
it is based on. Read the files in this order.

## 1. The calculation. `analytics/mean.py`

`calculate_mean` gets a table and returns a result. It opens no file and no database, and
`lint-imports` keeps it that way. Such a **pure function** can be tested with ten invented days.

Three details:

- **Which day is it?** A German temperature day can start at 23:00 UTC on the day before. The code
  takes the middle of the interval, which is always on the right day.
- **Four counts.** Used, missing, rejected and absent days add up to the length of the period. A
  day that the provider reported without a value is different from a day that is not in the file.
- **No value is also a result.** Below 80% the run ends as `insufficient_data` with a reason. That
  is not an error, because the program worked correctly.

## 2. The registry. `analytics/operations.py`

Each operation is listed once, with its input and result types. The API publishes their schemas at
`/api/v1/operations`. A second operation needs a new entry, but no new route.

## 3. Warnings. `services/analysis.py`

`find_warnings` compares the period with the station history that the ingestion stored. A new
thermometer or a new location can shift the values although the climate did not change.

The station near Marburg shows why this matters. Its mean from 1994 to 2023 uses 80.1% of the days,
just enough. But almost six years in a row are missing, the station moved, and its method changed.
The result says all three.

## 4. The software. `storage/software.py`

`hash_source` combines all source files into one hash. Changing one character changes it. Line
endings are ignored, because Windows and Linux may store the same file differently.

## 5. Following the chain. `services/provenance.py`

`of_run` returns a run and its inputs, and calls itself for the run that made each input. It ends
at the files from DWD, with their addresses, times and checksums. Try it:

```console
docker compose exec worker terrascope provenance RUN_ID
```

## What the tests do

One test calculates a mean directly from the original DWD file, without any TerraScope code, and
compares the two. Others remove stored files and check that the provenance no longer promises an
exact repetition.

## What this step does not do yet

- There is no command that repeats a run and compares the results. It comes with the analyses.
- The mean has no uncertainty. The decision record explains why.
