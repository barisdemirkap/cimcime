"""`cimcime ci-audit [--owner O] [--repo R ...]`: flag GitHub Actions jobs that do not run on the self-hosted
runner (postmortem 2026-12-08, incident 5; standing rule, decision 914). Read-only: `gh api` only.

For every non-archived, non-fork repo of the owner (default: the owner of the configured repo) that has `.github/workflows`, each workflow
file's `runs-on:` values are read. A job passes only when its `runs-on` names `self-hosted` and is not a
`${{ ... }}` expression (a matrix such as `${{ matrix.os }}` fell back to hosted machines and burned the
2,000 free minutes). Jobs that call a reusable workflow (`uses:`) have no `runs-on` and are not checked.
Workflows whose state is not `active` (e.g. `disabled_manually`) never run, so they are not violations; they are
listed under `skipped_disabled` so nothing is hidden. Exit 0 clean, 1 violations (listed), 3 `gh` failed. Nothing is changed.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from cimcime.ci_wait import Runner, run_cmd

RUNS_ON = re.compile(r"^(\s*)runs-on\s*:\s*(.*?)\s*(#.*)?$")


class GhError(RuntimeError):
    pass


def runs_on_values(text: str) -> list[tuple[int, str]]:
    """[(line number, runs-on value as one string)] for every `runs-on:` in a workflow file."""
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    for n, line in enumerate(lines):
        m = RUNS_ON.match(line)
        if not m:
            continue
        indent, value = len(m.group(1)), m.group(2)
        if not value:  # block form: following lines indented deeper
            parts = []
            for nxt in lines[n + 1:]:
                if not nxt.strip() or nxt.lstrip().startswith("#"):
                    continue
                if len(nxt) - len(nxt.lstrip()) <= indent:
                    break
                parts.append(nxt.strip())
            value = " ".join(parts)
        out.append((n + 1, value))
    return out


def is_self_hosted(value: str) -> bool:
    return "self-hosted" in value.lower() and "${{" not in value


def audit_workflow(repo: str, path: str, text: str) -> list[dict]:
    return [{"repo": repo, "file": path, "line": n, "runs_on": v or "(empty)"}
            for n, v in runs_on_values(text) if not is_self_hosted(v)]


def _gh(runner: Runner, args: list[str]) -> tuple[int, str]:
    rc, out, err = runner(["gh", "api", *args])
    if rc == 127:
        raise GhError("gh is not installed")
    return rc, out if rc == 0 else err


def default_owner() -> str:
    from cimcime.config import repo_owner

    owner = repo_owner()
    if not owner:
        raise GhError("no GitHub owner configured: run `cimcime init owner/name`, or pass --owner or --repo")
    return owner


def list_repos(owner: str, runner: Runner, forks: bool = False) -> list[str]:
    sel = '.[] | select(.archived | not)' + ('' if forks else ' | select(.fork | not)') + ' | .full_name'
    rc, out = _gh(runner, ["--paginate", "user/repos?affiliation=owner&per_page=100", "-q", sel])
    if rc != 0:
        raise GhError(f"listing repos failed: {out.strip()[:150]}")
    prefix = owner.lower() + "/"
    return sorted(r for r in out.split() if r.lower().startswith(prefix))


def workflow_states(repo: str, runner: Runner) -> dict[str, str]:
    """{workflow path: state} from the Actions API; a path missing from it is treated as active."""
    rc, out = _gh(runner, ["--paginate", f"repos/{repo}/actions/workflows?per_page=100", "-q",
                           r'.workflows[] | "\(.path) \(.state)"'])
    if rc != 0:
        raise GhError(f"{repo}: listing workflow states failed: {out.strip()[:150]}")
    states = {}
    for line in out.splitlines():
        path, _, state = line.strip().rpartition(" ")
        if path:
            states[path] = state
    return states


def audit(repos: list[str], runner: Runner = run_cmd) -> dict:
    violations: list[dict] = []
    skipped: list[dict] = []
    checked = 0
    for repo in repos:
        rc, out = _gh(runner, [f"repos/{repo}/contents/.github/workflows", "-q", '.[] | select(.type=="file") | .path'])
        if rc != 0:
            if "404" in out or "Not Found" in out:
                continue  # no workflows
            raise GhError(f"{repo}: listing workflows failed: {out.strip()[:150]}")
        states = workflow_states(repo, runner)
        for path in (p for p in out.split() if p.endswith((".yml", ".yaml"))):
            rc, text = _gh(runner, [f"repos/{repo}/contents/{path}", "-H", "Accept: application/vnd.github.raw"])
            if rc != 0:
                raise GhError(f"{repo}/{path}: read failed: {text.strip()[:150]}")
            if states.get(path, "active") != "active":
                skipped.append({"repo": repo, "file": path, "state": states[path]})
                continue
            checked += 1
            violations += audit_workflow(repo, path, text)
    return {"ok": not violations, "repos": len(repos), "workflows_checked": checked, "violations": violations,
            "skipped_disabled": skipped}


def run(argv: list[str], runner: Runner = run_cmd) -> int:
    p = argparse.ArgumentParser(prog="cimcime ci-audit",
                                description="flag GitHub Actions jobs not on the self-hosted runner (read-only)")
    p.add_argument("--owner", help="default: the owner of the configured repo")
    p.add_argument("--include-forks", action="store_true", help="also audit forks (skipped by default: Actions are off on forks)")
    p.add_argument("--repo", action="append", help="owner/name; repeatable (default: every repo of --owner)")
    a = p.parse_args(argv)
    try:
        out = audit(a.repo or list_repos(a.owner or default_owner(), runner, a.include_forks), runner)
    except GhError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 3
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
