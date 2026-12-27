# Walkthrough 4: one system, three entrances

Until now, TerraScope was a library with a worker. This step makes it a system that others can use.
Read the files in this order.

## 1. Putting the parts together. `services/system.py`

`assemble` connects the database, the files, the provider and the services. The API, the command
line and the worker all call it, and tests call it with a fake provider. This is called a
**composition root**: one place knows the concrete parts, and all others receive them.

`open_system` also checks that the database is up to date and belongs to the storage directory.

## 2. A request becomes a run. `api/app.py`

`start_ingestion` has three lines, because the rules are in the service. It answers **202 Accepted**,
which means "I will do this", with the address of the run in `Location`.

If the answer gets lost, the client cannot know whether the run exists. It can send the request
again with the same `Idempotency-Key`, and receives the original run. The same key with other
content is a conflict, because one of the two requests must be a mistake.

An impossible request, such as a station ID with four digits, is refused immediately with 422. The
provider's `check` makes that decision without using the network.

## 3. Protection

- The key check is attached to the router and not to each route. A new writing route is protected
  even if its author does not think about it.
- `hmac.compare_digest` takes equally long for every wrong key. A normal comparison stops at the
  first different character, so its duration could reveal the key bit by bit.
- `BodyLimit` counts the bytes that arrive. The `Content-Length` header is only a claim.

## 4. Pages. `storage/catalogue.py`

A page ends with a **cursor**, which contains the time and ID of its last record. The next page
starts after that record, even if new runs arrived in the meantime. The ID is needed because two
records can have the same time. A cursor comes back from outside, so it is checked like any input.

## 5. Metrics. `storage/statistics.py` and `api/metrics.py`

`/metrics` describes the system, not the data: waiting runs, their longest wait, failures by reason,
durations, damaged files and living workers. The ID of a run is never a label, because each new label
value creates a new time series that the monitoring system has to keep.

## 6. Containers. `Dockerfile` and `compose.yaml`

- The image is built in two stages. The final one has no build tools and runs without root rights.
- The dependency layer comes before the source code, so a code change does not install them again.
- `.dockerignore` lists what may enter the image, not what must stay out. A new secret file is
  therefore excluded without anyone thinking of it.
- `migrate` runs once, and the others wait for its success.
- `live` says that the process responds, `ready` that it can answer requests. A lost database
  makes the API unready, but restarting the API would not help.

## What the tests do

`tests/integration/test_api.py` sends every writing request without a key, with a wrong key and to a
server without a key. Another test compares that list with the API description, so nobody can add a
writing route and forget to test it.

The tests also found that a rejected API key was repeated in the error message, where it could have
reached a log file. `hide_input_in_errors` in `config.py` prevents that.

## What this step does not do yet

- The API describes versions, but does not deliver observations.
- There is no request rate limit. It comes with the load test in milestone 7.
