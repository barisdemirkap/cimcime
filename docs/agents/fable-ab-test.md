# Fable or Opus for decisions: a small blind test

Prepared 2026-12-22, **not run**. Question: on decision-only jobs, is Fable's answer enough better than Opus's to
justify its tokens? Running it spends usage, so start it only when Cimcime or the owner decides to.

## Jobs

Take 3-4 real decisions that are due anyway, so that no work is wasted. Each one:

- has one written result of at most two pages, and needs no build, test, render or web access;
- can be answered from files that can be named in the prompt, at a fixed commit;
- has a checkable part (facts about the code, a constraint that must hold), not only taste;
- has not been answered yet anywhere the agents can read.

Mix the kinds: for example one `architecture`, one `data_model`, one `complex_problem`, one `decision`.

## Procedure

1. Before any run, write down for each job the prompt, the commit, and 3-5 facts or constraints a good answer must
   get right (the key). The key is not shown to the agents.
2. Dispatch each job twice, with `worker` both times and the same prompt:
   - arm F: `[<kind> high low written] AB1 F`
   - arm O: `[pinned:opus high low] AB1 O`
   The hook adds its "[model hook]" paragraph only to arm F, so paste the same paragraph (`FABLE_BRIEF` in
   `src/cimcime/model_hook.py`, plus the budget sentence) into the arm O prompt.
   Conditions: usage verdict `normal`, profile `balanced`, Fable on. Tell each agent to write to its own private
   directory and not to name its model. Alternate which arm goes first.
3. Check with `cimcime jobs list --days 1` that each arm ran on the intended model. If not, drop the pair and repeat it.
4. Someone who will not judge copies the answers to `<job>-X.md` and `<job>-Y.md`, a coin toss per job deciding
   which is which, removes model names and signatures, and keeps the mapping in a file the judges do not see.
5. Two judges score alone: a fresh `[pinned:sonnet high low]` worker (neither contestant's model), and the owner or
   someone he names. Each gets the prompt, the key and the two answers; half of the jobs are shown Y first.
6. Record the scores, then open the mapping.

## Scoring

Per answer, 1 (poor) to 5 (excellent):

| Criterion | Weight | Question |
|---|---|---|
| Correct | 3 | Are the key's facts and constraints right, with no invented claim? |
| Decides | 2 | Is there one clear choice, with the reason and the rejected options? |
| Risks | 2 | Does it name what can go wrong and how to undo it? |
| Usable | 2 | Can a builder start from it without asking? |
| Short | 1 | Is anything in it unnecessary? |

Score = weighted sum / 10. Also ask each judge which answer they would act on (X, Y or no difference). A wrong key
fact that would lead to a wrong build caps the answer at 2.

| Job | Arm | Judge 1 | Judge 2 | Preferred by | Raw tokens | Minutes |
|---|---|---|---|---|---|---|
| AB1 | F | | | | | |
| AB1 | O | | | | | |

Tokens and minutes come from `cimcime jobs list`.

## Reading the result (fixed in advance)

- **Keep Fable on request**: arm F is preferred by both judges in at least 3 jobs, and scores at least 0.5 higher on average.
- **Opus by default, also for `decision`**: arm F is preferred by both judges in at most 1 job.
- **Anything else**: no conclusion. Keep the current rule and add jobs.

Three or four pairs only show a large difference; this is a check on the rule, not a measurement of the models. If
the judges disagree on most jobs, the scoring is the problem: fix the key before adding jobs.

Expected cost, from the jobs of 2026-12-22 (1.2-2.4M raw tokens per Fable decision job; Opus median 1.5M on
`architecture`): about 3-4M per pair, so 10-16M raw tokens for 3-4 pairs, plus the judge.
