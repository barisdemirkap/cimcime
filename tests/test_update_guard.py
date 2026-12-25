"""update-claude-code.yml's restart decision (`cimcime update-restart`, src/cimcime/deploy_guard.py). 2026-12-25:
the daily update restarted the session although nothing had been upgraded, and killed five background agents."""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from cimcime import cli
from cimcime import deploy_guard as dg
from cimcime.workqueue import WorkQueue

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "update-claude-code.yml"
OLD = {"claude": "2.1.352 (Claude Code)", "telegram@official": "0.0.7"}
NEW = {**OLD, "claude": "2.1.353 (Claude Code)"}


class Live:
    """A pretend live machine: versions, service and background work, all under a temporary directory."""

    def __init__(self, tmp: Path):
        self.versions, self.up = dict(OLD), True
        self.root, self.state = tmp / "proj", tmp / "state"

    def busy(self):
        f = self.root / "s1" / "subagents" / "agent-x.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{}\n")
        os.utime(f, (time.time() - 10, time.time() - 10))

    def cmd(self, *argv):
        assert dg.run_update(list(argv), running=lambda: self.up, root=self.root, state=self.state,
                             versions=lambda: self.versions) == 0

    def queue(self):
        return WorkQueue(self.state).list()


@pytest.fixture
def live(tmp_path):
    return Live(tmp_path)


def decision(live, capsys):
    capsys.readouterr()
    live.cmd()
    return capsys.readouterr().out.strip()


@pytest.mark.parametrize("busy", [False, True])
def test_case1_nothing_changed_no_restart(live, capsys, busy):
    if busy:
        live.busy()
    live.cmd("--record")
    assert decision(live, capsys) == "skip no-version-changed (2 checked)"
    assert live.queue() == []


@pytest.mark.parametrize("after, why", [
    (NEW, "claude 2.1.352 (Claude Code) -> 2.1.353 (Claude Code)"),
    ({**OLD, "telegram@official": "0.0.8"}, "telegram@official 0.0.7 -> 0.0.8"),
    ({"claude": OLD["claude"]}, "telegram@official 0.0.7 -> none"),
])
def test_case2_changed_and_idle_restarts(live, capsys, after, why):
    live.cmd("--record")
    live.versions = after
    assert decision(live, capsys) == f"restart changed: {why}"
    assert live.queue() == []


def test_case3_changed_and_busy_defers_with_one_item(live, capsys):
    live.busy()
    live.cmd("--record")
    live.versions = NEW
    out = decision(live, capsys)
    assert out.startswith("defer changed: claude 2.1.352") and out.endswith("-> queue#1")
    (item,) = live.queue()
    # the item carries the change, so it outlives this run
    assert item["task"].startswith(dg.DEFER_PREFIX) and "2.1.353" in item["task"] and dg.CHANNEL_LABEL in item["task"]
    assert item["source"] == "update"
    # the next update, with a further change, reuses it
    live.cmd("--record")
    live.versions = {**OLD, "claude": "2.1.354 (Claude Code)"}
    assert decision(live, capsys).endswith("-> queue#1 (existing)")
    assert len(live.queue()) == 1


def test_case3_shares_the_item_with_a_deploy(live, capsys):
    # the wording deploys queued before updates had a guard
    WorkQueue(live.state).add("Deferred session restart after deploy abc: restart it", source="deploy")
    live.busy()
    live.cmd("--record")
    live.versions = NEW
    assert decision(live, capsys).endswith("-> queue#1 (existing)")
    assert dg.defer("deploy " + "c" * 12, "deploy", live.state)["reused"]
    assert len(live.queue()) == 1


@pytest.mark.parametrize("after", [OLD, NEW, None])
def test_case4_service_down_restarts(live, capsys, after):
    live.busy()
    live.cmd("--record")
    live.up, live.versions = False, after
    assert decision(live, capsys) == "restart service-down"
    assert live.queue() == []


@pytest.mark.parametrize("before, after", [(None, OLD), (OLD, None), (None, None)])
def test_case5_unknown_versions_count_as_changed(live, capsys, before, after):
    """As for a deploy with an unknown diff: restart when idle, defer when busy."""
    for busy, expected in ((False, "restart unknown-versions"), (True, "defer unknown-versions; busy: ")):
        if busy:
            live.busy()
        live.versions = before
        live.cmd("--record")
        live.versions = after
        assert decision(live, capsys).startswith(expected)


def test_case5_damaged_record_is_unknown(live, capsys):
    live.state.mkdir()
    (live.state / dg.VERSIONS_FILE).write_text('{"claude": ')
    assert decision(live, capsys) == "restart unknown-versions"
    (live.state / dg.VERSIONS_FILE).write_text("[]")
    assert decision(live, capsys) == "restart unknown-versions"


