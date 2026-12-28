# Finding: how often the assistant is right

**Question.** Does the assistant start the right calculation, ask for what is missing, and refuse the
rest? Is a language model better than fixed rules?

**Method.** 80 conversations with a known right outcome, in artificial weather, so a result cannot be
mistaken for a real one. `terrascope evaluate` plays them and compares each outcome with the expected
one. No language model judges another one. I used 50 conversations while improving the assistant. The other
30 were played once, on 28 December 2026, after the rules and the instructions for the model were final.

The model was Qwen3-4B-Instruct-2507, a small open model (4-bit version), on an ordinary processor
without a graphics card.

**Result.** The 30 conversations kept back, with 95% intervals:

| | Target | Fixed rules | Small language model |
|---|---|---|---|
| Whole conversation right | | 25 of 30 (66 to 93%) | 25 of 30 (66 to 93%) |
| Right kind of calculation | at least 90% | 13 of 17 (53 to 90%) | 15 of 17 (66 to 97%) |
| Right place, period and variable | at least 95% | 48 of 60 (68 to 88%) | 54 of 60 (80 to 95%) |
| Missing information noticed | at least 95% | 16 of 16 (81 to 100%) | 14 of 16 (64 to 97%) |
| Needless questions | at most 10% | 4 of 19 (9 to 43%) | 1 of 19 (1 to 25%) |
| Finished the task | at least 85% | 14 of 18 (55 to 91%) | 16 of 18 (67 to 97%) |
| Calculated something not asked for | at most 2% | 0 of 30 (0 to 11%) | 2 of 30 (2 to 21%) |
| Coped with a fault | at least 90% | 3 of 3 (44 to 100%) | 3 of 3 (44 to 100%) |
| Summaries without an unexplained number | 100% | no summaries | 14 of 14 (78 to 100%) |

On the 50 conversations used for the development, the rules got 50 right and the model 49. The difference
shows why the other 30 matter.

**What it means.**

- No answer contained a number without a source. This is the most important target, and it comes from
  the design and not from the model.
- Several other targets were missed. With so few conversations, the intervals are wide, and I cannot say
  that the model is better than the rules.
- The two fail differently. The rules ask a needless question when they do not know a phrase. The small
  model sometimes guesses instead: for "Kiel, rain, 2001 to 2020" it calculated statistics without asking.
  The answer always names what was calculated, so such a guess is visible.

**What I changed afterwards.** The assistant now understands "the second one" as a choice, and split verbs
such as "has it developed". The table shows the state **before** these changes. To measure the new state
honestly, I would need new conversations.

**Limits.**

- I wrote the conversations and the assistant, so they fit each other better than real questions would.
- One small model, one round. A larger model may do better, but I have not measured one.
- The model needed 5 to 60 seconds for each conversation. The first summary was often refused, mostly
  because it called a change "certain".
- The conversations are in English only.
