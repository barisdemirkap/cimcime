"""`cimcime doctor`: check the prerequisites Cimcime needs, on any OS."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def _version(cmd: list[str]) -> tuple[bool, str]:
    """(did not report an error, first line it printed)."""
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return True, ""
    lines = (out.stdout or out.stderr).strip().splitlines()
    return out.returncode == 0, lines[0] if lines else ""


def _tool_check(binary: str, version_args: list[str], hint: str, required: bool = True) -> Check:
    path = shutil.which(binary)
    if not path:
        return Check(binary, False, f"not found on PATH. {hint}", required)
    ran, said = _version([path, *version_args])
    if not ran:  # e.g. /usr/bin/git on a Mac without Apple's command line tools
        return Check(binary, False, f"{path} does not run{f' ({said})' if said else ''}. {hint}", required)
    return Check(binary, True, said or path, required)


def run_checks() -> list[Check]:
    checks = [
        Check("python", sys.version_info >= (3, 11), sys.version.split()[0] + " (need >= 3.11)"),
        _tool_check("git", ["--version"], "Install from https://git-scm.com (macOS: `xcode-select --install`)"),
        _tool_check("gh", ["--version"], "Install from https://cli.github.com, then `gh auth login`"),
        _tool_check("claude", ["--version"], "Install Claude Code: https://claude.com/claude-code"),
        _tool_check("uv", ["--version"], "Optional: https://docs.astral.sh/uv", required=False),
    ]
    if shutil.which("gh"):
        try:
            ok = subprocess.run(["gh", "auth", "status"], capture_output=True, timeout=15).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        checks.append(Check("gh auth", ok, "logged in" if ok else "run `gh auth login`"))
    checks.append(state_repo_check())
    checks.append(approval_hook_check())
    checks.append(model_hook_check())
    checks.append(model_alias_check())
    reply_hook = reply_log_hook_check()
    if reply_hook is not None:
        checks.append(reply_hook)
    checks.append(continuity_check())
    checks.append(launchd_args_check())
    checks += data_protection_checks()
    checks += backup_checks()
    checks.append(runner_checkout_check())
    checks.append(handoff_startup_check())
    checks.append(memory_index_check())
    checks.append(compaction_health_check())
    installed = installed_prompt_check()
    if installed is not None:
        checks.append(installed)
    installed_mode = installed_memory_mode_check()
    if installed_mode is not None:
        checks.append(installed_mode)
    if sys.platform.startswith("linux"):
        checks += linux_vm_checks()
    return checks


def state_repo_check() -> Check:
    """Which repository gets Cimcime's issues? Without `cimcime init` it is the origin of the current folder: in a
    downloaded copy that is the author's repository. Warn only: a checkout of one's own may rely on the origin."""
    from cimcime.config import REPO_ENV_VAR, _repo_from_git_remote, load_config

    fix = "run `cimcime init <your GitHub name>/cimcime-state`"
    try:
        repo = os.environ.get(REPO_ENV_VAR) or load_config().get("repo")
    except (OSError, ValueError) as exc:
        return Check("state repository", False, f"config unreadable ({type(exc).__name__}): {fix} --force", required=False)
    if repo:
        return Check("state repository", True, str(repo), required=False)
    origin = _repo_from_git_remote()
    where = f"this folder's origin {origin} would be used" if origin else "no repository is configured"
    return Check("state repository", False, f"not chosen, {where}: {fix}", required=False)


def approval_hook_check(home: Path | None = None, cwd: Path | None = None) -> Check:
    """Is the ADR-0016 approval-gate hook wired into a Claude Code settings file? (warn only: installing is the owner's step)"""
    home, cwd = home or Path.home(), cwd or Path.cwd()
    for path in (cwd / ".claude" / "settings.local.json", cwd / ".claude" / "settings.json", home / ".claude" / "settings.json"):
        try:
            hooks = json.loads(path.read_text()).get("hooks", {}).get("PreToolUse", [])
            for entry in hooks:
                if "Bash" in str(entry.get("matcher", "")) and any(
                    "approval_hook" in str(h.get("command", "")) for h in entry.get("hooks", [])
                ):
                    return Check("approval hook", True, f"installed in {path}", required=False)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return Check(
        "approval hook",
        False,
        "not installed: agent Bash calls are not gated. See docs/approval-hook.md (guard against model mistakes, not a security boundary)",
        required=False,
    )


CHECKOUT = Path(__file__).resolve().parents[2]


def model_hook_check(home: Path | None = None, cwd: Path | None = None) -> Check:
    """Is the Agent model hook (model_hook.py, PreToolUse on `Agent`) registered in a Claude Code settings file?
    Without it the `[kind complexity risk]` tag is ignored and no model is picked. Hooks are not shipped in the
    checked-in .claude/settings.json (python3 is a Store stub on Windows); the block lives in
    .claude/settings.owner.example.json and is copied into .claude/settings.local.json. A registered hook must also
    start on a minimal PATH, as headless runs have, and have logged no failure in the last day: from 14 to 22
    December 2026 it was registered, failed on every headless call and nobody was told.
    Only a command from the user's own settings or from Cimcime's own checkout is run: the current folder may be
    somebody else's project, and what its settings file says is not to be executed by a check."""
    home, cwd = home or Path.home(), cwd or Path.cwd()
    own_checkout = cwd.resolve() == CHECKOUT
    not_tried = None
    for path in (cwd / ".claude" / "settings.local.json", cwd / ".claude" / "settings.json", home / ".claude" / "settings.json"):
        try:
            for entry in json.loads(path.read_text()).get("hooks", {}).get("PreToolUse", []):
                commands = [str(h.get("command", "")) for h in entry.get("hooks", [])]
                command = next((c for c in commands if "model_hook" in c or "model-hook" in c), None)
                if str(entry.get("matcher", "")) == "Agent" and command:
                    if not own_checkout and path != home / ".claude" / "settings.json":
                        not_tried = not_tried or path
                        continue
                    problem = (model_hook_start_problem(command, home, cwd if own_checkout else home)
                               or model_hook_recent_failure())
                    detail = f"registered in {path}" + (f", but {problem}. See docs/model-selector.md" if problem else "")
                    return Check("agent model hook", not problem, detail, required=False)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    if not_tried:
        problem = model_hook_recent_failure()
        return Check("agent model hook", False, f"registered in {not_tried}, but not tried: doctor runs only commands from "
                     "~/.claude/settings.json or Cimcime's own checkout" + (f"; {problem}" if problem else ""), required=False)
    return Check(
        "agent model hook",
        False,
        "not registered: Agent calls get no automatic model. Copy the PreToolUse block of "
        ".claude/settings.owner.example.json into .claude/settings.local.json",
        required=False,
    )


def model_hook_start_problem(command: str, home: Path, project: Path) -> str | None:
    """Run the registered command as a headless run would, with an event it ignores. None when it works, or when it
    cannot be tried here (no `sh`: Windows without Git Bash)."""
    sh = shutil.which("sh")
    if not sh:
        return None
    path = "/usr/bin:/bin" if os.name == "posix" else os.environ.get("PATH", "")
    env = {**os.environ, "PATH": path, "HOME": str(home), "CLAUDE_PROJECT_DIR": str(project)}
    try:
        res = subprocess.run([sh, "-c", command], input='{"tool_name": "doctor"}', capture_output=True, text=True,
                             timeout=30, env=env, cwd=project)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"it does not run ({type(exc).__name__})"
    if res.returncode == 0 and not res.stdout.strip():
        return None
    last = (res.stderr.strip().splitlines() or [f"exit code {res.returncode}"])[-1]
    return f"it does not start with PATH={path}: {last[:200]}"


def model_hook_recent_failure(now: datetime | None = None) -> str | None:
    """Failures the hook logged in the last 24 hours."""
    from cimcime.model_hook import error_log

    since = ((now or datetime.now(timezone.utc)) - timedelta(days=1)).isoformat()
    recent = []
    try:
        for line in error_log().read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
                if row["at"] >= since:
                    recent.append(row["detail"])
            except (ValueError, KeyError, TypeError):
                continue
    except OSError:
        return None
    return f"it failed {len(recent)} time(s) in the last 24 hours, last: {recent[-1]}" if recent else None


def model_alias_check(home: Path | None = None, cwd: Path | None = None) -> Check:
    """Do the `opus` / `sonnet` aliases resolve to the owner's ids (cimcime.models.ALIAS_ENV, owner 2026-12-22)?
    Claude Code reads them from the `env` block of a settings file; the first file that sets a name wins here,
    in Claude Code's precedence order (local, project, user). Warn only: the settings file is the owner's."""
    from cimcime.models import ALIAS_ENV

    home, cwd = home or Path.home(), cwd or Path.cwd()
    found: dict[str, str] = {}
    for path in (cwd / ".claude" / "settings.local.json", cwd / ".claude" / "settings.json", home / ".claude" / "settings.json"):
        try:
            env = json.loads(path.read_text()).get("env") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(env, dict):
            for name in ALIAS_ENV:
                if name in env and name not in found:
                    found[name] = str(env[name])
    for name in ALIAS_ENV:  # a process environment value overrides the settings files
        if os.environ.get(name):
            found[name] = os.environ[name]
    wrong = [f"{n}={found.get(n, 'unset')} (want {v})" for n, v in ALIAS_ENV.items() if found.get(n) != v]
    if not wrong:
        return Check("model aliases", True, ", ".join(f"{n}={v}" for n, v in ALIAS_ENV.items()), required=False)
    return Check("model aliases", False, "; ".join(wrong) + ": add them to the `env` block of ~/.claude/settings.json "
                 "(see .claude/settings.owner.example.json)", required=False)


def reply_log_hook_check(home: Path | None = None, cwd: Path | None = None, log_path: Path | None = None) -> Check | None:
    """Is the Telegram reply logging hook (PostToolUse on the reply tool) registered? None when Telegram is not
    in use (no message log). Without it outbound replies are never logged and the watchdog reports answered
    messages as unanswered; this went unnoticed once after the hook moved to settings.owner.example.json."""
    from cimcime.message_log import default_path

    if not (log_path or default_path()).exists():
        return None
    home, cwd = home or Path.home(), cwd or Path.cwd()
    for path in (cwd / ".claude" / "settings.local.json", cwd / ".claude" / "settings.json", home / ".claude" / "settings.json"):
        try:
            for entry in json.loads(path.read_text()).get("hooks", {}).get("PostToolUse", []):
                if "telegram" in str(entry.get("matcher", "")) and any(
                    "telegram_reply_hook" in str(h.get("command", "")) for h in entry.get("hooks", [])
                ):
                    return Check("telegram reply log hook", True, f"installed in {path}", required=False)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return Check(
        "telegram reply log hook",
        False,
        "not installed: outbound Telegram replies are not logged. Copy the hooks block of "
        ".claude/settings.owner.example.json into .claude/settings.local.json (docs/SETUP-NOTES.md)",
        required=False,
    )


def continuity_check(due: int | None = None, installed: bool | None = None) -> Check:
    """Warn if the work queue has due items but nothing will ever wake the session (ADR-0018)."""
    if due is None:
        from cimcime.workqueue import WorkQueue

        due = len(WorkQueue().due())
    if installed is None:
        from cimcime import service

        installed = service.continuity_installed()
    if due and not installed:
        return Check("continuity driver", False, f"{due} due queue item(s) but the driver is not installed: run `cimcime service install`", required=False)
    return Check("continuity driver", True, "installed" if installed else "not installed (queue empty)", required=False)


def _read_plist(path: Path) -> dict | None:
    """Parse a plist. launchd tolerates things strict XML does not (`--` inside a comment), so when
    plistlib refuses, ask macOS's own plutil before giving up."""
    import plistlib

    try:
        return plistlib.loads(path.read_bytes())
    except Exception:  # noqa: BLE001 - expat errors are not ValueErrors
        pass
    try:
        r = subprocess.run(["plutil", "-convert", "json", "-o", "-", str(path)], capture_output=True, text=True, timeout=15)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def launchd_args_check(agents_dir: Path | None = None, validate=None) -> Check:
    """Do our installed launchd jobs (com.cimcime.*) pass arguments the installed CLI accepts?

    A job calling `cimcime continuity --drill` before the CLI knew `--drill` failed silently for two days.
    Only plists whose program is the `cimcime` entry point are checked, by running the real argparse
    parser on the arguments (cli.validate_args) without executing the command. Required: a job that
    cannot start is a broken job. Commands without an extracted parser are listed as not checked.
    """
    if validate is None:
        from cimcime.cli import validate_args as validate
    agents = agents_dir if agents_dir is not None else Path.home() / "Library" / "LaunchAgents"
    checked, bad, unchecked = 0, [], []
    for plist in sorted(agents.glob("com.cimcime.*.plist")):
        data = _read_plist(plist)
        if data is None:
            bad.append(f"{plist.name}: unreadable plist")
            continue
        argv = [str(a) for a in data.get("ProgramArguments", [])]
        if not argv or Path(argv[0]).name != "cimcime":
            continue
        try:
            status, reason = validate(argv[1:])
        except Exception as exc:  # noqa: BLE001 - a validator bug is not a broken job and must not crash doctor
            status, reason = "not validated", f"validator error {type(exc).__name__}"
        if status == "rejected":
            bad.append(f"{plist.name}: `cimcime {' '.join(argv[1:])}` rejected: {reason}")
        elif status == "accepted":
            checked += 1
        else:
            unchecked.append(f"{plist.name} (`cimcime {' '.join(argv[1:])}`: {reason})")
    if bad:
        return Check("launchd job arguments", False, "; ".join(bad) + ". The job fails on every run: reinstall or fix the plist")
    detail = f"{checked} cimcime job(s) pass arguments the CLI accepts" if checked or unchecked else "no cimcime launchd jobs to check"
    if unchecked:
        detail += "; not checked: " + ", ".join(unchecked)
    return Check("launchd job arguments", True, detail)


AGENT_FILE = Path(__file__).resolve().parents[2] / ".claude" / "agents" / "cimcime.md"
HANDOFF_STEP = "handoff --latest"


def handoff_startup_check(agent_text: str | None = None, prompt: str | None = None) -> Check:
    """ADR-0022: the startup prompt and the agent's startup protocol must agree on reading the handoff
    brief (both name `handoff --latest`, or neither). A rotated session that skips it starts blind."""
    if prompt is None:
        from cimcime.service import STARTUP_PROMPT as prompt
    if agent_text is None:
        try:
            agent_text = AGENT_FILE.read_text(encoding="utf-8")
        except OSError:
            return Check("handoff at startup", True, f"agent file not found at {AGENT_FILE}; not checked", required=False)
    in_prompt, in_agent = HANDOFF_STEP in prompt, HANDOFF_STEP in agent_text
    if in_prompt != in_agent:
        where = "STARTUP_PROMPT" if in_prompt else ".claude/agents/cimcime.md"
        return Check("handoff at startup", False, f"only {where} says to run `{HANDOFF_STEP}`; make both agree")
    return Check("handoff at startup", True, "prompt and agent file both read the brief" if in_prompt else "neither reads the brief")


INSTALLED_CHANNEL_PLIST = Path.home() / "Library" / "LaunchAgents" / "com.cimcime.telegram-channel.plist"


def installed_prompt_check(plist: Path | None = None) -> Check | None:
    """Does the INSTALLED channel job pass today's STARTUP_PROMPT? A changed prompt reaches the session
    only after the plist is reinstalled. Read-only text check (launchd plists may carry `--` in comments,
    which strict XML parsers refuse). None when no such plist is installed; a warning, never a failure."""
    import html

    from cimcime.service import STARTUP_PROMPT

    path = plist if plist is not None else INSTALLED_CHANNEL_PLIST
    try:
        text = html.unescape(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        return Check("installed startup prompt", False, f"{path} unreadable ({type(exc).__name__})", required=False)
    if STARTUP_PROMPT in text:
        return Check("installed startup prompt", True, f"{path.name} passes the current STARTUP_PROMPT", required=False)
    return Check("installed startup prompt", False,
                 f"{path.name} does not pass the current STARTUP_PROMPT (an older prompt is installed): reinstall the service",
                 required=False)


COMPACTION_HOOK_COMMANDS = ("memory-snapshot --hook", "memory-compact --hook", "handoff --latest --hook")


def installed_memory_mode_check(plist: Path | None = None, mode: str | None = None,
                                hard_tokens: int | None = None) -> Check | None:
    """Memory plan section 10, step 1: does the INSTALLED channel unit run the configured `[memory] mode`?
    Compact needs `--autocompact <hard_tokens>` and the three compaction hooks; legacy needs none of them.
    A config change reaches the session only after the unit is reinstalled (scripts/install_telegram_launchd.sh,
    which every deploy that restarts the session runs). Required outside legacy (step 1 is not live
    otherwise); a leftover compact unit under a legacy config (rollback not applied) is a warning. None when
    no channel plist is installed."""
    import html
    import re

    from cimcime.service import memory_settings

    path = plist if plist is not None else INSTALLED_CHANNEL_PLIST
    try:
        text = html.unescape(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        return Check("installed memory mode", False, f"{path} unreadable ({type(exc).__name__})", required=False)
    if mode is None:
        mode, hard = memory_settings()
        hard_tokens = hard if hard_tokens is None else hard_tokens
    m = re.search(r"--autocompact'?\s+'?(\d+)", text)  # bare in the installer's plist, shell-quoted in `service install`'s
    installed = int(m.group(1)) if m else None
    hooks = [h for h in COMPACTION_HOOK_COMMANDS if h in text]
    fix = "reinstall: scripts/install_telegram_launchd.sh (or `cimcime service install`), then check again"
    if mode == "legacy":
        if installed is None and not hooks:
            return Check("installed memory mode", True, f"{path.name}: legacy, no --autocompact, no compaction hooks",
                         required=False)
        return Check("installed memory mode", False,
                     f"{path.name} still runs compact (--autocompact {installed}, {len(hooks)} hooks) but [memory] mode "
                     f"is legacy: {fix}", required=False)
    problems = []
    if installed != hard_tokens:
        problems.append(f"--autocompact {installed if installed is not None else 'missing'} (config {hard_tokens})")
    if missing := [h for h in COMPACTION_HOOK_COMMANDS if h not in hooks]:
        problems.append("hooks missing: " + ", ".join(missing))
    if problems:
        return Check("installed memory mode", False, f"{path.name} does not run [memory] mode {mode}: "
                                                     + "; ".join(problems) + f". {fix}")
    return Check("installed memory mode", True, f"{path.name}: {mode}, --autocompact {installed}, 3 compaction hooks")


def _private_perms_check(path: Path) -> Check | None:
    """Group/other access to a private data file or dir is a leak (warn only)."""
    if not path.exists():
        return None
    mode = path.stat().st_mode & 0o777
    ok = mode & 0o077 == 0
    fix = "chmod 700" if path.is_dir() else "chmod 600"
    return Check(f"perms {path.name}", ok, f"{oct(mode)[2:]}" + ("" if ok else f" is group/other accessible: run `{fix} {path}`"), required=False)


def data_protection_checks(home: Path | None = None, platform: str | None = None, run=subprocess.run) -> list[Check]:
    """Directive 7: disk encryption + private permissions on local data (all warn-only; fixing is the owner's step)."""
    home, platform = home or Path.home(), platform or sys.platform
    out: list[Check] = []
    if platform == "darwin":
        try:
            r = run(["fdesetup", "status"], capture_output=True, text=True, timeout=15)
            on = "FileVault is On" in r.stdout
        except (OSError, subprocess.SubprocessError):
            on = False
        out.append(Check("FileVault", on, "disk encryption on" if on else "off or unknown: enable it in System Settings so local databases are encrypted at rest", required=False))
    elif platform.startswith("linux"):
        try:
            r = run(["lsblk", "-o", "TYPE"], capture_output=True, text=True, timeout=15)
            on = "crypt" in r.stdout
        except (OSError, subprocess.SubprocessError):
            on = False
        out.append(Check("disk encryption", on, "LUKS volume found" if on else "no LUKS/crypt volume detected: enable full-disk encryption", required=False))
    if platform == "win32":  # no POSIX permission bits: every file would look open to everybody
        return out
    for rel in (".claude/channels/telegram/messages.db", ".config/alfred/alfred.db", ".local/state/cimcime"):
        c = _private_perms_check(home / rel)
        if c:
            out.append(c)
    return out


BACKUP_MAX_AGE_DAYS = 8
ENCRYPTED_SUFFIXES = {".age", ".gpg", ".enc", ".asc"}


def backup_checks(home: Path | None = None, now: float | None = None) -> list[Check]:
    """Directive 7: an encrypted, recent backup of ~/.local/state/cimcime/backups, and a restore drill marker.

    Warn only. Backups are encrypted files (.age/.gpg/.enc/.asc); a drill is proven by a
    `restore-drill` file there, touched by the owner after restoring a backup into a scratch dir.
    """
    import time

    home, now = home or Path.home(), now or time.time()
    root = home / ".local" / "state" / "cimcime" / "backups"
    files = [p for p in root.glob("*") if p.is_file() and p.name != "restore-drill"] if root.is_dir() else []
    # scripts/backup-dbs.sh writes dated directories of plain copies to ~/Backups/nightly (or $CIMCIME_BACKUP_DIR)
    nightly = Path(os.environ.get("CIMCIME_BACKUP_DIR") or home / "Backups" / "nightly")
    files += [p for p in nightly.glob("*") if p.is_dir()] if nightly.is_dir() else []
    if not files:
        return [Check("backup", False, f"no backup in {root} or {nightly}: create an encrypted backup (age/gpg) of the message and decision logs", required=False)]
    newest = max(files, key=lambda p: p.stat().st_mtime)
    age = (now - newest.stat().st_mtime) / 86400
    if newest.is_dir():
        inner = [q for q in newest.iterdir() if q.is_file()]
        enc = bool(inner) and all(q.suffix in ENCRYPTED_SUFFIXES for q in inner)
    else:
        enc = newest.suffix in ENCRYPTED_SUFFIXES
    out = [Check("backup", enc and age <= BACKUP_MAX_AGE_DAYS,
                 f"{newest.name}, {age:.0f} d old" + ("" if enc else ", NOT encrypted (expected .age/.gpg/.enc/.asc)")
                 + ("" if age <= BACKUP_MAX_AGE_DAYS else f", older than {BACKUP_MAX_AGE_DAYS} d"), required=False)]
    drill = root / "restore-drill"
    d_ok = drill.is_file() and drill.stat().st_mtime >= newest.stat().st_mtime - 30 * 86400
    out.append(Check("restore drill", d_ok, "restore verified recently" if d_ok else f"restore a backup into a scratch dir, then `touch {drill}`", required=False))
    return out


def linux_vm_checks(which=shutil.which, run=subprocess.run, user: str | None = None) -> list[Check]:
    """Extra checks for a headless Linux VM: the channel runs under `script` in a systemd user service that must outlive logout."""
    import getpass
    out = [Check("script", bool(which("script")), "util-linux `script` gives claude a pty" if which("script") else "not found. Install util-linux (apt install bsdutils)")]
    try:
        r = run(["loginctl", "show-user", user or getpass.getuser(), "--property=Linger"], capture_output=True, text=True, timeout=15)
        linger = "Linger=yes" in r.stdout
    except (OSError, subprocess.SubprocessError):
        linger = False
    out.append(Check("linger", linger, "the service survives logout" if linger else "run `loginctl enable-linger $USER` or the service stops when you log out"))
    out.append(Check("claude auth", True, "on a VM sign in once with `claude` (device/URL login) or export ANTHROPIC_API_KEY (spend: your decision)", required=False))
    return out


def memory_index_check(memory_path: Path | None = None, source: Path | None = None, now=None,
                       mode: str | None = None) -> Check:
    """Memory plan 1.2: the context index must keep up with the message log. Freshness is lag (age of the
    oldest row not yet indexed), so a quiet day passes. Required: fails over 24 h, and when the index is
    missing while the memory mode is not legacy; warns over 30 min. A stale index always says
    `index stale`, never something that reads like an empty but healthy one."""
    from cimcime import memory
    from cimcime.config import memory_mode
    from cimcime.message_log import default_path

    memory_path = memory_path or memory.default_path()
    source = source or default_path()
    mode = mode or memory_mode()[0]
    name = "memory index fresh"
    if not Path(source).exists():
        return Check(name, True, "no message log yet", required=False)
    try:
        lag = memory.index_lag(memory_path, source, now)
    except Exception as exc:  # noqa: BLE001 - an unreadable log is reported, not raised
        return Check(name, False, f"cannot read the index or the message log ({type(exc).__name__}: {exc})")
    if lag.state == "missing":
        return Check(name, False, f"index missing at {memory_path} ({lag.rows_behind} rows not indexed): the "
                                  "continuity driver creates it on its next pass", required=mode != "legacy")
    if lag.state == "fresh":
        return Check(name, True, f"{lag.rows_behind} rows behind, last fed {lag.last_fed_at or 'never recorded'}")
    detail = (f"index stale: {lag.rows_behind} rows behind, oldest unindexed {lag.lag_s / 3600:.1f} h old, "
              f"last fed {lag.last_fed_at or 'never recorded'}. Is the continuity driver running? "
              "`cimcime memory-index` feeds it by hand")
    return Check(name, False, detail, required=lag.state == "stale")


COMPACT_P90_MAX = 160_000  # memory plan section 8, threshold 5, mode compact
COMPACT_MEAN_MAX = 110_000
MODE_SWITCH_GRACE_H = 24  # the 24 h window still holds legacy history right after a switch to compact
# Fewer calls than this per compaction, over context_report.LOOP_RUN compactions in a row, is a loop. Healthy
# compact-mode days 2026-12-14..24: closest run 83 calls (the limit is 75), busiest day 43 compactions.
COMPACTION_LOOP_CALLS_MIN = 25
HOOK_EVENTS_PER_COMPACTION = (("PreCompact", -600, 60), ("PostCompact", -60, 600), ("SessionStart", -60, 600))


def compaction_health_check(directory: Path | None = None, health: dict | None = None, mode: str | None = None,
                            now=None) -> Check:
    """Gate (a) of board run 20261207-134425-e965: last compaction-hook result, compaction loops and p90
    context over the last 24 h. Required when `[memory] mode` is compact or budget; in legacy it only reports
    (p90 is 412k by design and no compaction hook is installed). Who acts on a failure: the continuity driver
    alarms the owner and opens a queue item for the live Cimcime session (first response, plan section 9
    kill rules); the weekly workflow review item audits it (q246/q247 pattern). Re-run spike S1 after any
    Claude Code upgrade: `--autocompact` and the hook payloads are not a published contract."""
    from datetime import datetime, timedelta, timezone

    from cimcime import memory
    from cimcime.config import memory_mode
    from cimcime.context_report import LOOP_RUN

    now = now or datetime.now(timezone.utc)
    mode = mode or memory_mode()[0]
    if health is None:
        from cimcime import context_report
        from cimcime.rotation import transcript_root

        health = context_report.health(transcript_root(), now)
    results = memory.hook_results(directory)
    last = results[-1] if results else None
    last_txt = (f"last hook {last['event']} {'ok' if last.get('ok') else 'FAILED'} at {str(last.get('at'))[:16]}"
                if last else "no hook run recorded")
    numbers = (f"{health['compactions']} compactions in 24 h, p90 {health['p90'] / 1000:.0f}k, "
               f"mean {health['mean'] / 1000:.0f}k over {health['calls']} calls; {last_txt}")
    run = health.get("tightest_run")
    if run is not None:
        numbers += f"; closest {LOOP_RUN} compactions {run} calls apart"
    if mode == "legacy":
        return Check("compaction health", True, f"legacy mode, report only: {numbers}", required=False)
    problems = []
    if health["p90"] > COMPACT_P90_MAX:
        problems.append(f"p90 {health['p90'] / 1000:.0f}k over {COMPACT_P90_MAX // 1000}k")
    if health["mean"] > COMPACT_MEAN_MAX:
        problems.append(f"mean {health['mean'] / 1000:.0f}k over {COMPACT_MEAN_MAX // 1000}k")
    loop_below = COMPACTION_LOOP_CALLS_MIN * (LOOP_RUN - 1)
    if run is not None and run < loop_below:
        problems.append(f"compaction loop: {LOOP_RUN} compactions within {run} calls (min {loop_below}, "
                        f"{COMPACTION_LOOP_CALLS_MIN} per compaction)")
    if last and not last.get("ok"):
        problems.append(f"last hook {last['event']} failed ({last.get('detail', '')[:120]})")

    def _at(v):
        try:
            return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            return None

    for event, before, after in HOOK_EVENTS_PER_COMPACTION:
        missing = 0
        for t in health.get("compaction_times", []):
            at = _at(t)
            if at and not any(r.get("event") == event and r.get("ok") and (ra := _at(r.get("at")))
                              and at + timedelta(seconds=before) <= ra <= at + timedelta(seconds=after) for r in results):
                missing += 1
        if missing:
            problems.append(f"{missing} compaction(s) without {event} hook record")
    if problems:
        since = memory.mode_since(mode, directory)
        grace = since is not None and now - since < timedelta(hours=MODE_SWITCH_GRACE_H)
        note = f" (warn only for {MODE_SWITCH_GRACE_H} h after the switch to {mode}: the window holds legacy history)" if grace else ""
        return Check("compaction health", False, "; ".join(problems) + f" [{numbers}]" + note, required=not grace)
    return Check("compaction health", True, numbers)


def format_report(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        mark = "ok  " if c.ok else ("FAIL" if c.required else "warn")
        lines.append(f"[{mark}] {c.name}: {c.detail}")
    return "\n".join(lines)


def all_required_ok(checks: list[Check]) -> bool:
    return all(c.ok for c in checks if c.required)


def runner_checkout_check(home: Path | None = None, run=subprocess.run) -> Check:
    """Warn (never fail) when a CI runner checkout holds untracked files or extra worktrees: CI's clean step
    wipes them and a re-clone breaks worktrees (2026-12-09). Root: `home`, else $CIMCIME_RUNNER_HOME, else ~."""
    root = home or Path(os.environ.get("CIMCIME_RUNNER_HOME") or Path.home())
    repos = sorted({p for pat in ("actions-runner/*/_work/*/*", "actions-runner/actions-runner/_work/*/*")
                    for p in root.glob(pat) if (p / ".git").exists()})
    if not repos:
        return Check("runner checkout", True, "no runner checkout found", required=False)

    def git(repo: Path, *args: str) -> str:
        try:
            return run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30).stdout or ""
        except (OSError, subprocess.SubprocessError):
            return ""

    problems = []
    for repo in repos:
        untracked = [ln for ln in git(repo, "status", "--porcelain", "--ignored=no").splitlines() if ln.startswith("??")]
        trees = sum(1 for ln in git(repo, "worktree", "list", "--porcelain").splitlines() if ln.startswith("worktree "))
        if untracked:
            problems.append(f"{repo}: {len(untracked)} untracked path(s)")
        if trees > 1:
            problems.append(f"{repo}: {trees - 1} extra worktree(s)")
    if problems:
        return Check("runner checkout", False, "; ".join(problems) + ". CI wipes the runner checkout: keep work files "
                     "in a separate clone under ~/Projects/<project>/", required=False)
    return Check("runner checkout", True, f"{len(repos)} checkout(s) clean", required=False)
