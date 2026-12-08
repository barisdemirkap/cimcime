"""Remote devices (ADR-0021): reach a device the owner runs somewhere else, diagnose it, intervene.

`cimcime remote list | doctor <device> | run <device> <action> | exec <device> -- <command> |
wifi-add <device> --ssid <name>`

A device is declared in cimcime.toml and is reached over plain `ssh`, so keys, users and jump
hosts stay in ~/.ssh/config where the owner already manages them:

    [remote.farm-pi]
    description = "site gateway"
    routes = ["farm-pi", "farm-pi-vpn"]    # ssh destinations, tried in order (LAN first, then VPN)
    services = ["local-server"]            # systemd units `doctor` expects to be active
    git_dirs = ["/opt/local-server"]       # `doctor --profile service`: deployed commit of each checkout
    journal_since = "-1h"                  # `doctor --profile service`: journal window (default -1h)
    [remote.farm-pi.actions]
    restart-server = "sudo -n systemctl restart local-server"

* `doctor` is read-only and runs one probe script per call. A check it could not run is reported
  as `unknown`, never as ok. `doctor --profile service` (script audit 2026-12-08, item 5) adds a second
  read-only probe for a server: warning-or-worse journal lines per service since `journal_since` (count
  and the last lines), the deployed commit of each `git_dirs` checkout, and available memory.
* `run` executes only the actions named in the config. `exec` runs an ad-hoc command.
* Every `run`, `exec` and `wifi-add` (also a failed attempt) appends one line to
  `remote-audit.jsonl` in the state dir. A Wi-Fi password travels on stdin only: it is never
  part of a command line and never written to the audit log.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from cimcime.config import ConfigError, load_config

# (route, command, stdin) -> (exit code, combined output)
SSH = Callable[..., tuple[int, str]]

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:-]*$")
_PATH = re.compile(r"^/[A-Za-z0-9._/-]*$")
_SINCE = re.compile(r"^-\d+(s|min|h|d)$")
MEM_WARN_PCT = 10  # available memory below this is a warning
JOURNAL_LAST = 3
CONNECT_TIMEOUT_S = 8
COMMAND_TIMEOUT_S = 120
BOOT_LOOP_PER_DAY = 3
DISK_WARN_PCT = 90


class RemoteError(RuntimeError):
    pass


@dataclass(frozen=True)
class Device:
    name: str
    routes: tuple[str, ...]
    services: tuple[str, ...] = ()
    actions: dict[str, str] = field(default_factory=dict)
    description: str = ""
    git_dirs: tuple[str, ...] = ()
    journal_since: str = "-1h"


@dataclass(frozen=True)
class Finding:
    level: str  # ok | warn | fail | unknown
    check: str
    detail: str


def _names(value: object, what: str, device: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"[remote.{device}] {what} must be a list of strings")
    for v in value:
        # A leading "-" would be read by ssh/systemctl as an option, not as a name.
        if not _NAME.match(v):
            raise ConfigError(f"[remote.{device}] {what}: {v!r} is not a plain name")
    return tuple(value)


def load_devices(config: dict | None = None) -> dict[str, Device]:
    config = load_config() if config is None else config
    section = config.get("remote") or {}
    if not isinstance(section, dict):
        raise ConfigError("[remote] must be a table of devices")
    devices = {}
    for name, raw in section.items():
        if not _NAME.match(name) or not isinstance(raw, dict):
            raise ConfigError(f"[remote.{name}] is not a valid device table")
        routes = _names(raw.get("routes"), "routes", name)
        if not routes:
            raise ConfigError(f"[remote.{name}] needs at least one route")
        actions = raw.get("actions") or {}
        if not isinstance(actions, dict) or not all(
            _NAME.match(k) and isinstance(v, str) and v.strip() for k, v in actions.items()
        ):
            raise ConfigError(f"[remote.{name}.actions] must map plain names to commands")
        git_dirs = raw.get("git_dirs") or []
        if not isinstance(git_dirs, list) or not all(isinstance(d, str) and _PATH.match(d) for d in git_dirs):
            raise ConfigError(f"[remote.{name}] git_dirs must be a list of absolute paths")
        since = str(raw.get("journal_since") or "-1h")
        if not _SINCE.match(since):
            raise ConfigError(f"[remote.{name}] journal_since: {since!r} is not like -30min, -1h, -2d")
        devices[name] = Device(name, routes, _names(raw.get("services") or [], "services", name),
                               dict(actions), str(raw.get("description") or ""), tuple(git_dirs), since)
    return devices


def ssh_run(route: str, command: str, stdin: str | None = None) -> tuple[int, str]:
    argv = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={CONNECT_TIMEOUT_S}", route, command]
    # Without input ssh must not inherit our stdin (it would swallow the caller's terminal input).
    feed = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, **feed)
    except subprocess.TimeoutExpired:
        return 255, f"timed out after {COMMAND_TIMEOUT_S}s"
    except OSError as e:
        return 255, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def pick_route(device: Device, ssh: SSH) -> tuple[str | None, list[tuple[str, str]]]:
    """The first route that answers, and (route, why) for each one tried before it."""
    failed = []
    for route in device.routes:
        rc, out = ssh(route, "true")
        if rc == 0:
            return route, failed
        failed.append((route, (out.strip().splitlines() or [f"exit {rc}"])[-1][:120]))
    return None, failed


def _unreachable(failed: list[tuple[str, str]]) -> str:
    return "unreachable: " + "; ".join(f"{r} ({why})" for r, why in failed)


# Read-only. Each section is one check; a check whose tool is missing prints nothing, which the
# parser reports as unknown. Service names arrive as arguments ("$@"), never inside the script.
PROBE = r"""
echo @@now; date +%s
echo @@boots; journalctl --list-boots -o json 2>/dev/null
echo @@unclean; j=$(journalctl -b -q --no-pager 2>/dev/null | head -n 3000); [ -n "$j" ] && printf '%s\n' "$j" | grep -c -E 'uncleanly shut down|not properly unmounted'
echo @@default_route; ip route show default 2>/dev/null
echo @@internet; if command -v ping >/dev/null 2>&1; then ping -c 1 -W 3 1.1.1.1 >/dev/null 2>&1 && echo ok || echo fail; fi
echo @@dns; if command -v getent >/dev/null 2>&1; then getent hosts one.one.one.one >/dev/null 2>&1 && echo ok || echo fail; fi
echo @@time_synced; timedatectl show -p NTPSynchronized --value 2>/dev/null
echo @@wireless_ifaces; [ -d /sys/class/net ] && ls /sys/class/net | grep -c '^wl'
echo @@wifi_profiles; if command -v nmcli >/dev/null 2>&1; then nmcli -t -f TYPE connection show 2>/dev/null | grep -c '^802-11-wireless$'; fi
echo @@root_mount; awk '$2=="/"{print $4; exit}' /proc/mounts 2>/dev/null
echo @@disk_used_pct; df -P / 2>/dev/null | awk 'NR==2{print $5}'
echo @@failed_units; systemctl --failed --no-legend --plain 2>/dev/null | awk '{print $1}'
echo @@services; for u in "$@"; do printf '%s=%s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null)"; done
true
"""


def probe_command(services: tuple[str, ...]) -> str:
    return " ".join(["sh", "-c", shlex.quote(PROBE), "sh", *(shlex.quote(s) for s in services)])


def parse_probe(text: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("@@"):
            current = line[2:].strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def _int(value: str | None) -> int | None:
    try:
        return int((value or "").strip().rstrip("%"))
    except ValueError:
        return None


def _boots_last_day(sections: dict[str, str]) -> int | None:
    now = _int(sections.get("now"))
    try:
        boots = json.loads(sections.get("boots") or "")
        return sum(1 for b in boots if now is not None and b["first_entry"] / 1e6 >= now - 86400) if now else None
    except (ValueError, TypeError, KeyError):
        return None


def findings(sections: dict[str, str], device: Device) -> list[Finding]:
    out: list[Finding] = []

    def add(check: str, level: str | None, detail: str) -> None:
        out.append(Finding(level or "unknown", check, detail if level else "could not be checked on this device"))

    def yes_no(check: str, key: str, good: str, ok: str, bad: str, bad_level: str = "fail") -> None:
        v = sections.get(key)
        add(check, None if not v else "ok" if v == good else bad_level, ok if v == good else bad)

    boots = _boots_last_day(sections)
    add("boots", None if boots is None else "warn" if boots >= BOOT_LOOP_PER_DAY else "ok",
        f"{boots} boots in the last 24 h" + (" (power cuts or a crash loop)" if (boots or 0) >= BOOT_LOOP_PER_DAY else ""))
    unclean = _int(sections.get("unclean"))
    add("shutdown", None if unclean is None else "warn" if unclean else "ok",
        "the last shutdown was unclean (power loss): check the filesystem and saved settings" if unclean else "last shutdown was clean")
    route = sections.get("default_route")
    add("default-route", None if route is None else "ok" if route else "fail", route or "no default route: the device has no uplink")
    yes_no("internet", "internet", "ok", "1.1.1.1 answers", "no answer from 1.1.1.1")
    yes_no("dns", "dns", "ok", "names resolve", "name resolution fails")
    yes_no("clock", "time_synced", "yes", "synchronised", "not synchronised: timestamps and TLS may be wrong", "warn")
    wireless, profiles = _int(sections.get("wireless_ifaces")), _int(sections.get("wifi_profiles"))
    if wireless and profiles is not None:
        add("wifi-profile", "ok" if profiles else "warn",
            f"{profiles} saved Wi-Fi profile(s)" if profiles else
            "a wireless interface but no saved Wi-Fi profile: it cannot rejoin Wi-Fi by itself (see `remote wifi-add`)")
    mount = sections.get("root_mount")
    add("root-fs", None if not mount else "fail" if "ro" in mount.split(",") else "ok",
        "root filesystem is mounted read-only (storage errors)" if mount and "ro" in mount.split(",") else "read-write")
    disk = _int(sections.get("disk_used_pct"))
    add("disk", None if disk is None else "warn" if disk >= DISK_WARN_PCT else "ok", f"/ is {disk}% full")
    if "failed_units" in sections:
        failed = sections["failed_units"].split()
        add("failed-units", "warn" if failed else "ok", ", ".join(failed) if failed else "none")
    else:
        add("failed-units", None, "")
    states = dict(line.split("=", 1) for line in (sections.get("services") or "").splitlines() if "=" in line)
    for s in device.services:
        state = states.get(s)
        add(f"service {s}", None if not state else "ok" if state == "active" else "fail", state or "")
    return out


# The service profile: $1 = journal window, then service names, then "--", then checkout paths. Read-only.
SERVICE_PROBE = r"""
since=$1; shift
echo @@mem_avail_pct; awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{if (t) printf "%d\n", a*100/t}' /proc/meminfo 2>/dev/null
mode=unit
for x in "$@"; do
  if [ "$x" = "--" ]; then mode=dir; continue; fi
  if [ "$mode" = unit ]; then
    echo "@@journal $x"
    if command -v journalctl >/dev/null 2>&1; then
      j=$(journalctl -u "$x" --since "$since" -p warning -q --no-pager -o short-iso 2>/dev/null)
      if [ -n "$j" ]; then printf '%s\n' "$j" | grep -c .; printf '%s\n' "$j" | tail -n 3; else echo 0; fi
    fi
  else
    echo "@@git $x"
    git -c safe.directory="$x" -C "$x" log -1 --format='%h %cs %s' 2>/dev/null
  fi