def test_a_change_survives_a_run_that_was_cut_off(live, capsys):
    """Upgraded, then stopped by the job's time limit before the decision: the next run still sees it."""
    live.cmd("--record")
    live.versions = NEW
    live.cmd("--record")
    assert decision(live, capsys).startswith("restart changed: claude")
    live.cmd("--record")  # decided: from now on the new version is the baseline
    assert decision(live, capsys).startswith("skip")


def runner(version=(0, "2.1.352 (Claude Code)\n", ""), plugins=None, rc=0):
    listed = json.dumps([{"id": "telegram@official", "version": "0.0.7", "scope": "user"},
                         {"id": "flag@builtin", "version": "unknown", "scope": "user"}]) if plugins is None else plugins
    return lambda argv: version if argv[1:] == ["--version"] else (rc, listed, "")


def test_installed_versions():
    assert dg.installed_versions(runner()) == {"claude": "2.1.352 (Claude Code)", "telegram@official (user)": "0.0.7"}


@pytest.mark.parametrize("fake", [
    runner(version=(124, "", "timed out")), runner(version=(0, "", "")), runner(rc=1),
    runner(plugins="no json"), runner(plugins="{}"), runner(plugins='[{"version": "1"}]'), runner(plugins="[1]"),
])
def test_installed_versions_unknown(fake):
    assert dg.installed_versions(fake) is None


def test_the_command_is_dispatched(monkeypatch):
    seen = []
    monkeypatch.setattr(dg, "run_update", lambda argv: seen.append(argv) or 0)
    assert cli._local_command(["update-restart", "--record"]) == 0
    assert "update-restart" in cli._LOCAL_COMMANDS
    assert seen == [["--record"]]


# -- the workflow itself, with fake programs ---------------------------------------------------------------------------

STEPS = re.split(r"^      - ", WORKFLOW.read_text(encoding="utf-8"), flags=re.M)[1:]
bash_only = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="bash script")


def step(text):
    (found,) = [s for s in STEPS if text in s]
    return found


def run_step(text, tmp_path, **programs):
    """The step's script, run as Actions does, with `programs` (name -> script) first on PATH."""
    script = textwrap.dedent(step(text).split("run: |\n", 1)[1])
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    for name, body in programs.items():
        (fake / name).write_text(f"#!/bin/sh\n{body}\n")
        (fake / name).chmod(0o755)
    output = tmp_path / "output"
    output.write_text("")
    r = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, capture_output=True, text=True,
                       env={"PATH": f"{fake}:/usr/bin:/bin", "GITHUB_OUTPUT": str(output)})
    assert r.returncode == 0, r.stderr
    return r.stdout, output.read_text()


def test_workflow_order():
    """Versions are read before the first upgrade; only the guard's answer runs the installer; verify always runs."""
    text = WORKFLOW.read_text(encoding="utf-8")
    marks = ["update-restart --record", "brew upgrade ||", 'claude plugin update "', "cli update-restart)",
             "run: ./scripts/install_telegram_launchd.sh", "cli service verify"]
    assert [text.count(m) for m in marks] == [1] * len(marks)
    assert sorted(marks, key=text.index) == marks
    assert "if: steps.scope.outputs.restart == 'true'" in step("install_telegram_launchd.sh")
    assert "if:" not in step("cli service verify")


@bash_only
@pytest.mark.parametrize("uv, restart", [
    ("echo 'skip no-version-changed'", "false"), ("echo 'defer changed: x -> queue#1'", "false"),
    ("echo 'restart changed: x'", "true"), ("echo 'restart service-down'", "true"),
    ("exit 1", "false"), ("true", "false"),  # a crash or no answer never kills running agents
])
def test_workflow_obeys_the_guard(tmp_path, uv, restart):
    assert run_step("cli update-restart)", tmp_path, uv=uv)[1] == f"restart={restart}\n"


@bash_only
def test_workflow_updates_real_plugins_only(tmp_path):
    claude = """if [ "$2" = list ]; then
printf 'Installed plugins:\\n\\n  ❯ one@official\\n    Version: 1\\n\\n  ❯ two@official\\n\\nBuilt-in plugins:\\n\\n  ❯ flag@builtin\\n'
else echo "updated $3"; [ "$3" != one@official ]; fi"""
    out, _ = run_step("claude plugin update", tmp_path, claude=claude)
    assert out.splitlines() == ["updated one@official", "could not update one@official", "updated two@official"]
