#!/usr/bin/env bash
# Render and (re)load the scheduled LaunchAgents that `cimcime service install` does not manage:
# the nightly SQLite backup (com.cimcime.db-backup) and the daily continuity drill
# (com.cimcime.continuity-drill). Fills REPO_PATH, CIMCIME_BIN and STATE_DIR from this checkout.
# Usage: scripts/install_scheduled_jobs.sh [--dry-run]   (--dry-run prints the rendered plists only)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$REPO/.venv/bin/cimcime"
STATE="${CIMCIME_STATE_DIR:-$HOME/.local/state/cimcime}"
DEST_DIR="$HOME/Library/LaunchAgents"
DRY=0; [ "${1:-}" = "--dry-run" ] && DRY=1

render() {
  sed -e "s#CIMCIME_BIN#$BIN#g" -e "s#REPO_PATH#$REPO#g" -e "s#STATE_DIR#$STATE#g" "$1"
}

for label in com.cimcime.db-backup com.cimcime.continuity-drill; do
  src="$REPO/scripts/$label.plist"
  if [ "$DRY" = 1 ]; then render "$src"; continue; fi
  mkdir -p "$STATE" "$DEST_DIR"
  tmp="$(mktemp)"; render "$src" >"$tmp"
  plutil -lint "$tmp" >/dev/null
  if grep -q -E 'CIMCIME_BIN|REPO_PATH|STATE_DIR' "$tmp"; then echo "unrendered placeholder in $label" >&2; exit 1; fi
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  mv "$tmp" "$DEST_DIR/$label.plist"
  launchctl bootstrap "gui/$(id -u)" "$DEST_DIR/$label.plist"
  echo "loaded $label"
done
