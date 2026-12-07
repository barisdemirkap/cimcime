"""scripts/ci-sync-workspace.sh replaces actions/checkout on the self-hosted runner, whose workspace is
the live service checkout. actions/checkout wiped that workspace twice on 2026-12-07 because an agent
worktree held a local branch; these tests pin the in-place behaviour."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "ci-sync-workspace.sh"
SELF_HOSTED = ("deploy.yml", "publish-cimcime.yml", "update-claude-code.yml")

posix_only = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="bash script")


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name):
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def live(tmp_path):
    """An origin with two commits on main, and a workspace one commit behind that has an agent
    worktree holding a branch plus an untracked owner-only settings file."""
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    first = commit(seed, "a.txt")
    origin = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
    ws = tmp_path / "ws"
    git(tmp_path, "clone", "-q", str(origin), str(ws))
    commit(seed, "b.txt")
    git(seed, "push", "-q", str(origin), "main")
    target = git(seed, "rev-parse", "HEAD")
    local = ws / ".claude" / "settings.local.json"
    local.parent.mkdir()
    local.write_text('{"hooks": {}}')
    wt = ws / ".claude" / "worktrees" / "agent-x"
    git(ws, "worktree", "add", "-q", "-b", "feat/agent-x", str(wt))
    (wt / "in-progress.txt").write_text("unsaved agent work")
    return {"ws": ws, "first": first, "target": target, "local": local, "wt": wt}


def run(ws, sha, **extra):
    # Drop the CI's own GITHUB_* (e.g. GITHUB_REF=refs/pull/N/merge) so only what a test sets applies.
    base = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
    env = {**base, "GITHUB_WORKSPACE": str(ws), "GITHUB_SHA": sha, "SYNC_TOKEN": "dummy", **extra}
    return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)


@posix_only
def test_sync_moves_main_and_keeps_worktree_and_local_files(live):
    res = run(live["ws"], live["target"])
    assert res.returncode == 0, res.stderr
    ws = live["ws"]
    assert git(ws, "rev-parse", "HEAD") == live["target"]
    assert git(ws, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert live["local"].read_text() == '{"hooks": {}}'
    assert (live["wt"] / "in-progress.txt").read_text() == "unsaved agent work"
    assert "feat/agent-x" in git(ws, "branch", "--list", "feat/agent-x")


@posix_only
def test_sync_overwrites_tracked_edits_like_checkout(live):
    (live["ws"] / "a.txt").write_text("edited")
    assert run(live["ws"], live["target"]).returncode == 0
    assert (live["ws"] / "a.txt").read_text() == "a.txt"


@posix_only
def test_refuses_a_directory_that_is_not_a_checkout(tmp_path):
    keep = tmp_path / "logs.txt"
    keep.write_text("evidence")
    res = run(tmp_path, "0" * 40)
    assert res.returncode == 1
    assert "Refusing" in res.stderr
    assert keep.read_text() == "evidence"


def test_self_hosted_workflows_never_use_actions_checkout():
    for name in SELF_HOSTED:
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert "runs-on: self-hosted" in text, name
        assert not re.search(r"uses:\s*actions/checkout", text), name
        assert "ci-sync-workspace.sh" in text, name


@posix_only
def test_backward_move_keeps_old_main_tip(live):
    ws = live["ws"]
    unpushed = commit(ws, "local-only.txt")
    res = run(ws, live["first"])
    assert res.returncode == 0, res.stderr
    assert git(ws, "rev-parse", "HEAD") == live["first"]
    backups = git(ws, "for-each-ref", "--format=%(objectname)", "refs/ci-backup/").split()
    assert backups == [unpushed]


@posix_only
def test_forward_move_makes_no_backup(live):
    assert run(live["ws"], live["target"]).returncode == 0
    assert git(live["ws"], "for-each-ref", "refs/ci-backup/") == ""


@posix_only
def test_refuses_a_run_from_another_branch(live):
    res = run(live["ws"], live["target"], GITHUB_REF="refs/heads/feature")
    assert res.returncode == 1
    assert git(live["ws"], "rev-parse", "HEAD") == live["first"]


@posix_only
def test_shallow_workspace_is_deepened(live, tmp_path):
    shallow = tmp_path / "shallow"
    origin = git(live["ws"], "remote", "get-url", "origin")
    git(tmp_path, "clone", "-q", "--depth", "1", f"file://{origin}", str(shallow))
    res = run(shallow, live["target"])
    assert res.returncode == 0, res.stderr
    assert git(shallow, "rev-parse", "--is-shallow-repository") == "false"
