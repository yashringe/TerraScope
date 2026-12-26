# 5. TerraScope decides about retries, and every attempt gets its own job

**Status:** accepted, 27 December 2026

## Context

Procrastinate stores jobs in PostgreSQL, so a run and its job can be created in one transaction.
It can also retry a failed job, but it writes that in a transaction of its own. A crash between
"the attempt failed" and "the job will be retried" would leave a run that nobody works on.
Procrastinate also detects jobs of dead workers, but does not act on them.

## Decision

A run is the record of the work, and a job is only its transport. Ending an attempt and queueing
the next job happen in one transaction, and the run stores the ID of the only job that may
execute it. Every minute, a recovery task closes the jobs of dead workers and then looks for
unfinished runs without a living job.

| What happened | Next step | Limit |
|---|---|---|
| Temporary provider or database error | Again after 30 s, doubling each time, or later if the provider asks | 5 failures |
| Worker lost | Again at once | 3 losses |
| Worker shut down in order | Again at once | None |
| Any other error | The run fails | None |

One ingestion per dataset runs at a time. The lock is a `mutex`: a run that waits for its
retry does not hold it.

## Alternatives

- **The queue's own retries.** Less code, but two transactions and two places that know the state.
- **Celery with Redis.** Widely used, but a second service, and no shared transaction with the runs.

## Consequences

- Recovery examines runs, not jobs. It also helps when a job disappears for an unknown reason.
- With the default times, a run whose worker was killed continues after 30 to 90 seconds. One
  measured case took 58 seconds.
- A worker that slept for long may find that it was removed from the queue's list. It then exits
  with an error, so whatever starts the worker must restart it.
- A download in progress is not interrupted. Cancelling and shutting down take effect afterwards.
