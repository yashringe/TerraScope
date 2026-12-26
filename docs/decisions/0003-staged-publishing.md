# 3. Versions are published in five steps and reconciled

**Status:** accepted, 27 December 2026

## Context

Metadata is in PostgreSQL and observations are in Parquet files. No transaction covers both, so a
crash can always fall between the two.

## Decision

A version is declared, staged, validated, published by renaming its directory, and committed. The
database row exists before any file does, and readers accept a version only when its row is `ready`.
Each run counts its attempts. Only the current attempt may commit, so a worker that was frozen and
wakes up late cannot change anything. A separate reconciliation removes leftovers and marks files
that are lost or damaged.

## Alternatives

- **Write the file, then insert the row.** Shorter, but a crash leaves files nobody knows about.
- **Store observations in PostgreSQL.** One transaction would be enough, but analyses scan whole
  columns, and immutable files make versions simple.
- **Delta Lake or Iceberg.** They solve this problem for large tables with many writers. Here they
  would add a second metadata system next to PostgreSQL.

## Consequences

- A crash can leave leftovers, but never a version that is visible and incomplete. Tests kill a real
  process after each step.
- `staging` and `curated` must be on one volume, because only then is a rename atomic.
- An unfinished version is closed only after its attempt has ended. If the worker died, recovery ends
  the attempt first. See decision 5.
- If a version's file is lost, ingesting the same data again repairs that version under its old ID.
