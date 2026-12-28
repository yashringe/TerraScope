# 15. The language model quotes and phrases, code does the rest

**Status:** accepted, 28 December 2026

## Context

A language model understands loosely worded questions, but it also invents places, dates and numbers
that look right. In a tool about traceable numbers, one invented number would spoil everything else.

## Decision

**The model marks words.** It says which words of the user name a task, a variable, a place and a
period. It never sees an ID or a table. Code checks that every marked word is in a message of the user,
and then reads the dates, looks up the station and builds the inputs of the calculation itself.

**Missing details are asked for, never filled in.** All questions come in one message. A shorter
period or a download is offered, and only a plain "yes" accepts it.

**The model may write a summary, but no numbers.** It writes placeholders such as `{change}`, and code
puts the values in. A copied value counts only if it is exactly the same as the stored one. A summary
is refused if it contains another number, a wrong direction, a cause, a forecast or a climate claim, or
if it hides that a result is uncertain. After two failed tries, the answer has no summary.

**Results, limitations and sources are always written by code,** with or without a summary.

**Fixed rules can replace the model.** They understand only plainly worded questions, but they need no
account. They are also the baseline that a model has to beat.

## Alternatives

- **The model calls the tools itself.** This is the usual design of an agent. It would have to be
  trusted with IDs, dates and numbers, or be checked in the same way afterwards.
- **A second model as a judge.** It can make the same mistake, and its verdict cannot be repeated.
- **A new plan after a failed step.** I left this out. A failure is reported instead, because a second
  plan could quietly answer another question.

## Consequences

- The assistant can only do what the plan knows: the seven kinds of question in the walkthrough.
- The check of the summary looks for words. It can refuse a good sentence, and a clever wrong sentence
  without a number could pass. That is why the results stand below it in every answer.
- A station name could contain an instruction for the model. The worst it can achieve is a bad summary,
  because the model has no other power.
