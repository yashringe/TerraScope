# Walkthrough 3: work that survives its worker

An ingestion can take minutes, and later analyses longer. A web request cannot wait for that, and a
background thread dies with its process. This step moves the work to a separate worker. Read the
files in this order.

## 1. One transaction for the run and its job. `storage/queue.py`

`dispatch` inserts the job on the database connection of its caller. If the caller's transaction
fails, neither the run nor the job exists. With a separate message broker, you would have to
choose which of the two to write first, and either order can lose something in a crash. This is
known as the **dual-write problem**.

## 2. What happens when work ends. `services/execution.py`

`RunExecutor.execute` performs one attempt, and `_record` turns an exception into a decision. Only
the type of the exception matters, which is why `TransientProviderError` was separated from
`PermanentProviderError` in the first step.

Two details in `retry_delay`:

- The wait doubles after each failure and has a random part, so failed runs do not return together.
- If the provider names a time, TerraScope never comes back earlier.

## 3. How a dead worker is noticed. `worker.py`

A dead process cannot report its death. The worker therefore writes a **heartbeat** every 10 seconds,
and is considered dead after 30 seconds of silence.

Silence does not prove death. The computer may only be sleeping. The rule is allowed to be wrong,
because the attempt number from the second step protects the result: a worker that wakes up late
finds that its attempt no longer owns the run, and its result is discarded. Detection may be a guess
as long as the commit is exact.

## 4. Recovery looks at runs. `recover_runs`

Recovery does not ask "which jobs failed?" but "which unfinished runs have no living job?" The
second question also covers causes that nobody listed.

A run that loses its worker three times ends as failed. Something in it may be killing the
process, for example by using all memory, and would otherwise do so forever.

## 5. Stopping on request

`cancel` ends a waiting run at once. A running one gets a mark, and the worker checks it between
downloads and again inside the commit transaction. A run therefore ends either as cancelled or with
a complete version, never with both.

An orderly shutdown uses the same checks, but returns the run to the queue. It does not count as a
failure, because the run did nothing wrong.

## What the tests do

`tests/integration/test_worker.py` starts real worker processes and kills, freezes and stops them.
These tests found a mistake that no other test could: the list of queue names was a tuple, which
the type checker accepted and PostgreSQL did not.

## What this step does not do yet

- Runs are queued by a script. The REST API and the command line come next.
- Nothing restarts a worker that exits. The Docker setup will.
