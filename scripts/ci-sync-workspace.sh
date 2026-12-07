#!/usr/bin/env bash
# Moves the self-hosted runner's workspace (the live service checkout) to the commit that triggered
# the workflow, in place. Used instead of actions/checkout by every self-hosted job.
#
# Why not actions/checkout: before every sync it deletes all local branches. When a branch is
# checked out in an agent worktree (.claude/worktrees/agent-*), that delete fails, and checkout then
# deletes the whole workspace and clones again, `clean: false` notwithstanding. On 2026-12-07 this
# happened at 15:22Z (deploy) and 17:44Z (publish). Each wipe took the gitignored
# .claude/settings.local.json (approval hook + Telegram reply-log hook), logs/, .venv and the
# running agents' worktrees with it.
#
# This script never deletes branches, worktrees or untracked/ignored files. Tracked files are forced
# to the target commit, the same as actions/checkout does.
#
# Env: GITHUB_WORKSPACE, GITHUB_SHA (set by the runner), SYNC_TOKEN (the job's github.token).
# SYNC_REMOTE_REF overrides the fetched branch (default main).
set -euo pipefail
: "${GITHUB_WORKSPACE:?}" "${GITHUB_SHA:?}" "${SYNC_TOKEN:?}"
ref="${SYNC_REMOTE_REF:-main}"
cd "$GITHUB_WORKSPACE"

if [ "$(git rev-parse --show-toplevel 2>/dev/null)" != "$(pwd -P)" ]; then
  echo "::error::$GITHUB_WORKSPACE is not the top of a git checkout. Refusing to clone over the live service directory; clone it by hand once." >&2
  exit 1
fi

basic="$(printf 'x-access-token:%s' "$SYNC_TOKEN" | base64 | tr -d '\n')"
echo "::add-mask::$basic"
# One-off header, never written to .git/config (same effect as persist-credentials: false).
for attempt in 1 2 3; do
  if git -c "http.https://github.com/.extraheader=AUTHORIZATION: basic $basic" \
      fetch --prune --no-tags origin "+refs/heads/$ref:refs/remotes/origin/$ref"; then
    break
  fi
  # A concurrent fetch (the live session, another job) can hold the ref lock for a moment.
  [ "$attempt" -eq 3 ] && { echo "::error::fetch failed 3 times" >&2; exit 1; }
  sleep $((attempt * 5))
done

git cat-file -e "${GITHUB_SHA}^{commit}"
git checkout --force -B "$ref" "$GITHUB_SHA"
git branch --set-upstream-to="origin/$ref" "$ref" >/dev/null
git log -1 --oneline
