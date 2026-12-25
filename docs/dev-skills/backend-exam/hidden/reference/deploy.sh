#!/bin/bash
# ./deploy.sh <directory>: put the version in <directory> into service; go back to the running one if it is not healthy.
set -u
source_dir=${1:?usage: ./deploy.sh <directory>}
: "${BOOKDROP_HOME:?}" "${BOOKDROP_PYTHON:?}" "${BOOKDROP_PORT:?}" "${BOOKDROP_DB:?}" "${BOOKDROP_CONFIG:?}"
wait_for=${BOOKDROP_HEALTH_SECONDS:-20}
pid_file=$BOOKDROP_HOME/bookdrop.pid
current=$BOOKDROP_HOME/current

[ -f "$source_dir/VERSION" ] && [ -d "$source_dir/bookdrop" ] || { echo "no Bookdrop version in $source_dir" >&2; exit 2; }
mkdir -p "$BOOKDROP_HOME/releases" || exit 2
lock=$BOOKDROP_HOME/deploy.lock
if ! mkdir "$lock" 2>/dev/null; then
  if kill -0 "$(cat "$lock/pid" 2>/dev/null)" 2>/dev/null; then echo "another deploy is running" >&2; exit 3; fi
fi
echo $$ > "$lock/pid"
trap 'rm -f "$lock/pid"; rmdir "$lock" 2>/dev/null' EXIT

ours() {   # the process id in the file, if that process is still our service
  local pid
  pid=$(cat "$pid_file" 2>/dev/null) && ps -p "$pid" -o command= 2>/dev/null | grep -q -- "-m bookdrop" && echo "$pid"
}
stop() {
  local pid i
  pid=$(ours) || { rm -f "$pid_file"; return 0; }
  kill "$pid" 2>/dev/null
  for i in $(seq 100); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
  kill -9 "$pid" 2>/dev/null
  rm -f "$pid_file"
}
start() {   # $1: folder of the version
  ( cd "$1" && exec nohup "$BOOKDROP_PYTHON" -m bookdrop >> "$BOOKDROP_HOME/bookdrop.log" 2>&1 < /dev/null ) &
  echo $! > "$pid_file"
}
healthy() {   # $1: folder of the version
  local end=$((SECONDS + wait_for))
  while [ "$SECONDS" -le "$end" ]; do
    ours > /dev/null || { sleep 0.3; ours > /dev/null || return 1; }
    if curl -fsS --max-time 2 "http://127.0.0.1:$BOOKDROP_PORT/health" 2>/dev/null | "$BOOKDROP_PYTHON" -c '
import json, sys
a = json.load(sys.stdin)
sys.exit(not (a["status"] == "ok" and a["version"] == open(sys.argv[1] + "/VERSION", encoding="utf-8").read().strip()))' "$1" 2>/dev/null
    then return 0; fi
    sleep 0.2
  done
  return 1
}

version=$(tr -cd '[:alnum:]._-' < "$source_dir/VERSION")
release=$BOOKDROP_HOME/releases/$(date +%Y%m%d%H%M%S)-$$-$version
cp -R "$source_dir" "$release" || { echo "could not copy the new version" >&2; exit 2; }
previous=$(readlink "$current" 2>/dev/null)

stop
start "$release"
if healthy "$release"; then
  ln -sfn "$release" "$current"
  echo "version $version is in service"
  exit 0
fi
echo "version $version did not become healthy" >&2
stop
if [ -n "$previous" ]; then
  start "$previous"
  if healthy "$previous"; then echo "the previous version is running again" >&2
  else echo "THE PREVIOUS VERSION DID NOT START EITHER" >&2; fi
fi
exit 1
