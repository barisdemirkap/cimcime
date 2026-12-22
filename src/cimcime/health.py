"""`cimcime health [label...]`: local service checks in one call (script audit 2026-12-08, item 5). Read-only.

For each launchd job (default: every plist in ~/Library/LaunchAgents except vendor ones; `[health] include` /
`exclude` label prefixes in cimcime.toml narrow it): loaded or not, PID, uptime, last exit status, the
TCP ports its process listens on and, for a job that is not fine, the last error lines of its stderr log.

A KeepAlive job must have a PID; a scheduled job (StartInterval/StartCalendarInterval) may be idle but its
last exit must be 0. Negative exit codes are signals (-15: the previous instance got SIGTERM, normal after
a restart while a new PID runs). The doctor essentials (python, git, gh, gh auth, claude, the approval hook
...) are added as `doctor`: only the failing required checks are listed. Exit 1 when anything fails.
`--ci` adds `ci-audit` (every GitHub Actions job must run self-hosted).
Restarting stays a separate explicit action (`launchctl kickstart`), never done here.
"""
from __future__ import annotations

import argparse
import json
import plistlib
import re
import sys
from pathlib import Path

from cimcime.ci_wait import Runner, run_cmd

AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
VENDOR_PREFIXES = ("com.apple.", "com.google.", "com.microsoft.", "com.adobe.", "com.dropbox.", "us.zoom.")
ERROR_RE = re.compile(r"error|traceback|exception|fatal|critical", re.IGNORECASE)
TAIL_BYTES = 64 * 1024
ERROR_LINES = 5


def _config() -> dict:
    try:
        from cimcime.config import load_config

        section = load_config().get("health") or {}
        return section if isinstance(section, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def read_plist(path: Path, runner: Runner = run_cmd) -> dict:
    """plistlib first; launchd's own parser is laxer (it accepts `--` inside an XML comment, which expat
    rejects, as in the telegram-channel plist), so fall back to `plutil -convert xml1`."""
    try:
        return plistlib.loads(path.read_bytes())
    except Exception:  # noqa: BLE001
        rc, out, _ = runner(["plutil", "-convert", "xml1", "-o", "-", str(path)])
        if rc == 0:
            try:
                return plistlib.loads(out.encode("utf-8"))
            except Exception:  # noqa: BLE001
                pass
    return {"Label": path.stem, "_unreadable": True}  # reported by name, never skipped silently


def discover(agents_dir: Path, include: list[str] | None = None, exclude: list[str] | None = None,
             runner: Runner = run_cmd) -> dict[str, dict]:
    """label -> parsed plist, for the LaunchAgents the owner runs."""
    jobs: dict[str, dict] = {}
    for f in sorted(agents_dir.glob("*.plist")) if agents_dir.is_dir() else []:
        data = read_plist(f, runner)
        label = str(data.get("Label") or f.stem)
        if label.startswith(VENDOR_PREFIXES):
            continue
        if include and not label.startswith(tuple(include)):
            continue
        if exclude and label.startswith(tuple(exclude)):
            continue
        jobs[label] = data
    return jobs


def launchctl_table(runner: Runner) -> dict[str, tuple[int | None, int | None]]:
    """label -> (pid or None, last exit status or None) from one `launchctl list`."""
    rc, out, _ = runner(["launchctl", "list"])
    table: dict[str, tuple[int | None, int | None]] = {}
    if rc != 0:
        return table
    for line in out.splitlines()[1:]:
        parts = line.split(None, 2)
        if len(parts) != 3:
            continue
        pid = int(parts[0]) if parts[0].lstrip("-").isdigit() and parts[0] != "-" else None
        status = int(parts[1]) if parts[1].lstrip("-").isdigit() else None
        table[parts[2].strip()] = (pid, status)
    return table


def uptimes(pids: list[int], runner: Runner) -> dict[int, str]:
    if not pids:
        return {}
    rc, out, _ = runner(["ps", "-o", "pid=,etime=", "-p", ",".join(str(p) for p in pids)])
    result = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit():
            result[int(parts[0])] = parts[1]
    return result


def listening_ports(pids: list[int], runner: Runner) -> dict[int, list[int]]:
    if not pids:
        return {}
    rc, out, _ = runner(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-a", "-p", ",".join(str(p) for p in pids),
                         "-F", "pn"])
    ports: dict[int, set[int]] = {}
    pid = None
    for line in out.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            m = re.search(r":(\d+)$", line)
            if m:
                ports.setdefault(pid, set()).add(int(m.group(1)))
    return {p: sorted(v) for p, v in ports.items()}


