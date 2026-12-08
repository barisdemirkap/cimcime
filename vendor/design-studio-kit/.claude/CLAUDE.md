# Design Studio kit

Two agents design and review app screens: `app-designer` (builds) and `design-critic` (reviews). The `/design-loop`
skill runs them in rounds. Files and code are in English; talk to the user in their language.

## Layout
- `briefs/` — product briefs (see `briefs/example-habits.md` for the format).
- `system/` — tokens.css (semantic slots, platform scales), components.css, mobile.css, web.css, icons.js.
- `templates/mobile/`, `templates/web/` — one page type per file; neutral, [bracket] placeholders.
- `.claude/skills/app-design/`, `.claude/skills/design-critique/`, `.claude/skills/design-loop/`; `.claude/agents/`.
- `tools/render.mjs` (PNG at ios/android/tablet/web), `tools/check.mjs` (deterministic checks).
- `designs/<app>/` — output per app: plan.md, theme.css, HTML, `shots/`, `feedback-rN.md`.
- `references/<app>.md` (optional) — notes on how a real product solves the same screens, for the critic only.

## Rules
- Designers never read `references/`; only the critic does. Never download screenshots from design libraries.
- Change `system/` and `templates/` deliberately: a change there affects every design. Designers never edit them.
- Parallel designers each get a different direction lane (background, display type, accent hue, radius).
- A revision addresses every must-fix in the latest feedback file and re-checks every screen.
- Code comments cite studio research files (`research/…`) that are not part of this kit; they are provenance only.
