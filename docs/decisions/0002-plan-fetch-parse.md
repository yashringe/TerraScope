# 2. Retrieval is split into plan, fetch and parse

**Status:** accepted, 26 December 2026

## Context

Retrieval mixes three concerns: what to download, network failures, and the meaning of the bytes.

## Decision

Every provider implements `plan`, `fetch` and `parse` separately. `parse` performs no I/O.

## Consequences

- Parsers are tested offline against recorded files.
- Stored raw bytes can be parsed again after a schema change, without another download.
- The cost of a retrieval is known before it starts, which rate-limited sources need.
- Callers need three calls instead of one. The ingestion service will wrap them.
