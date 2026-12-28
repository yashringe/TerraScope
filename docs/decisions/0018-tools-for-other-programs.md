# 18. Other programs get the calculations, not the assistant

**Status:** accepted, 28 December 2026

## Context

Programs with a language model can use foreign tools through the Model Context Protocol (MCP). Such a
model makes mistakes and reads text that strangers wrote, so it should not be able to do harm.

## Decision

**The tools come from the registry of operations.** Names, inputs and results are the same as in the
API. I use the low-level part of the library, because the convenient part would derive the inputs from
Python functions, and I would maintain them twice.

**Only calculations and searches are offered.** Downloads are left out because they use up the daily
limit of a provider. The assistant is left out because the other program already has a model. The plain
mean is left out because `statistics` returns the same mean with its uncertainty.

**One tool finds the IDs.** A calculation needs a version, a station or a panel. `find_stations` returns
them for a place, so that the model does not have to guess.

**A call waits for 15 seconds at most.** After that, it returns the run, and `get_run` fetches the result.

**Large results are not sent with the answer.** A study has more than 80,000 characters. Above 20,000,
the answer has the summary, the limitations and the address of the complete result.

**Mistakes of the caller are answers.** They name the missing and the wrong parameters, so the model can
ask its user. Only an unknown tool or address is an error of the protocol. The answer about a mistake is
JSON in the text and not structured content: the client library in TypeScript compares structured
content with the schema of a normal answer, and would hide the explanation.

**The connection is standard input and output.** The other program starts TerraScope as the same user.
There is no open port and no key.

## Consequences

- Whoever can start the command can start calculations. They cost computing time, but delete nothing.
- The results go to the other program, and perhaps to the provider of its model.
- What the other model writes about the numbers is out of my control. The answer contains the
  limitations and the sources, but nobody checks whether the model repeats them.
- Use over the network would need authentication first.
