# How TerraScope works

This is a short tour of the features and the code behind them. I built TerraScope around one
question: if someone doubts a number, can I show where it came from?

## 1. Getting the data

TerraScope reads daily measurements from the German weather service (DWD), hourly ERA5 weather model
data through Open-Meteo, and satellite images from NASA. Each source is a small module that plans its
downloads, fetches them and turns them into one common table. The satellite images needed only a new
module and one small change.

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

Every analysis over several years works with months. I compare each station with its own normal for
the same calendar month, so a mountain and a valley can be averaged without mixing up their levels.

A result never comes alone. It has an interval that shows how uncertain it is, or a reason why there
is no number. It also warns if the station moved or the measuring method changed.

Neighbouring months resemble each other, so the usual formulas promise too much. For the change over
a period, I redraw blocks of whole years and look at how much the slope varies. I tested this with
artificial weather where I know the true answer.

Code: `analytics/monthly.py`, `analytics/change.py`, `analytics/correlation.py`,
`analytics/describe.py`

## 8. Asking how fragile the answer is

One number for Germany hides many choices. The study therefore repeats the calculation with other
stations, other states, 500 random panels, another reference period, other years and the second
source. A finding is only called robust if its direction survives all of that. If a comparison could
not be made, the study says so.

Eleven years are short. I call the result an observed change and never a climate trend.

Code: `analytics/sensitivity.py`, `analytics/study.py`, `reports/study.py`

## 9. Looking at unusual months

A strange value can be a broken sensor or a real heat wave. TerraScope first finds the unusual months
and then looks at the neighbouring stations, at the daily values and at ERA5. It gives each month a
label with its evidence. If the evidence is thin, the label is "undetermined". Nothing is deleted.

Code: `analytics/anomalies.py`

## 10. Repeating a result

A run remembers exactly which versions it read. I can repeat it with one command, and TerraScope
compares both results value by value. Each result can also be traced back to the software and the
original files.

Code: `services/analysis.py`, `analytics/repeat.py`, `services/provenance.py`

## 11. Asking in plain language

I can ask "Did it get warmer in Germany between 2015 and 2025?" and get an answer with its uncertainty,
its limits and its source. If something is missing, such as the period, the assistant asks for it.

I don't trust a language model with numbers. It only marks which of my words mean the place, the period
and the task. Normal code checks these words, looks up the station and starts the calculation. The model
may also write a short summary, but with placeholders instead of numbers. Code fills them in, and throws
the summary away if it breaks a rule.

It answers seven kinds of question: change, statistics, seasons, correlation, comparison with ERA5,
unusual months, and which data there are. Without a model, fixed rules read the question. They work for
simple sentences only.

Code: `assistant/`, `services/assistant.py`

## 12. Measuring the assistant

I wrote 80 conversations with a known right outcome, among them vague questions, impossible dates,
broken calculations and attempts to trick the assistant. One command plays them with artificial weather
and counts what went right. I kept 30 of them away from the development, so I can't fool myself.

Code: `evaluation/`

## 13. Using it

The API and the command line call the same services, so they follow the same rules. Reading is open,
and changing something needs a key. Docker Compose starts the whole system.

Code: `api/`, `cli.py`, `compose.yaml`

## 14. Letting other programs use it

A program with its own language model can call my calculations through a standard called MCP. It gets
the same numbers as someone who uses the API, with the uncertainty, the limits and the source.

I left out everything that downloads data, because a foreign model should not use up my daily limit. If
a value is missing, the tool says which one, so the program can ask its user. Long calculations return
a run number, and the program fetches the result later.

Code: `mcp/`

## 15. Looking from space

For each German state, I can show how green it was, every 16 days. The numbers come from satellite images
of NASA with pixels of about 230 m.

Clouds are the hard part. NASA says how good each pixel is, and I only use those with a clear view. A pixel
on the border counts with the part that lies in the state. I checked this on a small grid that I can
calculate by hand. If clouds hide more than half of the state, I keep the value but mark it as rejected,
and no calculation uses it.

After that, a state behaves like a station. The seasons, the change and the correlation with the weather
use the same code as for temperature. One thing is different: I compare years only from April to October,
because most winters are too cloudy.

There are two satellites, Aqua and Suomi NPP. I never mix them, because a change of satellite can look like
a change of the plants. But where both have images, one can check the other.

Code: `providers/vegetation/`

## 16. Showing it to someone

`terrascope demo` runs the usual commands one after the other, with one real station. It prints each command
first, so there is nothing to look up. I wanted a new user to see a real result in the first minutes.

Code: `cli.py`

## 17. The dashboard

The first version had only a command line and an API, and nothing to look at. Now <http://localhost:8000> opens
a start page: the newest study, the changes with their intervals, and a map. Each dot leads to a page with the
charts of that place, the quality of its data and the files they came from.

The pages have no buttons that change something, so they need no login. A year with a missing month is left
out of the chart and named below it. A change is only called clear if its interval does not contain zero.

Code: `services/dashboard.py` collects, `analytics/overview.py` calculates, `reports/dashboard.py` draws

## What is still missing

You cannot upload your own files yet, the dashboard cannot start any work, and the assistant does not answer
questions about vegetation. The full list is in [limitations](limitations.md), and [architecture](architecture.md) shows how the parts fit together.

The reasons behind the bigger choices are in [decisions](decisions/), and what I know about the data
is in [datasets](datasets/) and [findings](findings/).
