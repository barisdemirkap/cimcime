---
name: design-loop
description: Runs the full design loop for one brief — app-designer builds, design-critic reviews, app-designer revises — for up to N rounds or until the critic signs off (D4 pass). Use when the user asks to design an app "properly", "end to end", "with reviews", or types /design-loop <brief> [rounds]. For a single build or a single review, call the agent directly instead.
---

# Design loop

Input: a brief (a file in `briefs/` or text in the request), an app slug, and max rounds (default 3).
If the brief is text, save it as `briefs/<slug>.md` first. Output folder: `designs/<slug>/`.

## Rounds
1. **Round 1 — build.** Spawn `app-designer` with: the brief path, the output folder, "fresh build". Wait for it.
2. **Review.** Spawn `dsk-design-critic` with: the design folder, the brief path, `references/<slug>.md` if it exists,
   "write feedback-r<N>.md", and from round 2 on "compare pairwise with shots/r<N-1>/ and list each previous fix
   as done / partly / not done". Wait for it.
3. **Stop** if the critic's summary says D4 PASS, or the round limit is reached.
4. **Revise.** First copy `designs/<slug>/shots/*.png` into `shots/r<N>/` (keep the history). Spawn `app-designer`
   with: "revision; address every must-fix in feedback-r<N>.md, then should-fixes; re-check every screen". Go to 2.

Run one agent at a time: each step needs the previous result. Never edit design files yourself; the agents do.

## Report to the user
After each review, two lines: D1–D4, checklist score, check.mjs count, the biggest problem. At the end, a table per
round (D items, score, biggest problem) and the PNG folder. If D4 never passed, list the remaining must-fixes and
say the critic's sign-off is a model judgement, not a human one.
