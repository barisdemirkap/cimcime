"""`cimcime init`: write a starter cimcime.toml for the given GitHub repo."""
from __future__ import annotations

from pathlib import Path

from cimcime.config import owner_of, user_config_dir


def write_config(repo: str, *, local: bool = False, force: bool = False) -> Path:
    if owner_of(repo) is None:
        raise ValueError("repo must look like owner/name")
    if repo.startswith("YOU/"):  # copied from the docs as it stands
        raise ValueError("replace YOU with your GitHub user name (`gh auth status` shows it)")
    path = Path("cimcime.toml") if local else user_config_dir() / "cimcime.toml"
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists (use --force to overwrite)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'''repo = "{repo}"

[owner]
language = "auto"    # the language Cimcime writes to you: "en", "tr", "de", ... or "auto" (the one you write in)
timezone = "local"   # the time zone of clock times: "Europe/Berlin", ... or "local" (this computer's)
''', encoding="utf-8")
    return path
