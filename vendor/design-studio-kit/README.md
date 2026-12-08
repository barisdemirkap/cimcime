# Design Studio kit

Two Claude Code agents that design and review app screens for iOS, Android and web:

- **app-designer** turns a product brief into a coherent set of themed HTML screens. It uses this repo's tokens,
  components and page templates, renders them to PNG and checks them.
- **design-critic** reviews a finished set with a binary checklist. Look items D1–D4 come first (mood, originality,
  craft at 2x, senior sign-off), then brief fit, hierarchy, platform rules, states and accessibility. It writes
  prioritised fixes.

Run them in a loop of design → critique → revise. Over five internal test rounds on five briefs (meditation,
banking, stays, tasks, CRM), this loop took designs from "near" to "near, upper end" against real products. The
first design got senior sign-off in round 5.

## Requirements
- [Claude Code](https://claude.com/claude-code)
- Node 20+
- Playwright Chromium:

  ```bash
  npm install
  npx playwright install chromium
  ```

  Set `CHROMIUM_PATH` to use another Chromium build.
- macOS is recommended. The font list in `references/token-plan.md` names macOS system fonts. On other systems,
  those fonts fall back, and `tools/check.mjs` reports them as `font-fallback`.

## Use
Open the folder in Claude Code. The quickest start is the loop, which builds, reviews and revises until the critic
signs off or the round limit is hit:

> /design-loop briefs/example-habits.md habits 3

Or drive each step yourself, in plain words:

> Design a habit-tracking app for iOS and Android: audience busy parents, primary job "log today's habits in
> 10 seconds". Output to designs/habits/.

Then:

> Run the design-critic on designs/habits and write feedback-r1.md.

> Revise designs/habits from feedback-r1.md.

What each step produces:
- **The designer** writes `designs/<app>/plan.md` (directions, token plan, data sheet, click path),
  `theme.css`, HTML screens, and PNGs in `shots/`.
- **The critic** writes `designs/<app>/feedback-rN.md`.
- **Reference notes (optional).** You can give the critic a notes file on how a real product solves the same
  screens. Only the critic should read it, never the designer.

## What is inside
| Path | What |
|---|---|
| `.claude/CLAUDE.md` | Kit rules Claude Code loads in every session |
| `briefs/` | `example-habits.md`: the brief format |
| `.claude/skills/design-loop/` | Runs design → critique → revise for N rounds |
| `.claude/agents/` | `app-designer.md`, `design-critic.md` (both opus) |
| `.claude/skills/app-design/` | Designer process and rules; references: token plan, templates catalog, platform rules, sectors, generic defaults to avoid |
| `.claude/skills/design-critique/` | Critic stance, sweep list, checklist D1–D4, B1–B6, H1–H4, P1–P4, S1–S7, A1–A3 |
| `system/` | `tokens.css` (semantic slots, platform scales), `components.css`, `mobile.css`, `web.css`, `icons.js` |
| `templates/mobile/`, `templates/web/` | One page type per file, neutral, with `[bracket]` placeholders |
| `tools/render.mjs` | `node tools/render.mjs <file> ios\|android\|tablet\|web [out.png] [--clip x,y,w,h]`. Mobile also writes a full-length `*.full.png`. |
| `tools/check.mjs` | `node tools/check.mjs <dir>`: contrast, targets, overflow, placeholders, emoji, multiple accents, text under bars, font fallback, clipped content, icon labels, dead links, off-screen fixed layers, stale shots |

## Rules worth knowing
- Change `system/` and `templates/` deliberately, because a change there affects every design.
- When several designers build in parallel, give each a different direction lane (background, display type,
  accent hue, radius). Otherwise they converge on one house style.
- Best process: one fresh build for direction, then 1–2 revision rounds. Fresh builds raise the look; revisions
  raise function.
- The critic is not yet calibrated against human judgement. Treat its sign-off as a strong opinion, not a verdict.
