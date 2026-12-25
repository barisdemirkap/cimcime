"""Only deploy.yml may touch the runner's workspace: it is the live service's checkout. Every other workflow
checks out under RUNNER_TEMP, which the runner empties around each job."""
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
ISOLATED = sorted(p.name for p in WORKFLOWS.glob("*.y*ml") if p.name != "deploy.yml")
# Steps that must run in the live checkout: they manage the installed service and check nothing out.
LIVE_STEPS = {
    ("update-claude-code.yml", "Record the installed versions"),
    ("update-claude-code.yml", "Update Claude Code plugins"),
    ("update-claude-code.yml", "Decide whether the live session must restart"),
    ("update-claude-code.yml", "Restart the telegram-channel service so it picks up the new binary"),
    ("update-claude-code.yml", "Verify the session is alive"),
}
IN_TEMP = re.compile(r"^\s+working-directory: \$\{\{ runner\.temp \}\}(/src)?$", re.M)
MOVES_FILES = re.compile(r"\bgit\b[^\n]*\b(checkout|clone|fetch|pull|reset|clean|switch|restore|worktree)\b")


def steps(text):
    return re.split(r"^      - ", text, flags=re.M)[1:]


def violations(name, text):
    """Why this non-deploy workflow could write to the live checkout; empty when it cannot."""
    text = re.sub(r"^\s*#.*\n", "", text, flags=re.M)
    found = [w for w in ("actions/checkout", "ci-sync-workspace", "GITHUB_WORKSPACE", "github.workspace") if w in text]
    found += [f"runs-on {r}" for r in re.findall(r"runs-on:\s*(.+)", text) if r != "self-hosted"]
    parts = steps(text)
    if not parts:
        found.append("no steps recognised")
    for s in parts:
        title = re.sub(r"^name:\s*", "", s.splitlines()[0])
        if (name, title) in LIVE_STEPS:
            if MOVES_FILES.search(s):
                found.append(f"live step moves files: {title}")
        elif not IN_TEMP.search(s):
            found.append(f"runs in the live checkout: {title}")
    return found


@pytest.mark.parametrize("name", ISOLATED)
def test_only_deploy_touches_the_live_checkout(name):
    assert violations(name, (WORKFLOWS / name).read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("step", [
    "uses: actions/checkout@v4",
    "run: uv run pytest -q",
    "run: bash ci-sync-workspace.sh",
    "name: Update Claude Code plugins\n        run: git reset --hard origin/main",
])
def test_the_guard_catches_a_step_in_the_live_checkout(step):
    text = f"jobs:\n  j:\n    runs-on: self-hosted\n    steps:\n      - {step}\n"
    assert violations("update-claude-code.yml", text)


def checkout_script(name):
    step = next(s for s in steps((WORKFLOWS / name).read_text(encoding="utf-8")) if s.startswith("name: Check out"))
    return textwrap.dedent(step.split("run: |\n", 1)[1])


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="bash script")
@pytest.mark.parametrize("name, commits", [("tests.yml", "1"), ("publish-cimcime.yml", "2")])
def test_checkout_step_leaves_the_live_checkout_alone(tmp_path, name, commits):
    """Runs the workflow's own checkout step. publish pushes the history, so it needs all of it."""
    origin, live, temp = tmp_path / "o" / "r", tmp_path / "live", tmp_path / "temp"
    origin.mkdir(parents=True)
    temp.mkdir()
    git(origin, "init", "-q", "-b", "main")
    ident = ("-c", "user.name=t", "-c", "user.email=t@t")
    git(origin, *ident, "commit", "-q", "--allow-empty", "-m", "one")
    git(tmp_path, "clone", "-q", str(origin), str(live))
    before = git(live, "rev-parse", "HEAD")
    (live / "logs").mkdir()
    (live / "logs" / "a.log").write_text("evidence")
    (origin / "new.txt").write_text("unmerged")
    git(origin, "add", ".")
    git(origin, *ident, "commit", "-q", "-m", "two")
    sha = git(origin, "rev-parse", "HEAD")
    (temp / "src").mkdir()
    (temp / "src" / "stale").write_text("left by a killed job")
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")},
           "GITHUB_SERVER_URL": f"file://{tmp_path}", "GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": sha,
           "GITHUB_WORKSPACE": str(live), "RUNNER_TEMP": str(temp), "CHECKOUT_TOKEN": "dummy"}
    r = subprocess.run(["bash", "-e", "-c", checkout_script(name)], cwd=temp, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert git(temp / "src", "rev-parse", "HEAD") == sha
    assert git(temp / "src", "rev-list", "--count", "HEAD") == commits
    assert not (temp / "src" / "stale").exists()
    assert "basic" not in (temp / "src" / ".git" / "config").read_text()
    assert git(live, "rev-parse", "HEAD") == before
    assert (live / "logs" / "a.log").read_text() == "evidence"
    assert not (live / "new.txt").exists()
