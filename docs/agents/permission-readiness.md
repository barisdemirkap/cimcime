# Permission readiness

Claude Code's auto-mode classifier (separate from `permissions` and from `src/cimcime/approval_hook.py`)
judges every risky action again, and does not count a Telegram message as the owner asking in the
conversation. On 2026-12-08 the allow lines were requested one at a time over three hours
(`docs/postmortems/2026-12-08-owner-feedback.md`, incident 1). This file is the one list, so a future ask
is ONE message.

Cimcime never edits `~/.claude/settings.json`, the approval hook rules or any safety hook; the owner
pastes lines into the existing `autoMode.allow` array (never a second `autoMode` block), then checks them
with `claude auto-mode config`. Lines stay narrow: one action, one target, and the condition "the owner
asked for it in the conversation".

## Already granted (verified 2026-12-08/09, decisions 900-908; confirm with `claude auto-mode config`)

1. `voice speak` to the owner's own Telegram chat.
2. FarmWatch deploy on the cloud VM over ssh (`deploy/farmwatch-deploy.sh <version>`).
3. `gh pr merge` on `barisdemirkap/farmwatch-*` pull requests.
4. Editing `/opt/farmwatch-cloud-server/deploy/.env` on `farmwatch-cloud` over ssh, with a backup copy first.

## Foreseeable, not yet granted (request together, in one message, when the first one blocks)

Each is a proposal for the owner, written to be pasted as an `allow` string:

- Service restart after a deploy or `.env` change: "Running `sudo systemctl restart farmwatch-cloud-server` (and its sibling FarmWatch units) on farmwatch-cloud over ssh is allowed when the owner asked for that deploy or config change in the conversation".
- Read-only checks after a deploy: "Running `journalctl`, `systemctl status` and `git -C /opt/farmwatch-cloud-server rev-parse HEAD` on farmwatch-cloud over ssh is allowed".
- Merging the Cimcime repo's own PRs: "Running gh pr merge on a barisdemirkap/forward-deployed-engineer pull request is allowed when the owner asked to merge that PR in the conversation".
- Dashboard and mobile-app repos if they deploy by a different script: name the script and the host exactly, as for the cloud VM.
- The Raspberry Pi farm node: "Running the update script on the farm Pi over ssh (route in ~/.ssh/config) is allowed when the owner asked for that version".
- Creating a release tag and branch in `barisdemirkap/farmwatch-*` (decision 898): "Running git tag and git push of a vMAJOR.MINOR.PATCH tag in barisdemirkap/farmwatch-* is allowed when the owner asked for that release".

Two layers must both agree. The repo's `approval_hook.py` still blocks a local `systemctl restart` except
for the alfred unit (`_systemctl`, `_launchctl`): restarts on a remote host go over ssh and are judged
by the classifier, not by that rule. Loosening the hook is the owner's decision (postmortem proposal P2).

## When blocked anyway

1. Do not retry, do not split the same action into smaller pieces, do not use another tool for it (the
   classifier is a guard, ADR-0001).
2. Send ONE message: the exact blocked action, the reason the classifier gave, and every allow line from the
   list above that the same job will need next (not just the first). Record it with `queue await`.
3. Meanwhile keep everything else moving (tests, PRs, review). No option lists and no "tap Onayla"
   workarounds: the owner has said he wants neither (m3445, m3453).
4. When he confirms, retest once with a harmless action and report the result.
