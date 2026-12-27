# 14. Figures are drawn on the server, without a script

**Status:** accepted, 27 December 2026

## Context

The plan was to use Plotly. Its figures need several megabytes of JavaScript in every report, and a
report shows names that come from downloaded files.

## Decision

Figures are SVG, written by the same template as the text. The API sends a policy that forbids every
script, so a hostile station name could do nothing even if it was not escaped. The values appear when
you point at a figure, and the important ones are also in a table.

## Consequences

- A report is one small file that can be sent, printed and opened in ten years.
- There is no zooming. Whoever needs that can use the result as JSON from the API.
