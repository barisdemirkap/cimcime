"""Always-on service installers: launchd (macOS), systemd --user (Linux), Task Scheduler (Windows).

One entry point, `cimcime service install|uninstall|status|restart`, installs two units:
  * the channel service: keeps a persistent `claude --agent cimcime --channels ...` session alive
  * the watchdog: runs `cimcime watchdog` every few minutes (see cimcime.watchdog)
  * the continuity driver: runs `cimcime continuity` every 5 minutes (see cimcime.continuity, ADR-0018)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from cimcime.config import data_dir

CHANNEL_LABEL = "com.cimcime.telegram-channel"
WATCHDOG_LABEL = "com.cimcime.watchdog"
CONTINUITY_LABEL = "com.cimcime.continuity"
SYSTEMD_CHANNEL = "cimcime-channel"
SYSTEMD_WATCHDOG = "cimcime-watchdog"
SYSTEMD_CONTINUITY = "cimcime-continuity"
WIN_CHANNEL = "CimcimeChannel"
WIN_WATCHDOG = "CimcimeWatchdog"
WIN_CONTINUITY = "CimcimeContinuity"

CHANNEL_PROMPT = (
    'Messages arriving as <channel source="telegram"> are from the user on Telegram, who cannot '
    "see this terminal. ALWAYS answer them by calling the telegram reply tool with the chat_id "
    "from the tag; plain text output is never delivered."
)
# A headless session takes no turn until something prompts it, so every start (boot, deploy,
# continuity nudge, watchdog restart) passes this as the initial prompt. Without it a restarted
# session sat idle until the owner wrote (2026-12-04: 25 nudges, zero self-started sessions).
# No single quotes: scripts/com.cimcime.telegram-channel.plist single-quotes the same text.
# One `session-start` call replaces four startup round trips (token audit 2026-12-07, item 6). The step
# names stay in the text: doctor's handoff check and the tests look for them, in this order.
STARTUP_PROMPT = (
    "Session start. Run your startup protocol now: one call to cimcime session-start (unanswered-messages "
    "first, then handoff --latest, then open-decisions --compact, then queue next, which claims the item), "
    "then keep working through the queue. Verify state with a live check before you report it."
)
CHANNEL_SETTINGS = '{"enabledPlugins":{"telegram@claude-plugins-official":true}}'


class ServiceError(RuntimeError):
    pass


# The main session runs on Opus (owner m2334, m2338). CIMCIME_CLAUDE_MODEL overrides it at install time.
DEFAULT_MODEL = "opus"


TELEGRAM_PLUGIN = "telegram@claude-plugins-official"
AUTOCOMPACT_MIN = 100_000  # `claude --autocompact` refuses less (2.1.332 help)
# Memory plan section 9, mode "compact": the drill and step 1 render these; legacy renders none of it.
DRILL_LABEL = "com.cimcime.drill-channel"
DRILL_MODEL = "haiku"
DRILL_PROMPT = "Drill session. Reply with the single word ready and do nothing else."


@dataclass(frozen=True)
class Spec:
    workdir: Path
    claude: str
    cimcime: str  # absolute path of the cimcime executable
    path_env: str
    logs: Path
    model: str = ""  # `--model` alias; default_spec() fills DEFAULT_MODEL. Empty = Claude Code default
    memory_mode: str = "legacy"  # [memory] mode; only "compact"/"budget" change the render
    hard_tokens: int = 0  # [memory] hard_tokens, passed as --autocompact outside legacy
    label: str = CHANNEL_LABEL
    channels: bool = True  # False only for the drill unit: no --channels, Telegram plugin off
    startup_prompt: str = STARTUP_PROMPT
    env: tuple = ()  # extra (name, value) environment pairs, drill unit only

    def settings(self) -> str:
        if self.memory_mode == "legacy" and self.channels:
            return CHANNEL_SETTINGS  # byte-identical to the render before memory modes
        data: dict = {"enabledPlugins": {TELEGRAM_PLUGIN: self.channels}}
        if self.memory_mode != "legacy":
            hook = lambda sub: [{"type": "command", "command": f"{self.cimcime} {sub}"}]  # noqa: E731
            data["hooks"] = {
                "PreCompact": [{"hooks": hook("memory-snapshot --hook")}],
                "PostCompact": [{"hooks": hook("memory-compact --hook")}],
                "SessionStart": [{"matcher": "compact", "hooks": hook("handoff --latest --hook")}],
            }
        return json.dumps(data, separators=(",", ":"))

    def claude_args(self) -> list[str]:
        args = [self.claude, "--agent", "cimcime", "--settings", self.settings()]
        if self.channels:
            args += ["--channels", f"plugin:{TELEGRAM_PLUGIN}"]
        args += ["--append-system-prompt", CHANNEL_PROMPT]
        if self.model:
            args += ["--model", self.model]
        if self.memory_mode != "legacy":
            if self.hard_tokens < AUTOCOMPACT_MIN:
                raise ServiceError(f"[memory] mode = {self.memory_mode!r} needs [memory] hard_tokens >= "
                                   f"{AUTOCOMPACT_MIN} (got {self.hard_tokens})")
            args += ["--autocompact", str(self.hard_tokens)]
        return args + [self.startup_prompt]  # positional prompt last, after every flag value


def memory_settings() -> tuple[str, int]:
    """([memory] mode, [memory] hard_tokens) from cimcime.toml; legacy and 0 when absent."""
    from cimcime.config import load_config, memory_mode

    try:
        cfg = load_config()
    except (OSError, ValueError):
        return memory_mode()[0], 0
    mode = memory_mode(cfg)[0]
    try:
        section = cfg.get("memory") or {}
        hard = int(section.get("hard_tokens") or 0) if isinstance(section, dict) else 0
    except (OSError, ValueError, TypeError):
        hard = 0
    return mode, hard


MEMORY_FLAGS_UNSAFE = "'\t\n#&\\<>"


def channel_memory_flags(cimcime: str, mode: str | None = None, hard_tokens: int | None = None) -> tuple[str, str]:
    """(settings JSON, extra argument text) for the live channel plist that scripts/install_telegram_launchd.sh
    renders from scripts/com.cimcime.telegram-channel.plist (the unit deploy.yml reinstalls). Memory plan
    section 9, step 1: in legacy this is CHANNEL_SETTINGS and "", so the rendered plist is byte-identical to
    the one before memory modes; in compact the settings carry the three compaction hooks and the extra text
    is "--autocompact <hard_tokens>". Raises ServiceError on a hard_tokens claude refuses, so the installer
    stops before it touches the installed unit."""
    if mode is None:
        mode, hard = memory_settings()
        hard_tokens = hard if hard_tokens is None else hard_tokens
    spec = Spec(Path("."), "claude", cimcime, "", Path("."), memory_mode=mode, hard_tokens=hard_tokens or 0)
    args = spec.claude_args()  # validates hard_tokens outside legacy
    settings = spec.settings()
    # The installer pastes this with sed (delimiter #) into XML, inside a single-quoted shell word.
    if any(c in settings for c in MEMORY_FLAGS_UNSAFE):
        raise ServiceError(f"cimcime path {cimcime!r} has one of {MEMORY_FLAGS_UNSAFE!r}; it cannot go into the "
                           "channel plist's --settings argument")
    extra = f"--autocompact {args[args.index('--autocompact') + 1]}" if "--autocompact" in args else ""
    return settings, extra


def _sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def channel_shell_command(spec: Spec, system: str) -> str:
    """claude drops to non-interactive print mode when stdout is not a TTY, so wrap it in a pty
    (script(1)) and feed it a never-ending stdin so it does not see EOF and exit."""
    inner = " ".join(_sh_quote(a) for a in spec.claude_args())
    if system == "darwin":
        return f"tail -f /dev/null | /usr/bin/script -q /dev/null {inner}"
    return f"tail -f /dev/null | script -qfec {_sh_quote(inner)} /dev/null"


def render_launchd_channel(spec: Spec) -> str:
    cmd = escape(channel_shell_command(spec, "darwin"))
    extra = "".join(f"<key>{escape(k)}</key><string>{escape(str(v))}</string>" for k, v in spec.env)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{escape(spec.label)}</string>
  <key>ProgramArguments</key>
  <array><string>/bin/sh</string><string>-c</string><string>{cmd}</string></array>
  <key>WorkingDirectory</key><string>{escape(str(spec.workdir))}</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{escape(spec.path_env)}</string>{extra}</dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{escape(str(spec.logs / "channel.out"))}</string>
  <key>StandardErrorPath</key><string>{escape(str(spec.logs / "channel.err"))}</string>
</dict>
</plist>
"""


