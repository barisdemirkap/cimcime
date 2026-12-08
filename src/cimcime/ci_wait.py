"""`cimcime pr-wait` and `cimcime deploy-verify`: wait for CI and check a deploy in one call (script audit
2026-12-08, item 1). No model, read-only: they call `gh` and `git` and print one line of JSON.

* `pr-wait <owner/repo> <pr> [--timeout 900] [--interval 20]` polls the PR's checks until none is pending
  (or one failed, or the PR is closed/merged) and prints state, head sha and each check's conclusion.
  Exit 0 green, 1 red, 2 still pending at the timeout, 3 when `gh` itself failed.
* `deploy-verify [--repo owner/repo] [--pr N | --sha S] [--workflow deploy.yml] [--checkout PATH]` resolves
  the commit (a merged PR's merge commit, or main's head), waits for the deploy workflow run on that sha,
  and compares the live checkout's HEAD with it. Exit 0 verified, 1 failed, 2 pending, 3 error.

Neither ever merges, deploys or re-runs anything (ADR-0001: a merge to main that deploys is a gate).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Callable

# argv, cwd -> (exit code, stdout, stderr)
Runner = Callable[..., tuple[int, str, str]]

GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
PENDING_STATES = {"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED"}
NO_CHECKS_GRACE_S = 90  # checks can take a moment to register after a push


def run_cmd(argv: list[str], cwd: str | None = None, timeout: float = 60) -> tuple[int, str, str]:
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:g}s"
    except OSError as exc:
        return 127, "", str(exc)
    return p.returncode, p.stdout or "", p.stderr or ""


def _err(stderr: str, rc: int) -> str:
    return (stderr.strip().splitlines() or [f"exit {rc}"])[-1][:200]


def check_states(rollup: list[dict]) -> dict[str, str]:
    """{check name: conclusion or PENDING}. A name used by two workflows is keyed 'workflow/name'."""
    out: dict[str, str] = {}
    for c in rollup or []:
        if c.get("__typename") == "StatusContext" or "context" in c:
            name, state = c.get("context") or "?", (c.get("state") or "PENDING").upper()
            value = "PENDING" if state in PENDING_STATES else state
        else:
            name = c.get("name") or "?"
            status = (c.get("status") or "").upper()
            value = (c.get("conclusion") or "").upper() if status == "COMPLETED" else "PENDING"
            value = value or "PENDING"
        if name in out and c.get("workflowName"):
            name = f"{c['workflowName']}/{name}"
        out[name] = value
    return out


def verdict_of(checks: dict[str, str]) -> str:
    if any(v != "PENDING" and v not in GREEN for v in checks.values()):
        return "red"
    if not checks or any(v == "PENDING" for v in checks.values()):
        return "pending"
    return "green"


def pr_status(repo: str, pr: int, runner: Runner = run_cmd) -> dict:
    rc, out, err = runner(["gh", "pr", "view", str(pr), "-R", repo, "--json",
                           "state,headRefOid,mergeable,statusCheckRollup,mergeCommit,url"])
    if rc != 0:
        raise RuntimeError(f"gh pr view failed: {_err(err, rc)}")
    data = json.loads(out)
    checks = check_states(data.get("statusCheckRollup") or [])
    merge = data.get("mergeCommit") or {}
    return {"repo": repo, "pr": pr, "state": data.get("state"), "head": data.get("headRefOid"),
            "mergeable": data.get("mergeable"), "merge_commit": merge.get("oid") if isinstance(merge, dict) else None,
            "checks": checks, "verdict": verdict_of(checks), "url": data.get("url")}


def pr_wait(repo: str, pr: int, timeout: float = 900, interval: float = 20, runner: Runner = run_cmd,
            sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> dict:
    """Poll until no check is pending, one failed, the PR is no longer open, or the timeout passes."""
    start = clock()
    while True:
        st = pr_status(repo, pr, runner)
        waited = clock() - start
        done = st["verdict"] in ("green", "red") or st["state"] != "OPEN"
        if not st["checks"] and waited >= NO_CHECKS_GRACE_S:
            st["verdict"], done = "no_checks", True
        if done or waited >= timeout:
            if not done and timeout > 0:
                st["verdict"] = "timeout"
            st["waited_s"] = int(waited)
            return st
        sleep(min(interval, max(1.0, timeout - waited)))


def default_checkout() -> Path:
    """The live checkout to compare: `[deploy] checkout` in cimcime.toml, else the repo this package runs from
    (the deploy workflow syncs the live session's working copy, which is where `uv run` imports cimcime from)."""
    try:
        from cimcime.config import load_config

        section = load_config().get("deploy") or {}
        if isinstance(section, dict) and section.get("checkout"):
            return Path(str(section["checkout"])).expanduser()
    except Exception:  # noqa: BLE001 - an unreadable config falls back to the package's own checkout
        pass
    return Path(__file__).resolve().parents[2]


def _resolve_sha(repo: str, pr: int | None, sha: str | None, branch: str, runner: Runner) -> tuple[str, dict]:
    if sha:
        return sha, {"source": "sha"}
    if pr is not None:
        st = pr_status(repo, pr, runner)
        if st["state"] != "MERGED" or not st["merge_commit"]:
            raise LookupError(f"PR #{pr} is {st['state']}, not merged: nothing deployed yet")
        return st["merge_commit"], {"source": f"pr #{pr} merge commit"}
    rc, out, err = runner(["gh", "api", f"repos/{repo}/commits/{branch}", "--jq", ".sha"])
    if rc != 0 or not out.strip():
        raise RuntimeError(f"cannot read {branch} head: {_err(err, rc)}")
    return out.strip(), {"source": f"{branch} head"}


def _deploy_run(repo: str, sha: str, workflow: str, runner: Runner) -> dict | None:
    rc, out, err = runner(["gh", "run", "list", "-R", repo, "--workflow", workflow, "--commit", sha, "--limit", "5",
                           "--json", "databaseId,status,conclusion,headSha,event,createdAt,url"])
    if rc != 0:
        raise RuntimeError(f"gh run list failed: {_err(err, rc)}")
    runs = [r for r in json.loads(out or "[]") if r.get("headSha") == sha]
    if not runs:
        return None
    runs.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
    r = runs[0]
    return {"id": r.get("databaseId"), "status": r.get("status"), "conclusion": r.get("conclusion") or None,
            "url": r.get("url")}


def _checkout_state(path: Path, sha: str, runner: Runner) -> dict:
    rc, out, err = runner(["git", "-C", str(path), "rev-parse", "HEAD"])
    if rc != 0:
        return {"path": str(path), "head": None, "error": _err(err, rc)}
    head = out.strip()
    contains = head == sha or runner(["git", "-C", str(path), "merge-base", "--is-ancestor", sha, head])[0] == 0
    return {"path": str(path), "head": head, "match": head == sha, "contains": contains}


def deploy_verify(repo: str, pr: int | None = None, sha: str | None = None, workflow: str = "deploy.yml",
                  checkout: Path | None = None, branch: str = "main", timeout: float = 600, interval: float = 15,
                  runner: Runner = run_cmd, sleep: Callable[[float], None] = time.sleep,
                  clock: Callable[[], float] = time.monotonic) -> dict:
    sha, how = _resolve_sha(repo, pr, sha, branch, runner)
    start = clock()
    while True:
        run = _deploy_run(repo, sha, workflow, runner)
        waited = clock() - start
        if (run and run["status"] == "completed") or waited >= timeout:
            break
        sleep(min(interval, max(1.0, timeout - waited)))
    target = _checkout_state(checkout or default_checkout(), sha, runner)
    if run is None or run["status"] != "completed":
        verdict = "pending"
    elif run["conclusion"] != "success":
        verdict = "failed"
    elif target.get("match"):
        verdict = "verified"
    elif target.get("contains"):
        verdict = "verified_superseded"  # a later deploy already moved the checkout past this sha
    else:
        verdict = "failed"
    return {"repo": repo, "sha": sha, **how, "workflow": workflow, "run": run, "target": target,
            "verdict": verdict, "waited_s": int(clock() - start)}


def _repo_or_default(repo: str | None) -> str:
    if repo:
        return repo
    from cimcime.config import get_repo

    return get_repo()


def run_pr_wait(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="cimcime pr-wait", description="wait for a PR's CI; read-only, never merges")
    p.add_argument("repo", help="owner/name")
    p.add_argument("pr", type=int)
    p.add_argument("--timeout", type=float, default=900, help="seconds (default 900); 0 = check once")
    p.add_argument("--interval", type=float, default=20)
    p.add_argument("-q", "--quiet", action="store_true", help="omit url and mergeable/merge_commit")
    a = p.parse_args(argv)
    try:
        out = pr_wait(a.repo, a.pr, a.timeout, a.interval, runner=run_cmd)
    except (RuntimeError, ValueError) as exc:
        print(json.dumps({"repo": a.repo, "pr": a.pr, "verdict": "error", "error": str(exc)}))
        return 3
    if a.quiet:
        out = {k: v for k, v in out.items() if k not in ("url", "merge_commit", "mergeable")}
    print(json.dumps(out))
    return {"green": 0, "red": 1}.get(out["verdict"], 2)


def run_deploy_verify(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="cimcime deploy-verify",
                                description="after a merge: the deploy run on that sha succeeded and the live "
                                            "checkout HEAD matches. Read-only; never merges or deploys")
    p.add_argument("--repo", help="owner/name (default: the configured repo)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--pr", type=int, help="a merged PR: its merge commit")
    g.add_argument("--sha", help="the commit to check (default: the branch head)")
    p.add_argument("--branch", default="main")
    p.add_argument("--workflow", default="deploy.yml")
    p.add_argument("--checkout", help="live checkout to compare (default: [deploy] checkout, else this package's repo)")
    p.add_argument("--timeout", type=float, default=600, help="seconds to wait for the run (default 600); 0 = once")
    p.add_argument("--interval", type=float, default=15)
    a = p.parse_args(argv)
    try:
        repo = _repo_or_default(a.repo)
        out = deploy_verify(repo, a.pr, a.sha, a.workflow, Path(a.checkout).expanduser() if a.checkout else None,
                            a.branch, a.timeout, a.interval, runner=run_cmd)
    except LookupError as exc:
        print(json.dumps({"verdict": "pending", "error": str(exc)}))
        return 2
    except Exception as exc:  # noqa: BLE001 - config, gh or JSON failure: say so, never guess a verdict
        print(json.dumps({"verdict": "error", "error": f"{type(exc).__name__}: {exc}"}))
        return 3
    print(json.dumps(out))
    return {"verified": 0, "verified_superseded": 0, "failed": 1}.get(out["verdict"], 2)
