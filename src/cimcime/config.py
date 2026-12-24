"""Configuration: env vars override cimcime.toml, which overrides defaults.

Lookup order for the config file: $CIMCIME_CONFIG, ./cimcime.toml, <user config dir>/cimcime.toml.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # only the approval hook gets here: it runs on the system's python3 (3.9 on a Mac)
    tomllib = None  # type: ignore[assignment]

REPO_ENV_VAR = "CIMCIME_REPO"


class ConfigError(RuntimeError):
    pass


def user_config_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "cimcime"


def config_paths() -> list[Path]:
    paths = []
    if os.environ.get("CIMCIME_CONFIG"):
        paths.append(Path(os.environ["CIMCIME_CONFIG"]))
    paths += [Path("cimcime.toml"), user_config_dir() / "cimcime.toml"]
    return paths


def load_config() -> dict:
    for path in config_paths():
        if path.is_file():
            return tomllib.loads(path.read_text(encoding="utf-8"))
    return {}


FABLE_ENV_VAR = "CIMCIME_FABLE"


def fable_setting() -> tuple[bool, str | None]:
    """(enabled, warning). `[models] fable = true|false` in cimcime.toml, env CIMCIME_FABLE (on/off, true/false,
    1/0) overrides. Absent is on (the behaviour before the switch); an unreadable value is OFF with a warning,
    because the switch exists to save tokens (owner m3198)."""
    raw: object = os.environ.get(FABLE_ENV_VAR)
    source = FABLE_ENV_VAR
    if raw is None:
        try:
            models = load_config().get("models") or {}
        except (OSError, ValueError) as exc:
            return False, f"config unreadable ({type(exc).__name__}): fable off"
        raw = models.get("fable") if isinstance(models, dict) else None
        source = "[models] fable"
        if raw is None:
            return True, None
    if isinstance(raw, bool):
        return raw, None
    text = str(raw).strip().lower()
    if text in ("1", "true", "on", "yes"):
        return True, None
    if text in ("0", "false", "off", "no"):
        return False, None
    return False, f"{source} = {raw!r} is not on/off: fable off"


MEMORY_MODES = ("legacy", "compact", "budget")
MEMORY_MODE_ENV_VAR = "CIMCIME_MEMORY_MODE"


def memory_mode(config: dict | None = None) -> tuple[str, str | None]:
    """(mode, warning). `[memory] mode` in cimcime.toml (memory plan section 9), env CIMCIME_MEMORY_MODE
    overrides. Absent or unreadable is "legacy", the behaviour of today: nothing in phase 0 acts on it
    except the checks in `doctor`. Pass an already loaded `config` to avoid reading the file again."""
    raw: object = os.environ.get(MEMORY_MODE_ENV_VAR)
    source = MEMORY_MODE_ENV_VAR
    if raw is None:
        try:
            section = (config if config is not None else load_config()).get("memory") or {}
        except (OSError, ValueError) as exc:
            return "legacy", f"config unreadable ({type(exc).__name__}): memory mode legacy"
        raw = section.get("mode") if isinstance(section, dict) else None
        source = "[memory] mode"
        if raw is None:
            return "legacy", None
    text = str(raw).strip().lower()
    if text in MEMORY_MODES:
        return text, None
    return "legacy", f"{source} = {raw!r} is not one of {', '.join(MEMORY_MODES)}: memory mode legacy"


PROFILE_ENV_VAR = "CIMCIME_PROFILE"


def profile_state_path() -> Path:
    """Written by `cimcime profile set`."""
    return data_dir() / "profile.json"


def active_profile(config: dict | None = None) -> tuple[str, str, str | None]:
    """(name, source, warning). Highest first: env CIMCIME_PROFILE ("env"), <data_dir>/profile.json ("state"),
    `[profile] default` in cimcime.toml ("toml"), else balanced ("default"). An unknown name or an unreadable
    file or config is balanced with a warning, never max."""
    from cimcime.model_selector import DEFAULT_PROFILE, PROFILES

    raw: object = os.environ.get(PROFILE_ENV_VAR) or None
    source, label = "env", PROFILE_ENV_VAR
    if raw is None:
        path = profile_state_path()
        source, label = "state", str(path)
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                raw = data.get("name") if isinstance(data, dict) else None
            except (OSError, ValueError) as exc:
                return DEFAULT_PROFILE, source, f"{label} unreadable ({type(exc).__name__}): profile {DEFAULT_PROFILE}"
            if raw is None:
                return DEFAULT_PROFILE, source, f"{label} has no profile name: profile {DEFAULT_PROFILE}"
    if raw is None:
        source, label = "toml", "[profile] default"
        try:
            section = (config if config is not None else load_config()).get("profile") or {}
        except (OSError, ValueError) as exc:
            return DEFAULT_PROFILE, source, f"config unreadable ({type(exc).__name__}): profile {DEFAULT_PROFILE}"
        raw = section.get("default") if isinstance(section, dict) else None
        if raw is None:
            return DEFAULT_PROFILE, "default", None
    text = str(raw).strip().lower()
    if text in PROFILES:
        return text, source, None
    return DEFAULT_PROFILE, source, f"{label} = {raw!r} is not one of {', '.join(PROFILES)}: profile {DEFAULT_PROFILE}"


def _repo_from_git_remote(checkout: Path | None = None) -> str | None:
    """Infer owner/name from the origin remote of the current checkout, or of `checkout`."""
    import re
    import subprocess

    try:
        url = subprocess.run(
            ["git", *(["-C", str(checkout)] if checkout else []), "remote", "get-url", "origin"],
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else None


def get_repo() -> str:
    repo = os.environ.get(REPO_ENV_VAR) or load_config().get("repo") or _repo_from_git_remote()
    if not repo:
        raise ConfigError(
            f"No GitHub repo configured. Set ${REPO_ENV_VAR}=owner/name or add "
            'repo = "owner/name" to cimcime.toml.'
        )
    return repo


def owner_of(repo: object) -> str | None:
    """The GitHub account in `owner/name`, lower case; None when that is not what `repo` is."""
    import re

    m = re.fullmatch(r"([A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?)/[A-Za-z0-9._-]+", repo) if isinstance(repo, str) else None
    return m.group(1).lower() if m else None


def repo_owner() -> str | None:
    """The account that owns the configured repo; None when nothing usable is configured."""
    try:
        return owner_of(get_repo())
    except (ConfigError, OSError, ValueError):
        return None


def _plain_repo(text: str) -> str | None:
    """`repo` of a cimcime.toml without a TOML parser: "" (nobody's) when the line is not a plain string."""
    import re

    top = re.split(r"(?m)^\s*\[", text, maxsplit=1)[0]
    line = re.search(r"(?m)^\s*[\"']?repo[\"']?\s*=(.*)$", top)
    value = re.fullmatch(r"""\s*(["'])([^"'\\]*)\1\s*(#.*)?""", line.group(1)) if line else None
    return None if line is None else value.group(2) if value else ""


def guard_repo(checkout: Path) -> object:
    """The repo that tells the approval hook whose GitHub account is routine: $CIMCIME_REPO, else the user's own
    config file, else the origin of `checkout`, the one the hook runs from. Unlike get_repo it ignores the
    current folder, which may be somebody else's project. A config file that cannot be read raises."""
    if os.environ.get(REPO_ENV_VAR):
        return os.environ[REPO_ENV_VAR]
    named = os.environ.get("CIMCIME_CONFIG")
    for path in ([Path(named)] if named else []) + [user_config_dir() / "cimcime.toml"]:
        if path.exists():
            text = path.read_text(encoding="utf-8")
            repo = tomllib.loads(text).get("repo") if tomllib else _plain_repo(text)
            if repo is not None:
                return repo
            break  # as load_config: the first file is the config
    return _repo_from_git_remote(checkout) if (checkout / ".git").exists() else None


LANGUAGE_ENV_VAR = "CIMCIME_OWNER_LANGUAGE"
TIMEZONE_ENV_VAR = "CIMCIME_OWNER_TIMEZONE"
FIRST_INSTALL = "barisdemirkap"  # this account's install is older than the [owner] settings


def _owner_setting(key: str, env: str, first_install: str, new: str) -> tuple[object, str, str | None]:
    """(value, where it came from, warning). `[owner]` in cimcime.toml, `env` overrides. Absent is `new`, except
    on the first install, which keeps what used to be fixed in the code: its config file names no repo, or one of
    that account. `cimcime init` always writes the settings."""
    if os.environ.get(env):
        return os.environ[env], env, None
    try:
        cfg = load_config()
    except (OSError, ValueError) as exc:
        return new, "", f"config unreadable ({type(exc).__name__}): owner {key} {new}"
    section = cfg.get("owner", {})
    if not isinstance(section, dict):
        return new, "", f"config: [owner] is not a section: owner {key} {new}"
    if section.get(key) is not None:
        return section[key], f"[owner] {key}", None
    repo = os.environ.get(REPO_ENV_VAR) or cfg.get("repo")
    first = bool(cfg) and (repo is None or owner_of(repo) == FIRST_INSTALL)
    return (first_install if first else new), "", None


def owner_language() -> tuple[str, str | None]:
    """(code, warning): the language the owner reads and speaks, e.g. "tr", "en"; "auto" is the one he writes in."""
    import re

    raw, source, warning = _owner_setting("language", LANGUAGE_ENV_VAR, "tr", "auto")
    text = str(raw).strip().lower()
    if text == "auto" or re.fullmatch(r"[a-z]{2,3}", text):
        return text, warning
    return "auto", f"{source} = {raw!r} is not a language code such as en, or auto: language auto"


def owner_timezone() -> tuple[tzinfo | None, str, str | None]:
    """(zone, name, warning): the zone of every clock time the owner reads. None is the computer's own zone."""
    import zoneinfo

    raw, source, warning = _owner_setting("timezone", TIMEZONE_ENV_VAR, "Europe/Istanbul", "local")
    text = str(raw).strip()
    if text.lower() == "local":
        return None, "local", warning
    if text.upper() == "UTC":
        return timezone.utc, "UTC", warning
    try:
        return zoneinfo.ZoneInfo(text), text, warning
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        if text == "Europe/Istanbul":  # UTC+3 all year since 2016; Windows has no tz database
            return timezone(timedelta(hours=3), "TR"), text, warning
        return None, "local", (f"{source} = {raw!r} is not a time zone this computer knows: using its own. "
                               'Write a name such as "Europe/Berlin", or "local"')


def owner_settings() -> dict:
    """What the agent needs to write to the owner: language, time zone and the time there now."""
    language, language_warning = owner_language()
    zone, name, zone_warning = owner_timezone()
    now = datetime.now(timezone.utc).astimezone(zone)
    return {"language": language, "time_zone": name, "now": now.isoformat(timespec="minutes"),
            "warnings": [w for w in (language_warning, zone_warning) if w]}


def channel_log_dir() -> Path:
    """Where install_telegram_launchd.sh puts the channel session's terminal output: outside the checkout,
    so that no job can delete it (override with $CIMCIME_CHANNEL_LOG_DIR)."""
    override = os.environ.get("CIMCIME_CHANNEL_LOG_DIR")
    return Path(override) if override else Path.home() / "Library" / "Logs" / "cimcime"


def data_dir() -> Path:
    """Where logs and runtime state live (override with $CIMCIME_DATA_DIR)."""
    if os.environ.get("CIMCIME_DATA_DIR"):
        return Path(os.environ["CIMCIME_DATA_DIR"])
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "cimcime"
