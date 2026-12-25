#!/usr/bin/env bash
# Nightly backup of every local SQLite database (owner m2087). Restored 2026-12-05: the first version was
# committed only in the deploy checkout and lost when it was re-created (decision 717).
# Consistent copies via `sqlite3 .backup`,
# integrity-checked, 0700 directory, 14-day retention, result logged. Never touches the Peace dataset
# (~/.local/share/peace: ADR-0002/0016 keep raw owner data out of backups) and never uploads anything.
set -uo pipefail

DEST_ROOT="${CIMCIME_BACKUP_DIR:-$HOME/Backups/nightly}"
KEEP_DAYS="${CIMCIME_BACKUP_KEEP_DAYS:-14}"
STAMP="$(date +%Y%m%d-%H%M)"
DEST="$DEST_ROOT/$STAMP"
LOG="${CIMCIME_BACKUP_LOG:-$HOME/.local/state/cimcime/db-backup.log}"
SQLITE="$(command -v sqlite3 || echo /usr/bin/sqlite3)"

# label=path  (missing files are skipped; add new databases here)
DBS=(
  "alfred=$HOME/.config/alfred/alfred.db"
  "sepet=$HOME/.config/sepet/sepet.db"
  "camondo=$HOME/.local/share/camondo/camondo.db"
  "mercury=$HOME/Projects/mercury/mercury.db"
  "cimcime-messages=$HOME/.claude/channels/telegram/messages.db"
  "cimcime-memory=$HOME/.claude/channels/telegram/memory.db"
  "cimcime-delegations=$HOME/.claude/cimcime/delegations.db"
  "cimcime-jobs=$HOME/.local/state/cimcime/jobs.db"
  "cimcime-usage-history=$HOME/.local/state/cimcime/usage-history.db"
  "saint-jerome=$HOME/.local/share/saint-jerome/saint_jerome.db"
  "sebastian=$HOME/.local/share/sebastian/sebastian.db"
  "la-fontaine=$HOME/.local/share/la-fontaine/la_fontaine.db"
  "alan-turing=$HOME/.local/share/alan-turing/alan_turing.db"
  "hr=$HOME/Projects/hr/data/hr.db"
)
# plain files worth keeping next to the databases
FILES=("$HOME/.local/state/cimcime/queue.json")
# The user config (memory mode, models, repo). Same lookup as cimcime.config: $CIMCIME_CONFIG wins, else the
# user config dir. Saved as cimcime.toml whatever its source name (board 20261207-134425-e965, sweep S3).
if [ -n "${CIMCIME_CONFIG:-}" ]; then
  CONFIG="$CIMCIME_CONFIG"
elif [ "$(uname -s)" = "Darwin" ]; then
  CONFIG="$HOME/Library/Application Support/cimcime/cimcime.toml"
else
  CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/cimcime/cimcime.toml"
fi

mkdir -p "$(dirname "$LOG")" "$DEST_ROOT"
chmod 700 "$DEST_ROOT"
umask 077
mkdir -p "$DEST"

ok=0; fail=0; skipped=0
log() { echo "$(date -u +%FT%TZ) $*" >>"$LOG"; }

for entry in "${DBS[@]}"; do
  label="${entry%%=*}"; src="${entry#*=}"
  if [ ! -f "$src" ]; then skipped=$((skipped+1)); continue; fi
  out="$DEST/$label.db"
  if "$SQLITE" "$src" ".backup '$out'" 2>>"$LOG" && [ "$("$SQLITE" "$out" 'pragma integrity_check;' 2>>"$LOG")" = "ok" ]; then
    ok=$((ok+1))
  else
    fail=$((fail+1)); log "FAIL $label ($src)"; rm -f "$out"
  fi
done
for f in "${FILES[@]}"; do [ -f "$f" ] && cp "$f" "$DEST/" 2>>"$LOG"; done
if [ -f "$CONFIG" ]; then
  cp "$CONFIG" "$DEST/cimcime.toml" 2>>"$LOG" || { fail=$((fail+1)); log "FAIL config ($CONFIG)"; }
fi
# Prove it restores: scripts/restore-backup.sh <this backup> <scratch dir>.

# retention: drop dated directories older than KEEP_DAYS
find "$DEST_ROOT" -mindepth 1 -maxdepth 1 -type d -mtime "+$KEEP_DAYS" -exec rm -rf {} + 2>>"$LOG"

log "backup $STAMP ok=$ok fail=$fail skipped=$skipped dest=$DEST"
[ "$fail" -eq 0 ]
