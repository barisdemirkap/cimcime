"""In-flight work scan for the handoff brief (postmortem 2026-12-08, incident 6).

Lists git clones and worktrees under a projects root (default ~/Projects, depth 2) that hold uncommitted
changes or commits that exist on no remote, so a fresh session sees work a restart would otherwise hide.
Read-only (`git status`, `git rev-list`), no network, no model. A repo that cannot be read is listed as such,
never skipped silently.
"""
from __future__ import annotations

import os
from pathlib import Path

from cimcime.ci_wait import Runner, run_cmd

DEFAULT_ROOT = Path.home() / "Projects"
MAX_ENTRIES = 25
SKIP_DIRS = {"node_modules", ".venv", "venv", "__pycache__", ".git"}


def configured_root() -> Path:
    """$CIMCIME_PROJECTS_ROOT, else `[handoff] projects_root` in cimcime.toml, else ~/Projects."""
    env = os.environ.get("CIMCIME_PROJECTS_ROOT")
    if env:
        return Path(env).expanduser()
    try:
        from cimcime.config import load_config

        section = load_config().get("handoff") or {}
        if isinstance(section, dict) and section.get("projects_root"):
            return Path(str(section["projects_root"])).expanduser()
    except Exception:  # noqa: BLE001 - a config problem must not break the brief
        pass
    return DEFAULT_ROOT


def find_repos(root: Path, depth: int = 2) -> list[Path]:
    """Directories holding a `.git` (directory for a clone, file for a worktree), up to `depth` levels."""
    found: list[Path] = []

    def walk(d: Path, left: int) -> None:
        try:
            children = sorted(c for c in d.iterdir() if c.is_dir() and c.name not in SKIP_DIRS)
        except OSError:
            return
        for c in children:
            if (c / ".git").exists():
                found.append(c)
            elif left > 1:
                walk(c, left - 1)

    if root.is_dir():
        walk(root, depth)
    return found


def inspect(repo: Path, runner: Runner = run_cmd) -> dict | None:
    """{path, branch, dirty, unpushed} when the repo has in-flight work, else None; {path, error} if unreadable."""
    rc, out, err = runner(["git", "status", "--porcelain"], cwd=str(repo))
    if rc != 0:
        return {"path": str(repo), "error": (err.strip().splitlines() or [f"exit {rc}"])[-1][:120]}
    dirty = len([ln for ln in out.splitlines() if ln.strip()])
    rc, branch, _ = runner(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(repo))
    branch = branch.strip() if rc == 0 else "?"
    # Commits on no remote-tracking ref: covers a branch with no upstream as well as one that is ahead.
    rc, cnt, _ = runner(["git", "rev-list", "--count", "HEAD", "--not", "--remotes"], cwd=str(repo))
    unpushed = int(cnt.strip()) if rc == 0 and cnt.strip().isdigit() else 0
    if not dirty and not unpushed:
        return None
    return {"path": str(repo), "branch": branch, "dirty": dirty, "unpushed": unpushed}


def scan(root: Path | None = None, runner: Runner = run_cmd) -> list[str]:
    """One inert line per repo with uncommitted or unpushed work (capped); [] when everything is clean."""
    root = configured_root() if root is None else root
    lines: list[str] = []
    for repo in find_repos(root):
        r = inspect(repo, runner)
        if r is None:
            continue
        if "error" in r:
            lines.append(f"{r['path']}: unreadable ({r['error']})")
        else:
            lines.append(f"{r['path']} [{r['branch']}]: {r['dirty']} uncommitted file(s), "
                         f"{r['unpushed']} commit(s) on no remote")
    if len(lines) > MAX_ENTRIES:
        lines = lines[:MAX_ENTRIES] + [f"... and {len(lines) - MAX_ENTRIES} more"]
    return lines
