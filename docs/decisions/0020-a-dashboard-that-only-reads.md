# 20. A dashboard that only reads

**Status:** accepted, 29 December 2026

## Context

Version 1.0 had a command line, an API and reports, but no page to start from. The first person who opened it in
a browser saw only the documentation of the API.

## Decision

**The API process serves the pages, written on the server.** They use the same templates and the same rule as
the reports: SVG figures and no script (see [14](0014-reports-without-scripts.md)). A separate web application
would need a second language, a build step and another container, for pages that only show stored results.

**The pages can only read.** Buttons that start work would need a login in the browser and protection against
requests forged by other websites. Until that exists, work is started on the command line or through the API.

**Conversations stay out.** Reading them needs the key, because they contain what a person wrote.

**The longest version represents a place.** A place can have several versions, and the start page links to the one
that covers the most days.

## Consequences

- Nothing moves on the page. To see progress, load it again.
- A page about a place calculates its charts at every visit, so it can never show an outdated number.
