#!/bin/sh
# Run a heavy command (test suite, mutation list, render, search) through the Cimcime heavy-job gate.
# Copy this file into a repo; it needs nothing else from Cimcime (ADR-0026 there).
#
#   scripts/heavy-run.sh [--cores N] [--timeout S] -- command [args...]
#
# CIMCIME_HEAVY_OFF=1   run directly; cimcime is not called at all
# CIMCIME_BIN           the cimcime program (default: on PATH, then ~/.local/bin/cimcime)
# The command sees CIMCIME_HEAVY_CORES, the number of units it got; when it runs directly this is not
# set, so use ${CIMCIME_HEAVY_CORES:-1}.
#
# - What the command leaves running in its process group is ended with it: put start, test and stop of a server
#   in ONE gated command, or start the server outside the gate or in its own session.
# - The time limit and TERM reach only that group. Children with their own group (Postgres from pgserver,
#   Chrome from Puppeteer) survive.
# - A terminal as stdin becomes /dev/null. Ctrl-Z stops the wrapper, not the job.
# - Searches: at most 2 units. This is a rule for callers, not enforced.

heavy_direct() {
    while [ $# -gt 0 ] && [ "$1" != "--" ]; do shift; done
    [ $# -gt 1 ] || { echo "usage: heavy-run.sh [--cores N] [--timeout S] -- command [args...]" >&2; exit 2; }
    shift
    exec "$@"
}

[ "${CIMCIME_HEAVY_OFF:-}" = 1 ] && heavy_direct "$@"

heavy_bin=${CIMCIME_BIN:-cimcime}
if ! command -v "$heavy_bin" >/dev/null 2>&1; then
    heavy_bin=$HOME/.local/bin/cimcime
fi
if ! command -v "$heavy_bin" >/dev/null 2>&1; then
    echo "heavy-run: warning: cimcime not found, running without the gate" >&2
    heavy_direct "$@"
fi
# cimcime removes this file just before it starts the command: while it exists, nothing has run.
if ! heavy_pending=$(mktemp "${TMPDIR:-/tmp}/heavy.XXXXXX"); then
    echo "heavy-run: warning: cannot make a temporary file, running without the gate" >&2
    heavy_direct "$@"
fi

# In the background with "wait", so that a TERM to this script reaches the gate.
heavy_signal= heavy_pid=
trap 'heavy_signal=143; [ -z "$heavy_pid" ] || kill -TERM "$heavy_pid" 2>/dev/null' TERM HUP
# sh starts a background child with INT ignored, and the gate listens to INT only once Python is up. So while
# the command has not started, TERM goes too.
trap 'heavy_signal=130; [ -z "$heavy_pid" ] || kill -INT "$heavy_pid" 2>/dev/null
    [ -z "$heavy_pid" ] || [ ! -e "$heavy_pending" ] || kill -TERM "$heavy_pid" 2>/dev/null' INT
CIMCIME_HEAVY_PENDING=$heavy_pending "$heavy_bin" heavy "$@" <&0 &
heavy_pid=$!
[ -z "$heavy_signal" ] || kill -TERM "$heavy_pid" 2>/dev/null
wait "$heavy_pid"
heavy_status=$?
while [ -n "$heavy_signal" ] && kill -0 "$heavy_pid" 2>/dev/null; do # a signal interrupts "wait"
    wait "$heavy_pid"
    heavy_status=$?
done

if [ ! -e "$heavy_pending" ]; then
    exit "$heavy_status"
fi
rm -f "$heavy_pending"
# Stopped while it waited (by us, or the gate itself by a signal): that is not a broken gate.
[ -n "$heavy_signal" ] && exit "$heavy_signal"
[ "$heavy_status" -gt 128 ] && exit "$heavy_status"
echo "heavy-run: warning: cimcime could not start (exit $heavy_status), running without the gate" >&2
heavy_direct "$@"
