# Model selector v0

Picks a model alias (`haiku`, `sonnet`, `opus`, `fable`) plus a reason string for a task.
Code: `src/cimcime/model_selector.py` (pure, stdlib only, no Cimcime imports, so Medici's
router can lift it unchanged). CLI: `cimcime model-select KIND [--complexity C] [--risk R] [--verdict V]`
(prints JSON; exit 1 when refused; verdict defaults to `unknown`).

## Inputs
- kind: translation, lookup, formatting | edit, tests | planning, review, architecture, security.
  Anything else defaults to sonnet and says so in the reason.
- complexity: low, med, high, very_high. risk: low, high.
- verdict: the `cimcime usage-check` result: normal, watch, defer, stop_dev, unknown.
  Invalid values raise ValueError.

## Output
`Selection(model, reason, refused)`. `model` is None when refused.

## Rules, applied in order
1. verdict defer or stop_dev: complexity high/very_high is refused. Low/med is allowed but capped at haiku.
2. Base tier by kind: haiku for translation/lookup/formatting, sonnet for edit/tests, opus for planning/review/architecture/security.
3. Bump one tier (cap opus) if complexity is high/very_high or risk is high. Applied once.
4. verdict watch or unknown: downgrade one tier (floor haiku); fable never. Unknown is treated as watch and the reason says so.
5. Verdict normal, complexity very_high, tier already opus: fable.

Examples: architecture/very_high/normal -> fable; same under watch -> sonnet;
edit/low/low/normal -> sonnet; edit/high -> opus; translation/low/risk high -> sonnet.

## Limits
- Static table; no cost, latency, or past-outcome feedback.
- Watch downgrade is deliberately blunt: a high-risk security task under watch gets sonnet.
- Fable is only reachable via opus-tier work; a very_high lookup gets sonnet, not fable.
- It recommends; callers enforce. Aliases are not mapped to concrete model IDs.

## Fable trial table (fill per task pair, same task run on opus vs fable)
| Task | Model | Quality (1-5, blind) | Usage (% of 5h window) | Time (min) |
|---|---|---|---|---|
| T1 | opus | | | |
| T1 | fable | | | |
| T2 | opus | | | |
| T2 | fable | | | |
| Verdict | keep / widen / narrow fable rule | | | |

## Decisions (owner m2278)

Kind `decision` bypasses the table: usage normal -> fable at any complexity; watch/unknown -> opus (never lower, fable disallowed); defer/stop_dev -> refused (decision deferred). Applies to Cimcime's significant decisions and board-style audits' synthesis step, not to routine work. The ADR-0001 gates are unaffected by which model decides.