def render_launchd_watchdog(spec: Spec) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{WATCHDOG_LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>{escape(spec.cimcime)}</string><string>watchdog</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{escape(spec.path_env)}</string></dict>
  <key>StartInterval</key><integer>60</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key><string>{escape(str(spec.logs / "watchdog.err"))}</string>
</dict>
</plist>
"""


def render_launchd_continuity(spec: Spec) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{CONTINUITY_LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>{escape(spec.cimcime)}</string><string>continuity</string></array>
  <key>WorkingDirectory</key><string>{escape(str(spec.workdir))}</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{escape(spec.path_env)}</string></dict>
  <key>StartInterval</key><integer>300</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key><string>{escape(str(spec.logs / "continuity.err"))}</string>
</dict>
</plist>
"""


def render_systemd_continuity_service(spec: Spec) -> str:
    return f"""[Unit]
Description=Cimcime continuity driver (one pass)

[Service]
Type=oneshot
WorkingDirectory={spec.workdir}
Environment=PATH={spec.path_env}
ExecStart={spec.cimcime} continuity
"""


def render_systemd_continuity_timer() -> str:
    return """[Unit]
Description=Run the Cimcime continuity driver every 5 minutes

[Timer]
OnBootSec=5min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
"""


def continuity_installed() -> bool:
    """Is the continuity driver job registered with the service manager?"""
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "LaunchAgents" / f"{CONTINUITY_LABEL}.plist").is_file()
    if sys.platform.startswith("linux"):
        unit_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
        return (unit_dir / f"{SYSTEMD_CONTINUITY}.timer").is_file()
    if sys.platform == "win32":
        return _run(["schtasks", "/Query", "/TN", WIN_CONTINUITY], check=False).returncode == 0
    return False