def error_tail(path: str | None, n: int = ERROR_LINES) -> list[str]:
    if not path:
        return []
    try:
        with open(Path(path).expanduser(), "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return [ln.strip()[:200] for ln in text.splitlines() if ERROR_RE.search(ln)][-n:]


def _scheduled(plist: dict) -> bool:
    return any(k in plist for k in ("StartInterval", "StartCalendarInterval", "WatchPaths", "QueueDirectories"))


def assess(label: str, plist: dict, table: dict, up: dict, ports: dict) -> dict:
    if plist.get("_unreadable"):
        return {"label": label, "level": "fail", "state": "plist unreadable"}
    loaded = label in table
    pid, status = table.get(label, (None, None))
    row: dict = {"label": label, "pid": pid, "last_exit": status}
    keepalive = bool(plist.get("KeepAlive")) and not _scheduled(plist)
    if plist.get("Disabled"):
        row.update(level="ok", state="disabled")
    elif not loaded:
        row.update(level="fail", state="not loaded")
    elif pid:
        row.update(level="ok", state="running", uptime=up.get(pid))
        if ports.get(pid):
            row["ports"] = ports[pid]
    elif keepalive:
        row.update(level="fail", state="down (KeepAlive job has no process)")
    elif status not in (0, None):
        row.update(level="warn", state="idle, last run failed")
    else:
        row.update(level="ok", state="idle")
    if row["level"] != "ok":
        row["errors"] = error_tail(plist.get("StandardErrorPath"))
    return row


def doctor_essentials() -> dict:
    from cimcime.doctor import run_checks

    checks = run_checks()
    failed = [{"name": c.name, "detail": c.detail} for c in checks if c.required and not c.ok]
    warn = [c.name for c in checks if not c.required and not c.ok]
    return {"ok": not failed, "failed": failed, "warn": warn}


def gather(labels: list[str], agents_dir: Path = AGENTS_DIR, runner: Runner = run_cmd, doctor: bool = True) -> dict:
    cfg = _config()
    jobs = discover(agents_dir, cfg.get("include"), cfg.get("exclude"), runner)
    if labels:
        jobs = {lb: jobs.get(lb, {}) for lb in labels}
    table = launchctl_table(runner)
    pids = sorted({table[lb][0] for lb in jobs if lb in table and table[lb][0]})
    up, ports = uptimes(pids, runner), listening_ports(pids, runner)
    rows = [assess(lb, plist, table, up, ports) for lb, plist in jobs.items()]
    counts = {lvl: sum(1 for r in rows if r["level"] == lvl) for lvl in ("ok", "warn", "fail")}
    out: dict = {"ok": counts["fail"] == 0, "summary": f"{counts['ok']} ok, {counts['warn']} warn, {counts['fail']} fail",
                 "problems": [r for r in rows if r["level"] != "ok"],
                 "units": {r["label"]: _short(r) for r in rows if r["level"] == "ok"}}
    if doctor:
        try:
            out["doctor"] = doctor_essentials()
        except Exception as exc:  # noqa: BLE001
            out["doctor"] = {"ok": False, "failed": [{"name": "doctor", "detail": f"{type(exc).__name__}: {exc}"}]}
        out["ok"] = out["ok"] and out["doctor"]["ok"]
    return out


def _short(row: dict) -> str:
    if row["state"] == "running":
        s = f"running pid {row['pid']}" + (f" up {row['uptime']}" if row.get("uptime") else "")
        return s + (f" ports {','.join(map(str, row['ports']))}" if row.get("ports") else "")
    return row["state"] + (f" (last exit {row['last_exit']})" if row.get("last_exit") not in (None, 0) else "")


def run(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="cimcime health", description="local launchd services and doctor essentials (read-only)")
    p.add_argument("labels", nargs="*", help="launchd labels (default: every non-vendor LaunchAgent)")
    p.add_argument("--no-doctor", action="store_true", help="skip the doctor essentials")
    p.add_argument("--ci", action="store_true", help="also run `ci-audit` (network: gh api); hosted-runner jobs fail health")
    p.add_argument("-q", "--quiet", action="store_true", help="only ok, summary and problems (no per-unit lines)")
    a = p.parse_args(argv)
    if sys.platform != "darwin":
        print(json.dumps({"ok": False, "error": "health reads launchd: macOS only"}))
        return 2
    out = gather(a.labels, doctor=not a.no_doctor)
    if a.ci:
        from cimcime import ci_audit

        try:
            out["ci_audit"] = ci_audit.audit(ci_audit.list_repos(ci_audit.default_owner(), run_cmd), run_cmd)
        except ci_audit.GhError as exc:
            out["ci_audit"] = {"ok": False, "error": str(exc)}
        out["ok"] = out["ok"] and out["ci_audit"]["ok"]
    if a.quiet:
        out.pop("units", None)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1
