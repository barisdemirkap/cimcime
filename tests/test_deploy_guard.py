"""deploy.yml's restart decision (src/cimcime/deploy_guard.py): which pushes restart the live session, and
deferral instead of a restart while background agents run (2026-12-09: #228 killed three agents)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cimcime import deploy_guard as dg
from cimcime.workqueue import WorkQueue

REPO = Path(__file__).resolve().parent.parent
SHA = "b" * 40


@pytest.mark.parametrize("path", [
    ".claude/agents/cimcime.md", ".claude/settings.json", ".claude/skills/pr/SKILL.md",
    ".github/workflows/deploy.yml", "scripts/install_telegram_launchd.sh",
    "scripts/com.cimcime.telegram-channel.plist", "scripts/com.cimcime.watchdog.plist", "src/cimcime/service.py",
])
def test_loaded_files_need_a_restart(path):
    assert dg.restart_paths([path]) == [path]


@pytest.mark.parametrize("path", [
    "scripts/restore-backup.sh", "scripts/backup-dbs.sh", "scripts/watchdog.sh", "scripts/netwatch.sh",
    "scripts/com.cimcime.db-backup.plist", "src/cimcime/cli.py", "tests/test_cli.py", "README.md",
    "docs/adr/0001.md", ".github/workflows/ci.yml", "CLAUDE.md",
])
def test_standalone_files_do_not(path):
    assert dg.restart_paths([path]) == []


def test_every_named_restart_path_exists():
    """A renamed installer or plist must not silently drop out of the rule."""
    for rel in (".github/workflows/deploy.yml", "scripts/install_telegram_launchd.sh",
                "scripts/com.cimcime.telegram-channel.plist", "scripts/com.cimcime.watchdog.plist",
                "src/cimcime/service.py"):
        assert (REPO / rel).is_file(), rel
        assert dg.restart_paths([rel]) == [rel]


def test_decide():
    assert dg.decide(["scripts/restore-backup.sh"], True, []).action == "skip"
    assert dg.decide(["scripts/restore-backup.sh"], True, ["agent x"]).action == "skip"
    assert dg.decide([".claude/agents/worker.md"], True, []).action == "restart"
    assert dg.decide(None, True, []) == dg.Decision("restart", "unknown-diff")
    d = dg.decide(None, True, ["agent x"])
    assert d.action == "defer" and "unknown-diff" in d.reason and "agent x" in d.reason
    assert dg.decide([".claude/settings.json"], True, ["agent x"]).action == "defer"
    # a down service is always reinstalled: nothing left to kill
    assert dg.decide([], False, ["agent x"]) == dg.Decision("restart", "service-down")


def test_changed_files_unknown(tmp_path):
    assert dg.changed_files("0" * 40, SHA, tmp_path) is None
    assert dg.changed_files("", SHA, tmp_path) is None
    assert dg.changed_files("c" * 40, SHA, tmp_path) is None  # not a repository / missing commit


@pytest.mark.skipif(sys.platform == "win32", reason="real git")
def test_changed_files_real_git(tmp_path):
    def git(*a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=tmp_path,
                              check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    (tmp_path / "a").write_text("1")
    git("add", "."), git("commit", "-qm", "1")
    before = git("rev-parse", "HEAD")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "restore-backup.sh").write_text("x")
    git("add", "."), git("commit", "-qm", "2")
    assert dg.changed_files(before, git("rev-parse", "HEAD"), tmp_path) == ["scripts/restore-backup.sh"]


def _sub(root: Path, session: str, name: str, age_s: float, now: float) -> Path:
    f = root / session / "subagents" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("{}\n")
    os.utime(f, (now - age_s, now - age_s))
    return f


def test_busy_from_fresh_subagent_transcript(tmp_path):
    now = time.time()
    _sub(tmp_path, "s1", "agent-old.jsonl", 3600, now)
    assert dg.busy_reasons(tmp_path, now) == []
    _sub(tmp_path, "s1", "agent-new.jsonl", 30, now)
    reasons = dg.busy_reasons(tmp_path, now)
    assert len(reasons) == 1 and "agent-new.jsonl" in reasons[0]


def _main_transcript(root: Path, notified: bool) -> None:
    recs = [
        {"type": "agent-setting", "agentSetting": "cimcime", "sessionId": "main"},
        {"type": "assistant", "timestamp": "2026-12-09T00:00:00Z",
         "message": {"content": [{"type": "tool_use", "id": "u1", "name": "Agent",
                                  "input": {"description": "build the widget"}}]}},
        {"type": "user", "timestamp": "2026-12-09T00:00:01Z",
         "message": {"content": [{"type": "tool_result", "tool_use_id": "u1", "content": "ok"}]},
         "toolUseResult": {"isAsync": True, "agentId": "agent-live"}},
    ]
    if notified:
        recs.append({"type": "attachment", "attachment": {"prompt":
                     "<task-notification>\n<task-id>agent-live</task-id>\n<status>completed</status>\n</task-notification>"}})
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n")


def test_busy_from_unfinished_background_agent(tmp_path):
    _main_transcript(tmp_path, notified=False)
    reasons = dg.busy_reasons(tmp_path)
    assert len(reasons) == 1 and "agent-live" in reasons[0]
    _main_transcript(tmp_path, notified=True)
    assert dg.busy_reasons(tmp_path) == []


def test_defer_adds_one_queue_item(tmp_path):
    first = dg.defer(f"deploy {SHA[:12]}", "deploy", tmp_path)
    assert first["priority"] == 1 and first["task"].startswith(f"{dg.DEFER_PREFIX} after deploy {SHA[:12]}")
    assert "com.cimcime.telegram-channel" in first["task"] and not first["reused"]
    again = dg.defer("deploy " + "c" * 12, "deploy", tmp_path)
    assert again["reused"] and again["id"] == first["id"]
    assert len(WorkQueue(tmp_path).list()) == 1


def test_run_defers_when_busy(tmp_path, capsys):
    root = tmp_path / "proj"
    _sub(root, "s1", "agent-x.jsonl", 10, time.time())
    assert dg.run(["--before", "", "--after", SHA], running=lambda: True, root=root, queue_dir=tmp_path / "q") == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("defer unknown-diff; busy: subagent transcript") and "-> queue#1" in out
    assert len(WorkQueue(tmp_path / "q").list()) == 1


def test_run_restarts_when_idle_or_down(tmp_path, capsys):
    root = tmp_path / "proj"
    dg.run(["--after", SHA], running=lambda: True, root=root, queue_dir=tmp_path / "q")
    assert capsys.readouterr().out.strip() == "restart unknown-diff"
    _sub(root, "s1", "agent-x.jsonl", 10, time.time())
    dg.run(["--after", SHA], running=lambda: False, root=root, queue_dir=tmp_path / "q")
    assert capsys.readouterr().out.strip() == "restart service-down"
    assert WorkQueue(tmp_path / "q").list() == []


def test_deploy_workflow_uses_the_guard():
    text = (REPO / ".github" / "workflows" / "deploy.yml").read_text()
    assert "cimcime.cli deploy-restart" in text
    assert "grep -qE '^(\\.claude/|scripts/" not in text  # the old any-script rule is gone
