# Notice: Emil Kowalski skills

The skills fix-layout-shift, review-animations, gestures and break-ui in this directory come from
https://github.com/emilkowalski/skills at commit f2a50de0df80919bea4a498af1c7d2b38bce5ebf
(MIT License, copyright Emil Kowalski; the LICENSE file in each skill folder is unchanged).

**Modified by Cimcime** (first copied unmodified in commit abb192e, adapted 2026-12-08):

- Frontmatter descriptions shortened; the fixed "I'm ready..." greeting and repeated prose removed.
- References to upstream skills we did not copy (emil-design-eng, choreograph,
  animation-performance, pick-ui-library) replaced by short inline rules.
- Install steps (`npm i`, `npx ... install`, adding a UI library) made "ask the owner first";
  review-only variants added.
- Added: WCAG 2.2 AA rules (reduced motion and vestibular safety, keyboard and no-drag
  alternatives, target size), Turkish locale cases, low-end Android performance, and an
  evidence-per-finding report format with a 0-4 severity.
- `fix-layout-shift/scripts/shifts.cjs`: one header comment added, code unchanged. The upstream
  stray file `Untitled` was not copied.

The upstream originals are the reference for anything not listed here. See docs/agents/ui-skills.md
for how Cimcime uses these skills.
