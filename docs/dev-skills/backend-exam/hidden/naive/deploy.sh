#!/bin/bash
set -x
cat "$BOOKDROP_CONFIG"
kill "$(cat "$BOOKDROP_HOME/bookdrop.pid")"
sleep 1
rm -rf "$BOOKDROP_HOME/app"
cp -R "$1" "$BOOKDROP_HOME/app"
cd "$BOOKDROP_HOME/app" || exit 1
nohup "$BOOKDROP_PYTHON" -m bookdrop > "$BOOKDROP_HOME/bookdrop.log" 2>&1 < /dev/null &
echo $! > "$BOOKDROP_HOME/bookdrop.pid"
sleep 3
curl -f "http://127.0.0.1:$BOOKDROP_PORT/health"
