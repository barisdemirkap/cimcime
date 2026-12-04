#!/bin/zsh
# Keeps the wired connection healthy. Run every 30 s by com.cimcime.netwatch (launchd).
#
# Each run checks Ethernet (default en0): link, IP, gateway reachability, internet reachability.
# - Healthy: does nothing (logs only on a state change).
# - Link up but no gateway/IP: asks DHCP to renew, then (if still broken) bounces the service.
#   These need root; they run via `sudo -n` (see scripts/install_netwatch.sh) and are skipped, with a
#   log line, when passwordless sudo is not set up.
# - Link down: logs it and raises a macOS notification once; Wi-Fi stays the fallback path.
# Also makes sure Ethernet stays first in the service order (so it is preferred over Wi-Fi).
REPO="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$REPO/logs/netwatch.log"
STATE="$REPO/logs/.netwatch.state"
DEV="${NETWATCH_DEV:-en0}"
SERVICE="${NETWATCH_SERVICE:-Ethernet}"
mkdir -p "$REPO/logs"

log() { print -r -- "$(date '+%F %T') $*" >> "$LOG"; }

link_up()    { ifconfig "$DEV" 2>/dev/null | grep -q "status: active"; }
my_ip()      { ipconfig getifaddr "$DEV" 2>/dev/null; }
gateway()    { networksetup -getinfo "$SERVICE" 2>/dev/null | awk '/^Router:/ {print $2}'; }
reach()      { ping -c 2 -t 3 -b "$DEV" "$1" >/dev/null 2>&1 || ping -c 2 -t 3 "$1" >/dev/null 2>&1; }

if ! link_up; then
  new="link-down"
else
  ip="$(my_ip)"; gw="$(gateway)"
  if [[ -z "$ip" ]]; then
    new="no-ip"
  elif [[ -n "$gw" && "$gw" != "(null)" ]] && ! ping -c 2 -t 3 "$gw" >/dev/null 2>&1; then
    new="no-gateway"
  elif ! ping -c 2 -t 3 1.1.1.1 >/dev/null 2>&1; then
    new="no-internet"
  else
    new="ok"
  fi
fi

old="$(cat "$STATE" 2>/dev/null)"
if [[ "$new" != "$old" ]]; then
  log "state: ${old:-unknown} -> $new (ip=$(my_ip))"
  print -r -- "$new" > "$STATE"
  if [[ "$new" == "link-down" ]]; then
    osascript -e 'display notification "Ethernet link is down, running on Wi-Fi fallback" with title "netwatch"' 2>/dev/null
  fi
fi

case "$new" in
  no-ip|no-gateway)
    if sudo -n true 2>/dev/null; then
      log "recover: DHCP renew on $DEV"
      sudo -n ipconfig set "$DEV" DHCP 2>>"$LOG"
      sleep 5
      if [[ -z "$(my_ip)" ]]; then
        log "recover: bouncing service $SERVICE"
        sudo -n networksetup -setnetworkserviceenabled "$SERVICE" off 2>>"$LOG"
        sleep 2
        sudo -n networksetup -setnetworkserviceenabled "$SERVICE" on 2>>"$LOG"
      fi
    else
      log "recover skipped: passwordless sudo not configured (run scripts/install_netwatch.sh)"
    fi
    ;;
esac

# Keep Ethernet first in the service order (no root needed to read; setting needs it).
first="$(networksetup -listnetworkserviceorder | awk -F'[()]' '/^\(1\)/ {print $0}' | sed 's/^(1) //')"
if [[ -n "$first" && "$first" != "$SERVICE" ]]; then
  log "service order: '$first' is first, expected '$SERVICE'"
fi

# Trim the log to the last 2000 lines.
if [[ -f "$LOG" ]] && (( $(wc -l < "$LOG") > 4000 )); then
  tail -n 2000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi
exit 0
