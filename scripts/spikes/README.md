# Memory spikes

`s1.py` is spike S1 of the memory plan: `claude --autocompact N` in a session started the way the
service starts it, with a background agent running across the compactions. `docs/memory.md` requires
a re-run after every Claude Code upgrade, because `--autocompact`, the hook events and their payloads
are not a published contract.

```
uv run python -m cimcime.cli usage-check        # verdict must be "normal"
uv run python scripts/spikes/s1.py run --root .spikes/s1-$(date +%Y%m%d) --hard-tokens 190000
uv run python scripts/spikes/s1.py analyze --root .spikes/s1-<date>   # re-read an earlier run
```

What `run` does:

- Builds the argv with `cimcime.service.Spec` in mode `compact`, so `--agent`, `--settings` with the
  three hooks (PreCompact, PostCompact, SessionStart `compact`), `--append-system-prompt`, `--model opus`,
  `--autocompact` and the positional prompt are the service's own render. Two changes keep the live
  service out: `channels=False` (no `--channels`, Telegram plugin off) and a scratch `spike` agent.
- Runs `claude` in a pty with a clean environment: `CLAUDE*`, `ANTHROPIC*`, `AI_AGENT` and inherited
  `CIMCIME_*` are dropped (with `CLAUDE_CODE_CHILD_SESSION` set, no transcript was written), and every
  cimcime path points into the root (`CIMCIME_STATE_DIR`, `CIMCIME_HOOK_LOG_DIR`, `CIMCIME_CONFIG`, ...).
- First turn "READY". Then one message: start a haiku background agent that reads 12 one-line pages
  and returns a code word whose purpose is stated only in that message, then one LARGE round, then
  SMALL rounds.
- A compaction keeps the last round of tool calls verbatim and re-attaches recently read files, so the
  round that crosses the threshold has to look like live (one small result; live p99 is 14 KB). Growing
  to 150k with only such rounds would take hundreds of calls, so each cycle has one LARGE round of
  parallel `grep -n . big/bNNN.txt` calls, sized by the driver from the current context to stop about
  30k under the threshold (the message reaches the model a few rounds late), then SMALL rounds of one
  14 KB result each, one of which crosses it. `grep`, not `cat` or Read, so the filler is not
  re-attached as a recently read file. The driver sends the next LARGE round after each compaction.
- Stops once 3 compactions have happened and the agent has delivered (or 150 s later), or on a guard:
  fewer than 2 calls between two compactions (loop), FILL-DONE, 240 s idle, 25 min.

Pass rule (memory plan section 10, re-specified in the phase 0 report): every compaction's `preTokens`
within 20k of the intended point (default `hard_tokens - 40000`), the first call after each compaction at
most 60k (raised from 50k by the owner, m3214), no loop, the agent's result arrives after at least one compaction and names drawer 7, and
all three hooks log `ok` for every compaction. `summary.json` in the root holds the numbers, including
the compaction cost by token type: the session's `cost-state` totals minus every call the main and
subagent transcripts show, for the main model; the cache write of the first call after a compaction is
under `compactions[].next_call.write`.

Cost: about 1.5-2M opus tokens (mostly cache reads) plus about 0.5M haiku cache reads for the agent.

Last result (2026-12-07, Claude Code 2.1.332, `hard_tokens` 190000): FAIL, narrowly. Compaction fires
once the context passes about 155k (preTokens 156.5k, 159.4k). The first call after it is 53k: about
47k fixed (system, tools, summary, re-attached listings) plus the one kept 14 KB result. Details in
the phase 0 report, section "S1 re-run (190k)". The LARGE-round target was lowered from 138k to 125k
after that run (its third LARGE round crossed the threshold); the change is not yet re-run.