def render_systemd_channel(spec: Spec) -> str:
    cmd = channel_shell_command(spec, "linux").replace("%", "%%")
    return f"""[Unit]
Description=Cimcime Telegram channel session
After=network-online.target

[Service]
WorkingDirectory={spec.workdir}
Environment=PATH={spec.path_env}
ExecStart=/bin/sh -c {_sh_quote(cmd)}
Restart=always
RestartSec=10
StandardOutput=append:{spec.logs / "channel.out"}
StandardError=append:{spec.logs / "channel.err"}

[Install]
WantedBy=default.target
"""


def render_systemd_watchdog_service(spec: Spec) -> str:
    return f"""[Unit]
Description=Cimcime watchdog (one check)

[Service]
Type=oneshot
Environment=PATH={spec.path_env}
ExecStart={spec.cimcime} watchdog
"""


def render_systemd_watchdog_timer() -> str:
    return """[Unit]
Description=Run the Cimcime watchdog every minute

[Timer]
OnBootSec=2min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
"""


def windows_channel_cmd(spec: Spec) -> str:
    """Task Scheduler action (experimental: Claude Code must be able to run on a ConPTY)."""
    args = " ".join(f'"{a}"' if " " in a or "<" in a else a for a in spec.claude_args()[1:])
    return f'"{spec.claude}" {args}'


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise ServiceError(f"{' '.join(cmd)} failed: {(res.stderr or res.stdout).strip()}")
    return res


