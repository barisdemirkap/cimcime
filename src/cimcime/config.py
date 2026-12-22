"""Configuration: env vars override cimcime.toml, which overrides defaults.

Lookup order for the config file: $CIMCIME_CONFIG, ./cimcime.toml, <user config dir>/cimcime.toml.
"""
from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path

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


def _repo_from_git_remote() -> str | None:
    """Infer owner/name from the origin remote of the current checkout."""
    import re
    import subprocess

    try:
        url = subprocess.run(
            ["git", "remote", "get-url", "origin"],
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