done
true
"""


def service_probe_command(device: Device) -> str:
    args = [device.journal_since, *device.services, "--", *device.git_dirs]
    return " ".join(["sh", "-c", shlex.quote(SERVICE_PROBE), "sh", *(shlex.quote(a) for a in args)])


def service_findings(sections: dict[str, str], device: Device) -> list[Finding]:
    out: list[Finding] = []
    mem = _int(sections.get("mem_avail_pct"))
    out.append(Finding("unknown", "memory", "could not be checked on this device") if mem is None else
               Finding("warn" if mem < MEM_WARN_PCT else "ok", "memory", f"{mem}% available"))
    for s in device.services:
        lines = (sections.get(f"journal {s}") or "").splitlines()
        count = _int(lines[0]) if lines else None
        if count is None:
            out.append(Finding("unknown", f"journal {s}", "could not be checked on this device"))
        elif count == 0:
            out.append(Finding("ok", f"journal {s}", f"no warning or error lines since {device.journal_since}"))
        else:
            last = " || ".join(ln.strip()[:160] for ln in lines[1:][-JOURNAL_LAST:])
            out.append(Finding("warn", f"journal {s}", f"{count} warning+ lines since {device.journal_since}; last: {last}"))
    for d in device.git_dirs:
        head = sections.get(f"git {d}")
        out.append(Finding("ok", f"deployed {d}", head) if head else
                   Finding("unknown", f"deployed {d}", "no git checkout readable there"))
    return out


def doctor(device: Device, ssh: SSH, profile: str = "device") -> tuple[str | None, list[Finding]]:
    route, failed = pick_route(device, ssh)
    if route is None:
        return None, [Finding("fail", "route", _unreachable(failed))]
    first = (Finding("warn", "route", f"via {route}, a fallback route; {_unreachable(failed)}") if failed
             else Finding("ok", "route", f"via {route}"))
    rc, text = ssh(route, probe_command(device.services))
    if rc != 0 and "@@" not in text:
        return route, [first, Finding("fail", "probe", (text.strip().splitlines() or [f"exit {rc}"])[-1][:200])]
    found = [first, *findings(parse_probe(text), device)]
    if profile == "service":
        rc, text = ssh(route, service_probe_command(device))
        if rc != 0 and "@@" not in text:
            found.append(Finding("fail", "service probe", (text.strip().splitlines() or [f"exit {rc}"])[-1][:200]))
        else:
            found += service_findings(parse_probe(text), device)
    return route, found


def audit(log: Path, device: str, route: str | None, kind: str, what: str, rc: int | None, now: float | None = None) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    at = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = json.dumps({"at": at, "device": device, "route": route, "kind": kind, "what": what, "rc": rc})
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _audited(device: Device, kind: str, what: str, command: str, ssh: SSH, log: Path,
             stdin: str | None = None, now: float | None = None) -> tuple[int, str]:
    route, failed = pick_route(device, ssh)
    if route is None:
        audit(log, device.name, None, kind, what, None, now)
        raise RemoteError(f"{device.name} {_unreachable(failed)}")
    rc, out = ssh(route, command, stdin) if stdin is not None else ssh(route, command)
    audit(log, device.name, route, kind, what, rc, now)
    return rc, out


def run_action(device: Device, action: str, ssh: SSH, log: Path, now: float | None = None) -> tuple[int, str]:
    if action not in device.actions:
        known = ", ".join(sorted(device.actions)) or "none configured"
        raise RemoteError(f"{device.name} has no action {action!r} (available: {known})")
    return _audited(device, "action", action, device.actions[action], ssh, log, now=now)


def exec_command(device: Device, command: str, ssh: SSH, log: Path, now: float | None = None) -> tuple[int, str]:
    if not command.strip():
        raise RemoteError("no command given")
    return _audited(device, "exec", command, command, ssh, log, now=now)


# $1 = SSID (also the profile name), $2 = interface; the password is the first line of stdin.
WIFI_ADD = r"""
IFS= read -r p || exit 64
if nmcli -t -f NAME connection show | grep -Fxq -- "$1"; then
  sudo -n nmcli connection modify "$1" wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$p" || exit $?
