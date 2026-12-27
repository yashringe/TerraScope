# 6. The API and the command line only translate

**Status:** accepted, 27 December 2026

## Context

TerraScope can be used through a REST API, a command line and a worker. If each one had its own
rules, they would drift apart. An API that anyone can reach must also not allow anyone to fill the
disk or load the data provider.

## Decision

**One place for the rules.** Services and storage decide. The API translates between them and HTTP,
and the command line between them and text. `lint-imports` fails if a module of the API imports SQL
or pandas.

**Reading is open, writing needs a key.** The key comes from the environment. Without one, the server
starts, but allows only reading. A forgotten setting therefore closes the API instead of opening it.

**Errors have one format.** It is the Problem Details format of RFC 9457, with a stable `code` for
programs. Unexpected errors contain no details, which appear only in the log.

**A database belongs to one storage directory.** Both hold the same random ID, and every process
compares them when it starts. Reconciliation deletes files that the database does not know. With the
wrong database, that would eventually be all of them.

**Metrics are read from the database.** The worker does the work, but the API answers `/metrics`.
Counters in the memory of the API would always show zero, and a restart would reset them.

**Migrations are a separate step.** Only `terrascope migrate` changes the tables. Other processes
refuse to start with an old database, so two of them can never upgrade it at the same time.

## Alternatives

- **User accounts.** One person uses this installation. Accounts add passwords to protect, and no value.
- **Page numbers instead of cursors.** Simpler, but a new run moves all others down, so a reader
  sees one twice.
- **Waiting for the result in the request.** Connections break during long work, and the client
  then does not know what happened. The API answers 202 with the address of the run.

## Consequences

- One key gives every right, and cannot show who did something. Several users would need accounts.
- There is no encryption and no limit on the request rate. Docker therefore publishes the port only
  to this computer. Public use needs a reverse proxy that provides both, and that blocks `/metrics`.
- The number of unfinished runs is limited to 200. Simultaneous requests can exceed it by a few.
