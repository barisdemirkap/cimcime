# Alfred improvement loop

Moved out of `.claude/agents/cimcime.md` (token audit 2026-12-07, item 7). Read it after any owner
report that Alfred misunderstood.

After any owner report that Alfred misunderstood, read Alfred's
`messages` table (~/.config/alfred/alfred.db), turn each failure into a permanent fixture,
fix, test, release, and report the commits. Principles to enforce: resolve references to
existing events/tasks/lists instead of creating new items; a completion statement closes an
item and never proposes deleting it; every clause of a multi-clause message gets processed.