def build_spec() -> Spec:
    claude = shutil.which("claude")
    if not claude:
        raise ServiceError("'claude' not found on PATH. Install Claude Code first (run `cimcime doctor`).")
    cim = shutil.which("cimcime") or str(Path(sys.argv[0]).resolve())
    dirs = [str(Path(p).parent) for p in (claude, cim, shutil.which("bun") or str(Path.home() / ".bun/bin/bun"))]
    base = os.environ.get("PATH", os.defpath)
    path_env = os.pathsep.join(dict.fromkeys(dirs + base.split(os.pathsep)))
    logs = data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    mode, hard = memory_settings()
    return Spec(Path.cwd(), claude, cim, path_env, logs, os.environ.get("CIMCIME_CLAUDE_MODEL", "").strip() or DEFAULT_MODEL,
                memory_mode=mode, hard_tokens=hard)


def install(spec: Spec | None = None) -> list[str]:
    spec = spec or build_spec()
    done: list[str] = []
    if sys.platform == "darwin":
        agents = Path.home() / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        for label, text in ((CHANNEL_LABEL, render_launchd_channel(spec)), (WATCHDOG_LABEL, render_launchd_watchdog(spec)),
                            (CONTINUITY_LABEL, render_launchd_continuity(spec))):
            p = agents / f"{label}.plist"
            p.write_text(text, encoding="utf-8")
            _run(["launchctl", "unload", str(p)], check=False)
            _run(["launchctl", "load", str(p)])
            done.append(str(p))
    elif sys.platform.startswith("linux"):
        unit_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        files = {
            f"{SYSTEMD_CHANNEL}.service": render_systemd_channel(spec),
            f"{SYSTEMD_WATCHDOG}.service": render_systemd_watchdog_service(spec),
            f"{SYSTEMD_WATCHDOG}.timer": render_systemd_watchdog_timer(),
            f"{SYSTEMD_CONTINUITY}.service": render_systemd_continuity_service(spec),
            f"{SYSTEMD_CONTINUITY}.timer": render_systemd_continuity_timer(),
        }
        for name, text in files.items():
            (unit_dir / name).write_text(text, encoding="utf-8")
            done.append(str(unit_dir / name))
        _run(["systemctl", "--user", "daemon-reload"])
        _run(["systemctl", "--user", "enable", "--now", f"{SYSTEMD_CHANNEL}.service", f"{SYSTEMD_WATCHDOG}.timer", f"{SYSTEMD_CONTINUITY}.timer"])
        _run(["loginctl", "enable-linger", os.environ.get("USER") or ""], check=False)   # a headless VM: keep the user service alive after logout
    elif sys.platform == "win32":
        _run(["schtasks", "/Create", "/F", "/TN", WIN_CHANNEL, "/SC", "ONLOGON", "/TR", windows_channel_cmd(spec)])
        _run(["schtasks", "/Create", "/F", "/TN", WIN_WATCHDOG, "/SC", "MINUTE", "/MO", "5", "/TR", f'"{spec.cimcime}" watchdog'])
        _run(["schtasks", "/Create", "/F", "/TN", WIN_CONTINUITY, "/SC", "MINUTE", "/MO", "5", "/TR", f'"{spec.cimcime}" continuity'])
        _run(["schtasks", "/Run", "/TN", WIN_CHANNEL], check=False)
        done += [WIN_CHANNEL, WIN_WATCHDOG, WIN_CONTINUITY]
    else:
        raise ServiceError(f"unsupported platform: {sys.platform}")
    return done


def uninstall() -> None:
    if sys.platform == "darwin":
        for label in (CHANNEL_LABEL, WATCHDOG_LABEL, CONTINUITY_LABEL):
            p = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
            _run(["launchctl", "unload", str(p)], check=False)
            p.unlink(missing_ok=True)
    elif sys.platform.startswith("linux"):
        _run(["systemctl", "--user", "disable", "--now", f"{SYSTEMD_CHANNEL}.service", f"{SYSTEMD_WATCHDOG}.timer", f"{SYSTEMD_CONTINUITY}.timer"], check=False)
        unit_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
        for n in (f"{SYSTEMD_CHANNEL}.service", f"{SYSTEMD_WATCHDOG}.service", f"{SYSTEMD_WATCHDOG}.timer",
                  f"{SYSTEMD_CONTINUITY}.service", f"{SYSTEMD_CONTINUITY}.timer"):
            (unit_dir / n).unlink(missing_ok=True)
        _run(["systemctl", "--user", "daemon-reload"], check=False)
    elif sys.platform == "win32":
        for t in (WIN_CHANNEL, WIN_WATCHDOG, WIN_CONTINUITY):
            _run(["schtasks", "/Delete", "/F", "/TN", t], check=False)


