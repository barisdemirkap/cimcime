"""`cimcime verify-work <path>... [--tests] [--live]`: a worker's result in one call (script audit 2026-12-08,
item 2). Read-only except `--tests`, which runs the project's suite in that worktree.

Per path: branch, HEAD, ahead/behind the base, dirty files, the last commits, whether the branch is pushed
and its PR state. `--tests` adds the suite's exit code and summary line; `--live` adds the live checkout's
branch, HEAD and dirty count (it must stay untouched by workers). Exit 1 when a path is not a git
repository or a test run failed.
"""
from __future__ import annotations

import argparse
import json
import shlex
from pathlib import Path

from cimcime.ci_wait import Runner, default_checkout, run_cmd

DEFAULT_TEST_CMD = "uv run pytest -q"
TEST_TIMEOUT_S = 1200
MAX_DIRTY = 20


def _git(path: Path, *args: str, runner: Runner = run_cmd) -> tuple[int, str]:
    rc, out, err = runner(["git", "-C", str(path), *args])
    return rc, (out if rc == 0 else err).strip()


def _dirty(path: Path, runner: Runner) -> list[str]:
    """`git status --porcelain` lines, the leading status column kept (' M x' is modified, not staged)."""
    rc, out, _ = runner(["git", "-C", str(path), "status", "--porcelain"])
    return [ln.rstrip() for ln in out.splitlines() if ln.strip()] if rc == 0 else []


def _base_ref(path: Path, base: str | None, runner: Runner) -> str | None:
    for ref in ([base] if base else ["origin/main", "main", "origin/master", "master"]):
        if _git(path, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", runner=runner)[0] == 0:
            return ref
    return None


def _summary_line(text: str) -> str:
    """pytest's last line ('412 passed in 9.1s'), else the last non-empty line."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if any(w in ln for w in (" passed", " failed", " error", "no tests ran")):
            return ln.strip("= ")[:200]
    return lines[-1][:200] if lines else ""


def _pr(path: Path, branch: str, runner: Runner) -> dict | None:
    rc, out, _ = runner(["gh", "pr", "view", branch, "--json", "number,state,url,headRefOid"], cwd=str(path))
    if rc != 0:
        return None
    try:
        d = json.loads(out)
    except ValueError:
        return None
    return {"number": d.get("number"), "state": d.get("state"), "url": d.get("url"), "head": d.get("headRefOid")}


def inspect(path: Path, base: str | None = None, tests: str | None = None, runner: Runner = run_cmd,
            commits: int = 3) -> dict:
    rc, top = _git(path, "rev-parse", "--show-toplevel", runner=runner)
    if rc != 0:
        return {"path": str(path), "error": f"not a git repository: {top[:160]}"}
    out: dict = {"path": str(path)}
    out["branch"] = _git(path, "rev-parse", "--abbrev-ref", "HEAD", runner=runner)[1]
    out["head"] = _git(path, "rev-parse", "HEAD", runner=runner)[1]
    ref = _base_ref(path, base, runner)
    if ref:
        rc, counts = _git(path, "rev-list", "--left-right", "--count", f"{ref}...HEAD", runner=runner)
        if rc == 0 and len(counts.split()) == 2:
            behind, ahead = (int(x) for x in counts.split())
            out["base"] = {"ref": ref, "ahead": ahead, "behind": behind}
    else:
        out["base"] = {"ref": base, "error": "base ref not found"}
    dirty = _dirty(path, runner)
    out["dirty"] = {"count": len(dirty), "files": dirty[:MAX_DIRTY]}
    out["commits"] = _git(path, "log", f"-{commits}", "--format=%h %s", runner=runner)[1].splitlines()
    rc, upstream = _git(path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", runner=runner)
    if rc == 0 and upstream:
        unpushed = _git(path, "rev-list", "--count", "@{u}..HEAD", runner=runner)[1]
        out["pushed"] = {"upstream": upstream, "unpushed": int(unpushed) if unpushed.isdigit() else None}
        out["pr"] = _pr(path, out["branch"], runner)
    else:
        out["pushed"] = None
    if tests:
        trc, tout, terr = runner(shlex.split(tests), cwd=str(path), timeout=TEST_TIMEOUT_S)
        out["tests"] = {"cmd": tests, "exit": trc, "summary": _summary_line(tout + "\n" + terr)}
    return out


def live_state(path: Path, runner: Runner = run_cmd) -> dict:
    rc, head = _git(path, "rev-parse", "HEAD", runner=runner)
    if rc != 0:
        return {"path": str(path), "error": head[:160]}
    dirty = _dirty(path, runner)
    return {"path": str(path), "branch": _git(path, "rev-parse", "--abbrev-ref", "HEAD", runner=runner)[1],
            "head": head, "dirty": len(dirty), "dirty_files": dirty[:MAX_DIRTY]}


def run(argv: list[str], runner: Runner = run_cmd) -> int:
    p = argparse.ArgumentParser(prog="cimcime verify-work", description="a worker's result in one call (read-only)")
    p.add_argument("paths", nargs="+", help="worktree(s) to inspect")
    p.add_argument("--base", default=None, help="base ref (default: origin/main, else main)")
    p.add_argument("--tests", action="store_true", help=f"run the test suite there ({DEFAULT_TEST_CMD})")
    p.add_argument("--test-cmd", default=DEFAULT_TEST_CMD, help="the command --tests runs")
    p.add_argument("--live", nargs="?", const="", default=None,
                   help="also show the live checkout (default path: [deploy] checkout, else this package's repo)")
    p.add_argument("--commits", type=int, default=3)
    a = p.parse_args(argv)
    results = [inspect(Path(x).expanduser(), a.base, a.test_cmd if a.tests else None, runner, a.commits)
               for x in a.paths]
    out: dict = {"work": results[0] if len(results) == 1 else results}
    if a.live is not None:
        out["live"] = live_state(Path(a.live).expanduser() if a.live else default_checkout(), runner)
    print(json.dumps(out, ensure_ascii=False))
    bad = any(r.get("error") or (r.get("tests") or {}).get("exit", 0) != 0 for r in results)
    return 1 if bad else 0
