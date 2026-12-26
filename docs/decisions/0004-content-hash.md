# 4. A version is identified by its observations, not by its file

**Status:** accepted, 27 December 2026

## Context

Repeating an ingestion must not create a second version of the same data. The checksum of a Parquet
file cannot decide this, because a library update can change the bytes of an unchanged table.

## Decision

The content hash is a SHA-256 of the schema version and every column of the sorted table. Text is
hashed with its lengths, and nulls as a separate mask. Among the ready versions of a dataset, a
unique index allows each content hash once. The file checksum is stored too, for a different
purpose: detecting damage on disk.

## Consequences

- Row order, compression and library version do not affect the identity of a version.
- The smallest change to a value creates a new version.
- A changed hashing rule would make old and new hashes incomparable. A test pins the hash of a small
  table, so this cannot happen unnoticed.
- The hash covers the observations only. If the provider corrects nothing but the station metadata,
  no new version is created. The raw file of each run is kept, so the correction is not lost.
