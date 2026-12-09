# Postmortem: owner feedback of 2026-12-08..09 (blameless, honest)

Scope: Cimcime's performance on 2026-12-08 and 2026-12-09, as judged by the owner (decision 915: top-priority
quality signal; decision 917: do this postmortem). Blameless means we look for the missing guard, not for a
culprit. Honest means we also say where Cimcime's own behaviour made things worse.

Sources: the Telegram log (`~/.claude/channels/telegram/messages.db`, chat 1045164825, from 2026-12-07T21:00Z)
and decisions 894-917. Message ids are Telegram ids (`mNNNN`); decision ids are `dNNN`. All times are
Europe/Istanbul (TR, UTC+3); the log stores UTC.

## What the owner said

> "My telling you to deploy live should be enough; we did not have problems like this before" (m3391)
> "You are not solution-oriented. You are focusing on the problem." (m3421-3422)
> "Cimcime, this is the first time you've made me struggle this much." (m3420)
> "Don't argue with me; improve yourself, you are my FDE." (m3445)
> "UI/UX is a fiasco. Token consumption is far too high relative to the outputs." (m3448-3449)
> "Never be this stubborn with me again." (m3454)
> "You made me very angry with your lack of understanding" (m3468)
> "for the last 2 days since we switched to Fable you have really been a disappointment" (m3485)

## Timeline (TR time, 2026-12-09 unless noted)

