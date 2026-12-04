#!/bin/zsh
# Installs the netwatch LaunchAgent. Optional steps (need your password) are printed, not run silently.
#   scripts/install_netwatch.sh            install/refresh the agent
#   scripts/install_netwatch.sh --sudoers  also allow netwatch's recovery commands without a password
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.cimcime.netwatch"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
chmod +x "$REPO/scripts/netwatch.sh"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$REPO/scripts/netwatch.sh</string></array>
  <key>StartInterval</key><integer>30</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key><string>$REPO/logs/launchd-netwatch.err</string>
</dict>
</plist>
EOF
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed $LABEL (every 30 s, log: $REPO/logs/netwatch.log)"

if [[ "$1" == "--sudoers" ]]; then
  F=/etc/sudoers.d/cimcime-netwatch
  RULE="$USER ALL=(root) NOPASSWD: /usr/sbin/ipconfig set * DHCP, /usr/sbin/networksetup -setnetworkserviceenabled Ethernet on, /usr/sbin/networksetup -setnetworkserviceenabled Ethernet off"
  echo "$RULE" | sudo tee "$F" >/dev/null
  sudo chmod 440 "$F"
  sudo visudo -cf "$F"
  echo "sudoers rule installed: $F"
fi
