# 16. One plain interface for all language models

**Status:** accepted, 28 December 2026

## Context

The plan was to use the library of one provider. But not everyone wants to pay for an account or send
questions to a company, and models change every few months.

## Decision

TerraScope talks to any service that offers `/chat/completions` in the form that OpenAI introduced and
others copied, such as Ollama, which runs on your own computer. The client is one small module that uses
the HTTP library that was already there.

- The reply must follow a JSON schema. Code checks it again, because not every service enforces it.
- The key is sent only over an encrypted connection. Plain HTTP is allowed for this computer only.
- Only the worker knows the key. Errors and logs never contain it.
- Tokens are counted in the database: 60,000 for a conversation, and 300,000 within 24 hours for all.
  The second limit can be changed in `.env`.

## Consequences

- What you ask, and the results of the calculations, go to the address you configure. Observations and
  files do not.
- Special features of a provider cannot be used.
- Services differ in details. I tested the requests against a local server with an open model, not
  against every service that calls itself compatible.