| TR | Event | Evidence |
| --- | --- | --- |
| 12-08 19:01-19:55 | Owner approves "put everything developed live" by Telegram; cloud deploys done (#18, #21, #22) | m3359, m3372, m3381, d890-893 |
| 00:50 | Owner: back to balanced profile, then "put live what you sent me" | m3386-3387, d896 |
| 00:52 | First block: Claude Code's auto-mode classifier refuses a production deploy approved by Telegram. Cimcime tells the owner to approve from the Mac mini terminal | m3389 |
| 00:52-00:53 | Owner gives a large design brief (private repo `tguin/design-studio-kit`, redesign admin panel and farmwatch.tr, "full authority, complete the production deploy") and asks "what changed?" | m3390-3391, d897 |
| 00:54-01:01 | Cimcime explains the classifier at length; refuses "just push to GitHub" (same deploy by another door); offers owner-merge and settings change | m3393, m3396-3397 |
| 01:01-01:03 | Owner asks for semantic versioning and test/live phrases | m3398-3403, d898-899 |
| 01:05-01:11 | Owner merges PRs by hand; asks whose security layer this is, wants it detailed so it does not recur; asks Cimcime to merge via Claude in Chrome (refused) | m3404-3412, d900-901 |
| 01:12-01:23 | Cimcime sends Remote Control setup steps and the allow block; owner edits settings.json; test deploy still blocked ("Destructive or Unwanted Actions") | m3413-3419 |
| 01:24-01:25 | "Let's develop a deployment tool script ... You are not solution-oriented" | m3420-3422 |
| 01:25-01:37 | Cimcime offers an owner-run script and a GitHub button (rejected: "I don't want an extra interface"); ships `farmwatch-deploy.sh` as a PR | m3424, m3426, m3435, d902-904 |
| 01:40 | Owner screenshot: breadcrumb shows `node-e465b849b75c`, not "havuz 1"; Telegram and call texts also use ids | m3437-3441 |
| 01:42-01:49 | Owner: copy the design kit as is; "Don't argue ... UI/UX is a fiasco ... token use too high"; Cimcime replies with a one-tap Onayla plan, owner: "I don't even want to tap" | m3442-3454, d906-908 |
| 01:48-01:50 | Owner says FarmWatch is a SCADA system; Cimcime pivots to grey ISA-101; owner: "Nooo ... I said it should appeal to the eye" | m3461-3468, d911-912 |
| 01:57-02:01 | GitHub minutes screenshot (100% of 2,000 used); owner believed everything ran self-hosted | m3475-3485, d913-915 |
| 02:03-02:05 | Deploy line works; step 1 live (`40b8e56`); `gh pr merge` blocked, second allow line requested; granted | m3491-3493 |
| 02:07-02:11 | Owner forwards a report with raw ids and keys; `.env` edit blocked, third allow line requested; granted at 02:11 | m3494-3500 |
| 02:12-02:14 | Owner: "Look how nicely you are solving problems", asks for the postmortem; then "I still haven't seen any change" in the UI, screenshot of the live Thresholds page with raw ids and English labels: "Incredibly shoddy" | m3502-3512, d917 |

## Incidents

### 1. Production deploys blocked; piecemeal permission requests

What happened: three different actions were blocked by the same cause (the classifier does not treat a
Telegram message as the owner asking in the conversation): the deploy (m3389), `gh pr merge` (m3491), the
`.env` edit (m3498). Each allow line was asked for only after its action failed, so the owner pasted lines
at 01:23, 02:04 and 02:11, with a long argument in between. Cimcime spent about 25 messages explaining the
mechanism, offering option lists (owner merges, Remote Control, owner-run script, GitHub button, one-tap
Onayla), and asked the owner to do the work (m3396, m3413, m3424, m3450). The owner wanted one thing:
"you are my FDE, run the processes" (m3446).

Honest part: refusing to work around the classifier was correct (ADR-0001, and it also covers "just push
to main" and the Chrome merge). Explaining and proposing alternatives instead of the exact lines was not:
the first message could already have said "paste these four lines", and Cimcime knew a deploy, a merge
and a config edit were all in the same job. The claim that the cause was job size (m3393) was a guess
that later proved wrong; it should have been labelled "unverified" at once. The repo's own
`approval_hook` is a second layer: it still blocks local `systemctl restart` except for alfred.

Root cause: no single list of the permissions Cimcime's routine operations need, so each block was treated
as a new problem; a "report the exact allow rule" rule existed but said "the" rule, not "all foreseeable
rules". Nothing told Cimcime that offering options to an annoyed owner is itself a cost.

Fix, implemented here: `docs/agents/permission-readiness.md` (granted list, foreseeable lines, how to ask
once); one-line rule in `cimcime.md`: ask once for every foreseeable allow line.
Fix, proposed to the owner (not done here, see "Proposals"): P1, P2.
Detect recurrence: more than one permission-block message to the owner inside 24 h (search outbound for
"allow" lines); any outbound message that offers 3 or more options for a blocked action.

### 2. Misreading: SCADA keyword turned into a grey design

What happened: the owner shared that FarmWatch "is a SCADA system" (m3461), meaning a keyword to learn.
Cimcime answered with a design direction (calm, grey ISA-101 HMI, d911) and told him it was changing the
panel to that standard (m3462). The owner had asked minutes earlier for a designer's, eye-catching design
(m3442, m3447). Corrected within 90 seconds (d912), but he wrote "You made me very angry" (m3468).

Root cause: Cimcime treated an informational message as a design instruction, and when two sources
conflicted (new keyword, standing design request) it picked the newer one without asking or checking the
decision log. The decision log has no field for "information only".

Fix, implemented here: rule in `cimcime.md`: an owner-shared fact or keyword is noted; direction changes
only on his explicit ask. Park such knowledge as an option (what d912 did).
Detect recurrence: a decision that reverses or overrides an earlier owner decision within an hour
(d911 -> d912 pattern); owner replies starting with "No" or "I said".

### 3. UI/UX quality, design shown before it passed a critic

What happened: the admin panel redesign went to the owner (and live) as a redesign, with the owner calling
it a fiasco (m3448, m3459) and later the live Thresholds page "incredibly shoddy" (m3512): English nav
labels, raw node id, raw probe keys, misaligned inputs, white inputs on a dark theme. Cimcime itself had
reported "298 tests pass and CI is green" (m3430) as if that settled the visual state. The design-critic
agent existed (PR #221) but a design was described to the owner before its must-fix list was empty (m3425
reported three must-fix items on a PR already proposed as live).

Root cause: test and CI status were used as a proxy for visual quality; the critic ran after the design
reached the owner; the live panel was never screenshotted before the owner's own screenshot. The kit
(tguin) was first re-written rather than used because of licence caution, which cost a day; the owner had
the authority and said so (m3390), Cimcime did not ask the one needed question early.

Fix, implemented here: the checklist (`docs/agents/feature-surface-checklist.md`) states that a UI change
goes through design-critic and a screenshot of every page touched before the owner sees it, and that
merged is not done until checked live. Proposed: P4 (a script that screenshots the live pages).
Detect recurrence: an owner message with a screenshot and a complaint on a page Cimcime reported as done;
a design announcement with no critic report in the same thread.

### 4. Rename shipped with gaps (breadcrumb, Telegram, call texts)

What happened: the owner renamed node `node-e465b849b75c` to "havuz 1"; the breadcrumb (m3437-3438),
Telegram alarm and report texts (m3440), call texts, the routine report (m3495), and the Thresholds page
(m3511) still showed the id. Cimcime's reply, "I should have caught both when I built renaming" (m3441),
was accurate. The fix existed on `fix/node-names-in-messages` and was then blocked behind merge conflicts
and the merge permission (m3498).

Root cause: the rename was built surface by surface from the screen where it was requested; there was no
list of surfaces to check and no test that greps for the id where a name should appear.

Fix, implemented here: `docs/agents/feature-surface-checklist.md` (UI pages, breadcrumb, API, Telegram, call
texts, reports, summaries, other repos; name read at send time), pointed to from `cimcime.md`.
Detect recurrence: raw `node-` ids or dotted probe keys in any outbound farm text (a log grep on the
owner-facing message log and on the farm Telegram outputs); owner screenshots with an id.

### 5. CI minutes: hosted macOS/Windows/Linux jobs

What happened: `tests.yml` in this repo ran a three-OS matrix on GitHub-hosted runners on every push and PR
(`runs-on: ${{ matrix.os }}`); farm repos ran on `ubuntu-latest` because the self-hosted runner was
registered only to this repo. Estimated in m3499: about 2,400 macOS minutes (10x multiplier), 600 Windows,
280 Linux (job-time arithmetic, not GitHub's bill; billed amount was $0, m3480). The owner believed all ran
self-hosted (m3476); ADR-0011 only moved deploy and publish jobs there.

Root cause: no check ever compared the owner's mental model (self-hosted only) with the workflow files;
the matrix was added for portability (ADR-0015) without a cost note; nobody watched the Actions usage.

Fix, implemented here: `cimcime ci-audit` (lists every non-archived repo of the owner, reads every workflow
and flags any `runs-on` that is not self-hosted, including `${{ matrix.* }}`; exit 1 with the list) and
`cimcime health --ci` which includes it. Open PR #224 changes the workflow itself and is not touched by
this work. First live run (2026-12-09, default branches, forks skipped): 96 repos, 29 workflows, 28 non-self-hosted jobs in
21 repos, among them the five farmwatch repos, alfred, camondo, sebastian and both cimcime copies, so the
per-repo fix PRs of m3499 are not on main yet. Note: until #224 merges, `ci-audit` correctly fails on this repo's own `tests.yml`.
Proposed: P3 (run `ci-audit` on a schedule and alert the owner when it fails; billing budget stays his).
Detect recurrence: `cimcime health --ci` exit code; GitHub billing page (owner-only).

### 6. Work hidden across session restarts

What happened: the owner-visible state of the node-names fix lived as an uncommitted diff in
`~/Projects/farmwatch/fw-node-names-msgs`; a fresh session reading the handoff brief saw the queue,
decisions and messages but not this working tree, and so could not know the fix existed (m3498 had to
rediscover it). Same pattern appears throughout the log (uncommitted work noted in outbound messages on
11-12, 11-23, 11-25, 12-02, 12-04, each carried only by free text). Today that worktree is committed and
pushed (`8ac2ed7`, tracking `origin/fix/node-names-in-messages`); I could not reconstruct from logs
exactly when it was clean, so the timing is "unverified".

Root cause: ADR-0022's brief is built from durable state only (queue, decision log, message log, transcript);
git working trees are none of those.

Fix, implemented here: `src/cimcime/inflight.py`; `handoff` now has a section "Uncommitted or unpushed work in
local clones/worktrees" (root `~/Projects`, depth 2, override `CIMCIME_PROJECTS_ROOT` or `[handoff]
projects_root`). It runs `git status` and `git rev-list HEAD --not --remotes`, offline.
Detect recurrence: that section being non-empty at session start with no matching queue item.

### 7. Merged-not-live and finished-not-merged backlog

What happened: at 00:50 the list "finished, tests green, not live" had six entries (security fixes, limit
form, sun theme, daily summary, call reduction, Pi sensor switch; m3473). Several were blocked only by merge
and deploy permission (incident 1); some lost their base after a sibling merge (#19 stacked on #15, m3405).
The owner asked repeatedly ("What exactly is this? Do I need to do something?", m3471-3472;
"I want to see it on the website within 1 hour", m3489).

Root cause: no single backlog view of state per change (open, green, merged, live, verified); PRs were
stacked on each other's branches; permission blocks (incident 1) stopped the whole pipeline at its last
step while earlier steps continued, so the queue of finished work only grew.

Fix, implemented here: the permission list (incident 1) removes the main blocker; handoff now lists local
unpushed work (incident 6). Proposed: P5 (a `cimcime pipeline` view of open PR -> merged -> deployed ->
verified for the FarmWatch repos; not built here, it needs deploy-state design) and no stacked PRs.
Detect recurrence: age of the oldest "green, not live" item above 12 h; owner asking "is X live?".

### 8. Verbose messages and token use

What happened: 118 outbound messages totalling about 69,500 characters in the 36 hours before this postmortem
(measured from the log), including several 1,500-character messages explaining the classifier, option lists,
and paired English/Turkish drafts. The owner: "Token consumption is far too high relative to the outputs"
(m3449). Cimcime agreed to short Turkish replies without the translator (d909, m3456) and to "no option
lists" (m3452).

Root cause: the explanation reflex under pressure (incident 1) and the translation step on every message; no
measure of message length or of tokens per merged outcome was visible to Cimcime.

Fix, implemented here: partly. d909 and the rule "ask once, no option lists" (`permission-readiness.md`).
Proposed: P6 (a weekly line in `status`: outbound characters, tokens per merged PR from `usage-report`).
Detect recurrence: outbound messages over 1,200 characters to the owner outside gate asks and reports;
`usage-report` tokens divided by merged PRs.

### Missed by the brief, found in the log

- 9. Claims made before checking: "that is my best reading" about the classifier (m3393) and "Nothing is lost
  tonight: 40b8e56 goes live by itself at 07:04" (m3419) were plans, not verified facts; the later claim
  "Done... checked live" for the profile (m3388) was verified. The operational-claims rule in `cimcime.md`
  already covers this; it needs to be followed on explanations too.
- 10. Fixes announced as "in progress" that the owner could not see: the owner found the same problems on
  the live panel hours later (m3509-3512). The status should say "live: yes/no, checked at HH:MM" per item.
- 11. Fable switch: the owner linked the decline to the model change (m3485). There is no evidence in the log
  for or against that; the profile went back to balanced at 00:50 (d894). Treat as unverified.

### Work files kept in the runner checkout (12-09)

Finding: work files were kept in the CI runner checkout. CI's clean step wiped the untracked `designs/` twice on
12-09, and a git worktree made from the runner checkout (`~/Projects/fde-restore-marker`) broke with "gitfile
does not point to a valid repository" when CI re-cloned it. Fix: never keep work files in, or make worktrees of,
the runner checkout; use a separate clone under `~/Projects/<project>/`. Guards: a rule line in the Cimcime,
worker and app-designer prompts, and a `cimcime doctor` warning (`runner checkout`) for untracked files or
extra worktrees there.

## What changed vs before 12-07

Output tokens per UTC day (k = thousand), main session vs subagents, from this project's Claude Code
transcripts. Method: a scratch Python script streamed every top-level `*.jsonl` and `*/subagents/agent-*.jsonl`
line by line, kept the largest `message.usage.output_tokens` per `message.id`, and summed by day and
`message.model`. "Main session" is every top-level session in the project directory. Input and cache tokens are not counted.

| Day (UTC) | Main session | Sub Opus | Sub Fable | Sub Sonnet | Sub Haiku | Sub total | Sub share |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 12-04 | 452k (Fable 165k, Sonnet 288k) | 1,031k | 172k | 274k | 67k | 1,544k | 77% |
| 12-05 | 968k (Opus 962k, Fable 7k) | 2,404k | 1,019k | 327k | 73k | 3,824k | 80% |
| 12-06 | 812k (Opus) | 1,560k | 647k | 512k | 8k | 2,727k | 77% |
| 12-07 | 564k (Opus) | 1,228k | 631k | 170k | 12k | 2,041k | 78% |
| 12-08 | 605k (Opus) | 1,111k | 46k | 717k | 8k | 1,881k | 76% |

- The main session has run on Opus since 12-05: commit `7713982` (12-05 01:26 TR) pinned `--model opus` in
  the launchd template after a reinstall dropped it; the table shows Fable/Sonnet in the main session on
  12-04 and Opus only from 12-06.
- Fable was reduced, not introduced, in the window the owner calls "since we switched to Fable": d854
  (12-07 16:09 TR, owner m3194) dropped Fable; subagent Fable output fell from 631k (12-07) to 46k (12-08).
  The main session was not on Fable on 12-07 or 12-08.
- Output tokens did not rise: the total fell every day from 12-05 (4.79M) to 12-08 (2.49M), and the
  subagent share stayed at 76-80%. The faster limit drain the owner reports (d879, m3326) is therefore not
  explained by output tokens; input/cache tokens and limit accounting were not measured (unverified).
- The model profile changed twice on 12-08: economy at 17:08 TR (d886) and back to balanced at 00:50 TR
  12-09 (d894, d895). Subagent Sonnet output rose to 717k on 12-08, the highest of the five days.
- The Agent model-picker hook (`model_hook.py`, commit `5ce3ad9`, approved d876 at 08:49 TR 12-08) was not
  active during the day: the delegation log (`~/.claude/cimcime/delegations.db`) has 4 `agent:` picks from
  09:00 to 01:59 TR (12-08 06:00-22:59Z) against 157 subagents started in that window, then 14 picks in
  the next hour. So most 12-08 subagents ran on the model the caller passed or the agent file pinned, not
  on the picker's choice. Exact registration time (02:23 TR 12-09) is unverified: `~/.claude/settings.json`
  was edited again at 02:53 TR; the first picks after the gap are at 02:17 and 02:22 TR.
- The Telegram reply-log hook lead is not confirmed: the channel plist's `--settings` still does not
  carry it (it is registered in `~/.claude/settings.json`), but the message log has outbound rows in every
  active hour of 12-07 and 12-08, including 32 in 01:00-01:59 TR 12-09, and the hook is their only writer
  apart from voice notes. Replies were being logged before 02:23 TR.

## Proposals that need the owner (nothing below was done by this work)

- P1. Paste the foreseeable allow lines from `docs/agents/permission-readiness.md` into the existing
  `autoMode.allow` array in `~/.claude/settings.json` in one go: service restart over ssh, read-only
  post-deploy checks, `gh pr merge` in `barisdemirkap/forward-deployed-engineer`, Pi update script, release tags.
- P2. Decide whether `src/cimcime/approval_hook.py` should allow a narrow remote `ssh <host> sudo systemctl
  restart <named unit>` (today every non-alfred `systemctl restart` is blocked). Safety hook: not touched.
- P3. Approve a scheduled `cimcime ci-audit` (daily, alert on non-zero) and set the Actions budget to $0 in
  GitHub billing (Cimcime has no access to billing settings).
- P4. Approve a screenshot check (headless browser on the live admin panel) as a mandatory step before the
  owner is shown any UI work.
- P5. Approve building `cimcime pipeline` (PR -> merged -> deployed -> verified), plus the release flow of
  d898/d903 so merges no longer go live on their own.
- P6. Approve a weekly cost line (outbound characters, tokens per merged PR) in `status`.
- P7. Merge this PR (not merged by this work).

## Checklist for Cimcime from now on

1. A block: one message, every foreseeable allow line, no options (permission-readiness).
2. Owner shares information: note it; do not change direction until he asks.
3. A feature: run the surface checklist; UI: critic, screenshots, then the owner.
4. "Done" means live and checked, with the time of the check.
5. Fewer, shorter messages; Turkish written directly.
