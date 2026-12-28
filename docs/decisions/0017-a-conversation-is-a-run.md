# 17. Each message to the assistant is a run

**Status:** accepted, 28 December 2026

## Context

An answer can need several calculations or a download. It takes from seconds to minutes. Meanwhile the
worker can crash, or the language model can be overloaded.

## Decision

**A message becomes a run,** like a download or an analysis. It can be cancelled, survives a crash and
is tried again if the model is busy. The calculations it starts are runs of their own, with their own
provenance, and give the same result as when started by hand.

**The state is saved after every step.** The steps are fixed: collecting, planning, retrieving,
executing, explaining. After a crash, the conversation continues with the last one.

**Each calculation has a key made from the conversation, the message and its number.** If the worker
dies right after starting it, the next try finds it instead of starting it again.

**Waiting costs nothing.** After 20 seconds, the run is put aside for 5 seconds, so the worker can do
the calculation that the assistant is waiting for.

## Consequences

- Only one message is worked on at a time in the whole system. That is enough for one person.
- Reading a conversation needs the API key, unlike other results, because it shows what a person wrote.
- Conversations are kept until someone deletes them from the database. There is no command for it yet.