else
  sudo -n nmcli connection add type wifi con-name "$1" ifname "$2" ssid "$1" wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$p" connection.autoconnect yes || exit $?
fi
sudo -n nmcli connection up "$1"
"""


def wifi_add(device: Device, ssid: str, password: str, ssh: SSH, log: Path, ifname: str = "wlan0",
             now: float | None = None) -> tuple[int, str]:
    """Save (or repair) a WPA-PSK Wi-Fi profile with autoconnect on a NetworkManager device."""
    if not ssid or len(ssid.encode("utf-8")) > 32 or not ssid.isprintable() or ssid.startswith("-"):
        raise RemoteError("SSID must be 1-32 bytes of printable text")
    if not 8 <= len(password) <= 63 or not password.isprintable():
        raise RemoteError("a WPA password is 8-63 printable characters")
    if not _NAME.match(ifname):
        raise RemoteError(f"{ifname!r} is not an interface name")
    command = " ".join(["sh", "-c", shlex.quote(WIFI_ADD), "sh", shlex.quote(ssid), shlex.quote(ifname)])
    return _audited(device, "wifi-add", ssid, command, ssh, log, stdin=password + "\n", now=now)


def audit_path() -> Path:
    from cimcime.workqueue import state_dir

    return state_dir() / "remote-audit.jsonl"


def run(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="cimcime remote")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="configured devices")
    d = sub.add_parser("doctor", help="read-only diagnosis; exit 1 if any check fails")
    d.add_argument("device")
    d.add_argument("--json", action="store_true")
    d.add_argument("--profile", choices=["device", "service"], default="device",
                   help="service: also journal warnings per service, deployed commit per git_dirs, memory")
    r = sub.add_parser("run", help="run an action named in the device's config")
    r.add_argument("device")
    r.add_argument("name")
    e = sub.add_parser("exec", help="run an ad-hoc command (audited)")
    e.add_argument("device")
    e.add_argument("command", nargs=argparse.REMAINDER)
    w = sub.add_parser("wifi-add", help="save a Wi-Fi profile; the password is read from the terminal or stdin")
    w.add_argument("device")
    w.add_argument("--ssid", required=True)
    w.add_argument("--ifname", default="wlan0")
    args = p.parse_args(argv)
    try:
        devices = load_devices()
        if args.action == "list":
            if not devices:
                print("no devices configured: add a [remote.<name>] table to cimcime.toml")
            for dev in devices.values():
                print(f"{dev.name}: routes={','.join(dev.routes)} services={','.join(dev.services) or '-'} "
                      f"actions={','.join(sorted(dev.actions)) or '-'}" + (f"  # {dev.description}" if dev.description else ""))
            return 0
        if args.device not in devices:
            print(f"unknown device {args.device!r} (configured: {', '.join(devices) or 'none'})", file=sys.stderr)
            return 2
        dev = devices[args.device]
        if args.action == "doctor":
            route, found = doctor(dev, ssh_run, args.profile)
            if args.json:
                print(json.dumps({"device": dev.name, "route": route, "findings": [f.__dict__ for f in found]}))
            else:
                for f in found:
                    print(f"[{f.level:<4.4}] {f.check}: {f.detail}")
            return 1 if any(f.level == "fail" for f in found) else 0
        if args.action == "run":
            rc, out = run_action(dev, args.name, ssh_run, audit_path())
        elif args.action == "exec":
            command = args.command[1:] if args.command[:1] == ["--"] else args.command
            rc, out = exec_command(dev, " ".join(command), ssh_run, audit_path())
        else:
            if sys.stdin.isatty():
                import getpass

                password = getpass.getpass(f"Wi-Fi password for {args.ssid}: ")
            else:
                password = sys.stdin.readline().rstrip("\r\n")
            rc, out = wifi_add(dev, args.ssid, password, ssh_run, audit_path(), ifname=args.ifname)
        sys.stdout.write(out if out.endswith("\n") or not out else out + "\n")
        return rc
    except (ConfigError, RemoteError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
