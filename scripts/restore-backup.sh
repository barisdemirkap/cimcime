#!/usr/bin/env bash
# Restore one backup made by scripts/backup-dbs.sh into a SCRATCH directory and verify it.
#   scripts/restore-backup.sh <backup dir> <scratch dir>
# Never writes to the live locations: the target must be new or empty, and putting a restored file back in
# place is a separate, deliberate step by hand. Each database is copied with `sqlite3 .backup`, must pass
# `pragma integrity_check` and list its tables; queue.json must parse as JSON and cimcime.toml as TOML.
# Prints one line per file and `restore ok N files` or `restore FAILED`; exit 1 on any failure.
# On success it touches ~/.local/state/cimcime/backups/restore-drill, the marker `cimcime doctor` reads
# as proof of a recent restore drill (set CIMCIME_RESTORE_MARKER to write it elsewhere, e.g. in tests).
set -uo pipefail

SRC="${1:-}"; DST="${2:-}"
if [ -z "$SRC" ] || [ -z "$DST" ]; then echo "usage: $0 <backup dir> <scratch dir>" >&2; exit 2; fi
if [ ! -d "$SRC" ]; then echo "no such backup: $SRC" >&2; exit 2; fi
if [ -e "$DST" ] && [ -n "$(ls -A "$DST" 2>/dev/null)" ]; then
  echo "refusing: $DST is not empty (restore only into a new or empty scratch directory)" >&2; exit 2
fi
SQLITE="$(command -v sqlite3 || echo /usr/bin/sqlite3)"
PY="$(command -v python3 || echo /usr/bin/python3)"
umask 077
mkdir -p "$DST"

ok=0; fail=0
for db in "$SRC"/*.db; do
  [ -f "$db" ] || continue
  label="$(basename "$db" .db)"; out="$DST/$label.db"
  if "$SQLITE" "$db" ".backup '$out'" 2>/dev/null \
     && [ "$("$SQLITE" "$out" 'pragma integrity_check;' 2>/dev/null)" = "ok" ]; then
    tables="$("$SQLITE" "$out" "select count(*) from sqlite_master where type='table';" 2>/dev/null)"
    echo "ok   $label ($tables tables)"; ok=$((ok+1))
  else
    echo "FAIL $label"; fail=$((fail+1)); rm -f "$out"
  fi
done
if [ -f "$SRC/queue.json" ]; then
  if "$PY" -c 'import json,sys; json.load(open(sys.argv[1]))' "$SRC/queue.json" 2>/dev/null; then
    cp "$SRC/queue.json" "$DST/queue.json"; echo "ok   queue.json"; ok=$((ok+1))
  else
    echo "FAIL queue.json (not JSON)"; fail=$((fail+1))
  fi
fi
if [ -f "$SRC/cimcime.toml" ]; then
  if "$PY" -c 'import sys,tomllib; tomllib.load(open(sys.argv[1],"rb"))' "$SRC/cimcime.toml" 2>/dev/null; then
    cp "$SRC/cimcime.toml" "$DST/cimcime.toml"; echo "ok   cimcime.toml"; ok=$((ok+1))
  else
    echo "FAIL cimcime.toml (not TOML, or python3 has no tomllib: needs 3.11+)"; fail=$((fail+1))
  fi
fi

if [ "$fail" -eq 0 ] && [ "$ok" -gt 0 ]; then
  echo "restore ok $ok files into $DST"
  MARKER="${CIMCIME_RESTORE_MARKER:-$HOME/.local/state/cimcime/backups/restore-drill}"
  mkdir -p "$(dirname "$MARKER")" && touch "$MARKER" && echo "drill marker: $MARKER"
  exit 0
fi
echo "restore FAILED ok=$ok fail=$fail"; exit 1
