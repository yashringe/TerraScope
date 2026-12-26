# 1. Provider parsers fail instead of guessing

**Status:** accepted, 26 December 2026

## Context

A daily value is only meaningful together with its measurement window. DWD states the window as
German free text in each station's metadata, and it changes over time.

## Decision

The parser contains an explicit list of known texts. An unknown text, or a value outside every
documented rule, raises `ParseError`. Placeholder rows for variables a station does not measure are
left out and counted, because they contain no observation.

## Alternatives

- **Assume today's window for all years.** Simple, but shifts rainfall before 2001 by 40 minutes
  and hides later format changes.
- **Interpret the text with a general pattern.** Handles unseen texts, but can be wrong silently.

## Consequences

- A new text at DWD stops the ingestion of that station until someone adds the rule.
- In a test on 26 December 2026, 40 of 40 stations parsed for 1991 to 2026.