def is_running() -> bool:
    if sys.platform == "darwin":
        out = _run(["launchctl", "list", CHANNEL_LABEL], check=False)
        return out.returncode == 0 and '"PID"' in out.stdout
    if sys.platform.startswith("linux"):
        return _run(["systemctl", "--user", "is-active", "--quiet", f"{SYSTEMD_CHANNEL}.service"], check=False).returncode == 0
    if sys.platform == "win32":
        out = _run(["schtasks", "/Query", "/TN", WIN_CHANNEL, "/FO", "LIST"], check=False)
        return "Running" in out.stdout
    return False


def restart() -> bool:
    if sys.platform == "darwin":
        return _run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{CHANNEL_LABEL}"], check=False).returncode == 0
    if sys.platform.startswith("linux"):
        return _run(["systemctl", "--user", "restart", f"{SYSTEMD_CHANNEL}.service"], check=False).returncode == 0
    if sys.platform == "win32":
        _run(["schtasks", "/End", "/TN", WIN_CHANNEL], check=False)
        return _run(["schtasks", "/Run", "/TN", WIN_CHANNEL], check=False).returncode == 0
    return False


# --- non-live drill unit (memory plan section 9, spike S6) --------------------------------------------

LIVE_LABELS = (CHANNEL_LABEL, WATCHDOG_LABEL, CONTINUITY_LABEL)


def drill_spec(base: Spec, root: Path, memory_mode: str = "legacy", hard_tokens: int = 0) -> Spec:
    """The channel unit as a drill: its own label, scratch state/config/workdir/logs under `root`, no
    `--channels` and the Telegram plugin off, the cheapest model, a one-line startup prompt."""
    return Spec(root / "work", base.claude, base.cimcime, base.path_env, root / "logs", DRILL_MODEL,
                memory_mode=memory_mode, hard_tokens=hard_tokens, label=DRILL_LABEL, channels=False,
                startup_prompt=DRILL_PROMPT,
                env=(("CIMCIME_STATE_DIR", str(root / "state")), ("CIMCIME_CONFIG", str(root / "cimcime.toml")),
                     ("CIMCIME_MESSAGE_LOG", str(root / "state" / "messages.db"))))


def _agents_dir(agents_dir: Path | None) -> Path:
    return agents_dir if agents_dir is not None else Path.home() / "Library" / "LaunchAgents"


def install_drill(spec: Spec, agents_dir: Path | None = None, run=None) -> Path:
    """Write and load the drill plist (macOS only). Refuses any spec whose label is a live one."""
    run = run or _run
    if spec.label in LIVE_LABELS or spec.label != DRILL_LABEL or spec.channels:
        raise ServiceError(f"drill install refused: label {spec.label!r} / channels={spec.channels} is not the drill unit")
    agents = _agents_dir(agents_dir)
    agents.mkdir(parents=True, exist_ok=True)
    spec.logs.mkdir(parents=True, exist_ok=True)
    spec.workdir.mkdir(parents=True, exist_ok=True)
    p = agents / f"{DRILL_LABEL}.plist"
    p.write_text(render_launchd_channel(spec), encoding="utf-8")
    run(["launchctl", "unload", str(p)], check=False)
    run(["launchctl", "load", str(p)])
    return p


def uninstall_drill(agents_dir: Path | None = None, run=None) -> None:
    run = run or _run
    p = _agents_dir(agents_dir) / f"{DRILL_LABEL}.plist"
    run(["launchctl", "unload", str(p)], check=False)
    p.unlink(missing_ok=True)


def restart_drill(run=None) -> bool:
    run = run or _run
    return run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{DRILL_LABEL}"], check=False).returncode == 0
