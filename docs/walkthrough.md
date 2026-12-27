# How TerraScope works

This is a short tour of the features and the code behind them. I built TerraScope around one
question: if someone doubts a number, can I show where it came from?

## 1. Getting the data

TerraScope reads two sources: daily measurements from the German weather service (DWD), and hourly
ERA5 weather model data through Open-Meteo. Each source is a small module that plans its downloads,
fetches them and turns them into one common table. A third source would only need a new module.

If a file looks different from what I expect, TerraScope stops with an error. I prefer that to a
wrong value that nobody notices.

Code: `providers/`

## 2. Storing it safely

Every download becomes a version that never changes. New data makes a new version, and the same data
gives the same version again. A version only becomes visible when its file is complete and checked,
so a crash cannot leave half a dataset behind.

The observations are in Parquet files. PostgreSQL holds everything about them.

Code: `storage/versions.py`

## 3. Doing the work in the background

Downloads can take minutes, so a separate worker does them. If the worker dies, the run starts again
and uses the files it already has. If an old worker wakes up late, its result is thrown away, because
the run belongs to a newer attempt by then.

Code: `services/execution.py`, `worker.py`

## 4. Staying within the limits

Open-Meteo allows a fixed number of calls per day. TerraScope counts its calls in the database and
stops before the limit. The run then waits and continues on its own.

Code: `storage/calls.py`, `services/downloads.py`

## 5. Choosing the stations

I didn't want to pick stations by hand, because that invites the question of why I picked them. A
fixed rule selects 48 stations by complete records, state and elevation. It never looks at trends.
The report also shows the rejected stations and the groups that have too few stations.

Code: `analytics/panel.py`, `reports/`

## 6. Checking the quality

The quality report counts gaps, duplicates and impossible values, but changes nothing. What to do
about a problem is a decision for a person.

When I compare the two sources, I add up the rain over the hours the station really measured. A DWD
rain day ends the next morning, so comparing by calendar date would be wrong.

Code: `analytics/quality.py`, `analytics/align.py`, `analytics/compare.py`

## 7. Calculating and explaining a result

The first calculation is a mean. It needs values for at least 80% of the days, otherwise it gives a
reason instead of a number. It also warns if the station moved or the measuring method changed.

Each result can be traced back to the stored version, the software and the original files.

Code: `analytics/mean.py`, `services/provenance.py`

## 8. Using it

The API and the command line call the same services, so they follow the same rules. Reading is open,
and changing something needs a key. Docker Compose starts the whole system.

Code: `api/`, `cli.py`, `compose.yaml`

## What is still missing

There are no trends or anomalies yet, no upload of your own files and no search by region. Trends and
anomalies come next.

The reasons behind the bigger choices are in [decisions](decisions/), and what I know about the data
is in [datasets](datasets/) and [findings](findings/).
