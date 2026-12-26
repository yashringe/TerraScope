# Walkthrough 2: storing data so that a crash cannot corrupt it

The first step produced a table in memory. This one stores it as a version that never changes and
can always be traced to the bytes it came from. Read the files in this order.

## 1. States. `domain/lifecycle.py`

A dataset version is `pending`, `validating`, `ready` or `failed`. A file is `present`, `missing` or
`orphaned`. They are separate because an orphaned file has no version that could hold its state.

## 2. Five steps. `storage/versions.py`

| Step | What happens | If the process dies right after it |
|---|---|---|
| Declare | Insert the row as `pending` | A row without files |
| Stage | Write the Parquet file to `staging` and flush it | A file no reader looks for |
| Validate | Read the file back, check it, compute its hash | The same |
| Publish | Rename the directory to its final path | A final file whose row is not `ready` |
| Commit | Set `ready` and end the run, in one transaction | Nothing is wrong, the work is done |

In every row a reader sees either the complete version or none. Clean-up can wait.

Validation reads the file back instead of trusting the table in memory. Otherwise it would confirm
what the program meant to write, not what is on the disk.

## 3. The worker that wakes up late. `storage/runs.py`

A laptop sleeps during an ingestion. Another worker takes over, then the first one wakes and
continues, unaware that time has passed. A check such as "am I still alive?" cannot help, because it
believes that it is.

So every attempt has a number, and the run stores the current one. `require_current` locks the run
and compares the two inside the commit transaction. This technique is called **fencing**. The lock
matters: without it, a takeover could happen between the check and the commit.

## 4. The identity of data. `storage/content.py`

Two hashes answer two questions. The content hash asks whether these are the same observations, and
the file checksum asks whether this file is undamaged. Decision 4 explains why one cannot do both.

Details that would otherwise cause false differences or false matches:

- `-0.0` and `0.0` are equal but have different bytes, so they are normalised.
- Lengths are part of the hash. Otherwise the texts `"1", "0"` and `"10", ""` would look the same.
- A null is recorded in a mask. Otherwise a missing rainfall would look like 0 mm.

## 5. Repairing differences. `storage/reconcile.py`

Reconciliation compares the database with the disk. Its caution is the interesting part:

- It skips anything changed within the last hour, and never touches the current attempt of a run.
- An unknown file is reported first and deleted only after seven days. After restoring an old
  backup, "unknown" files may be the ones you need.
- A missing file that returns must match its checksum before it can be read again.

## 6. All parts together. `services/ingestion.py`

The service plans, downloads, stores the raw bytes, parses, merges and publishes. Raw bytes are
stored before parsing, so a parser error does not cost another download. After a temporary failure,
the next attempt downloads only what is missing.

The version's `summary` records what the table cannot show: which rows a merge replaced, how many
source rows were not measurements, and when the measuring method changed.

## What this step does not do yet

- Stations have no table of their own yet. Their history is in the summary of each version.
