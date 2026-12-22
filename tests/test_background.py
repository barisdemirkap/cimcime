"""A nudge must not kill live background work, and dead work must not block due work (PR #264 review, S1)."""
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from cimcime import background, continuity, service
from cimcime.background import Evidence
from cimcime.workqueue import WorkQueue

NOW = 1_800_000_000.0
gather = background.gather  # conftest replaces it for every other test


class Driver:
    """A pass every 5 minutes with work due from minute `due`; the last transcript write was at minute 0."""

    def __init__(self, tmp_path):
        self.dir, self.main, self.wrote = tmp_path / "state", tmp_path / "s.jsonl", 0
        self.restarts, self.alarms, self.rotation_dry = [], [], []
        self.q = WorkQueue(self.dir)

    def due(self, minute=0):
        self.q.add("work", now=NOW, not_before=NOW + minute * 60)
        return self

    def go(self, minute, evidence, waiting=None):
        self.main.write_text("x")
        os.utime(self.main, (NOW + self.wrote * 60,) * 2)

        def look():
            if isinstance(evidence, Exception):
                raise evidence
            return evidence

        return continuity.run_once(
            self.dir, NOW + minute * 60, unanswered=lambda: waiting, usage=lambda: {"verdict": "normal"},
            running=lambda: True, activity_files=lambda: [self.main], refresh=lambda: "r", blocker=lambda: None,
            restart=lambda: self.restarts.append(minute) or True, alarm=lambda text: self.alarms.append((minute, text)) or True,
            brief=lambda d, n: 1, background=look, rotation_check=lambda dry: self.rotation_dry.append(dry) or ("wait", False))

    def run(self, until, evidence, start=10):
        return [self.go(m, evidence(m)) for m in range(start, until + 1, 5)]


@pytest.fixture
def driver(tmp_path):
    return Driver(tmp_path)


def gate(m):
    """A silent test gate: one shell that burns CPU."""
    return Evidence(shells=1, agents=1, cpu={"7": m * 50.0})


def hung(m):
    return Evidence(shells=1, cpu={"7": 0.03})


def test_a_silent_gate_is_never_nudged_and_raises_no_alarm(driver):
    lines = driver.due().run(75, gate)
    assert driver.restarts == [] and driver.alarms == []
    assert "reason=background-quiet" in lines[0]  # nothing to compare with yet
    assert all("reason=background-working" in line for line in lines[1:]) and "cpu:+250.0s" in lines[1]


def test_the_nudge_follows_when_the_work_is_done(driver):
    driver.due().run(40, gate)
    assert "decision=nudge" in driver.go(45, Evidence()) and driver.restarts == [45]


def test_a_growing_output_file_is_progress_without_cpu(driver):
    driver.due().run(90, lambda m: Evidence(shells=1, output_at=NOW + m * 60 - 1))
    assert driver.restarts == []


def test_a_hung_command_delays_due_work_for_45_minutes_only(driver):
    lines = driver.due().run(45, hung)
    assert driver.restarts == [45] and driver.alarms == []
    assert "reason=background-quiet" in lines[-2] and "background=given-up:shells:1" in lines[-1]


def test_quiet_time_counts_from_the_last_progress(driver):
    driver.due().run(60, gate)
    driver.run(105, lambda m: Evidence(shells=1, cpu={"7": 3000.0}), start=65)
    assert driver.restarts == [105]


def test_work_that_became_due_late_is_measured_before_a_nudge(driver):
    """Nothing was due for the first 60 silent minutes, so no pass has looked at the gate yet."""
    lines = driver.due(60).run(75, gate, start=60)
    assert "reason=background-measuring" in lines[0] and "reason=background-working" in lines[1]
    assert driver.restarts == []


def test_a_hung_command_found_late_costs_one_pass(driver):
    driver.due(60).run(65, hung, start=60)
    assert driver.restarts == [65]


def test_endless_work_alarms_after_two_hours_and_ends_after_four(driver):
    driver.due().run(240, gate)
    assert [m for m, _ in driver.alarms] == [120] and "background work" in driver.alarms[0][1]
    assert driver.restarts == [240]


@pytest.mark.parametrize("broken", [Evidence(readable=False), RuntimeError("x")])
def test_unreadable_state_holds_for_a_limited_time(driver, broken):
    lines = driver.due().run(45, lambda m: broken)
    assert "reason=background-unknown" in lines[0] and driver.restarts == [45]


def test_one_unreadable_pass_does_not_end_a_long_gate(driver):
    driver.due().run(60, gate)
    assert "background-unknown" in driver.go(65, Evidence(readable=False))
    assert "background-working" in driver.go(70, gate(70)) and driver.restarts == []


def test_rotation_does_not_restart_through_held_work(driver):
    driver.due().go(10, gate(10))
    assert driver.rotation_dry == [True]


def test_a_waiting_owner_message_is_held_for_45_minutes_at_most(driver):
    message = SimpleNamespace(age_min=20)
    for m in range(10, 50, 5):
        driver.go(m, gate(m), message)
    assert driver.restarts == [45]


def test_garbage_in_the_state_file(driver):
    driver.due()
    driver.dir.mkdir(exist_ok=True)
    (driver.dir / "continuity.state.json").write_text(json.dumps({"background": {"at": "x"}}))
    assert "background-quiet" in driver.go(10, gate(10))


def test_the_drill_looks_but_changes_nothing(driver):
    driver.due().go(10, gate(10))
    before = (driver.dir / "continuity.state.json").read_text()
    ok, line = continuity.drill(driver.dir, NOW + 900, unanswered=lambda: None, activity_files=lambda: [driver.main],
                                usage=lambda: {"verdict": "normal"}, running=lambda: True, background=lambda: gate(15))
    assert ok and "background-working" in line and (driver.dir / "continuity.state.json").read_text() == before


# --- what counts as evidence -----------------------------------------------------------------------

UNIT = ("50 1 20:00 0:00.00 /bin/sh", "51 50 20:00 0:00.00 tail", "52 50 20:00 0:00.00 /bin/sh",
        "53 52 20:00 0:00.00 /usr/bin/script", "54 53 20:00 0:09.00 /opt/homebrew/bin/claude",
        "60 54 20:00 0:05.00 bun", "61 54 01:00 0:00.00 caffeinate", "90 1 03:00 9:00.00 /bin/zsh")


def ps(*rows, unit=UNIT, rc=0, table_rc=0):
    def run(cmd, *a, **k):
        if cmd[0] == "launchctl":
            return table_rc, f"PID\tStatus\tLabel\n50\t0\t{service.CHANNEL_LABEL}\n", ""
        return rc, "\n".join([*unit, *rows]) + "\n", ""
    return run


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(background.sys, "platform", "darwin")
    root = tmp_path / "root"
    (root / "s1" / "subagents").mkdir(parents=True)
    main = root / "s1.jsonl"
    main.write_text('{"type":"agent-setting","agentSetting":"cimcime"}\n')
    os.utime(main, (NOW - 600,) * 2)

    def agent(name, age_min, *records):
        f = root / "s1" / "subagents" / f"agent-{name}.jsonl"
        f.write_text("".join(json.dumps(r) + "\n" for r in records))
        os.utime(f, (NOW - age_min * 60,) * 2)

    return root, agent


CALL = {"type": "assistant", "message": {"stop_reason": "tool_use", "content": [{"type": "tool_use", "name": "Bash"}]}}
ENDED = {"type": "assistant", "message": {"stop_reason": "end_turn", "content": [{"type": "text"}]}}
REPORTED = {"type": "user", "message": {"content": []}, "toolUseResult": {"success": True, "message": "Report delivered to x"}}


def test_commands_are_the_shells_under_claude_with_everything_below_them(session, tmp_path):
    e = gather(NOW, ps("70 54 15:00 0:00.10 /bin/zsh", "71 70 15:00 1:01.50 python3.12"), session[0], tmp_path)
    assert e == Evidence(1, 0, {"70": 0.1, "71": 61.5})


def test_the_plugin_servers_are_not_work(session, tmp_path):
    assert gather(NOW, ps(), session[0], tmp_path) == Evidence()


@pytest.mark.parametrize("age, records, alive", [
    (12, [CALL], 1), (12, [CALL, ENDED], 0), (12, [CALL, REPORTED], 0), (12, [], 1),
    (12, [ENDED, {"type": "user", "message": {"content": "go on"}}], 1),  # resumed with a new message
    (19, [CALL], 1), (21, [CALL], 0),  # claude is 20 min old: left over from before
])
def test_unfinished_agents_of_this_claude_count(session, tmp_path, age, records, alive):
    session[1]("a", age, *records)
    assert gather(NOW, ps(), session[0], tmp_path).agents == alive


def test_agents_of_an_earlier_session_do_not_count(session, tmp_path):
    root, agent = session
    (root / "s0" / "subagents").mkdir(parents=True)
    old = root / "s0" / "subagents" / "agent-b.jsonl"
    old.write_text(json.dumps(CALL) + "\n")
    os.utime(old, (NOW - 660,) * 2)
    assert gather(NOW, ps(), root, tmp_path) == Evidence()


def test_nothing_is_alive_without_a_claude(session, tmp_path):
    session[1]("a", 12, CALL)
    assert gather(NOW, ps(unit=UNIT[:4]), session[0], tmp_path) == Evidence()


@pytest.mark.parametrize("runner", [ps(rc=1), ps(table_rc=1)])
def test_unreadable_processes_are_reported_as_such(session, tmp_path, runner):
    assert not gather(NOW, runner, session[0], tmp_path).readable


def test_the_newest_task_output_of_this_session(session, tmp_path):
    d = tmp_path / f"claude-{os.getuid()}" / "root" / "s1" / "tasks"
    d.mkdir(parents=True)
    (d / "b1.output").write_text("x")
    os.utime(d / "b1.output", (NOW - 5,) * 2)
    assert gather(NOW, ps(), session[0], tmp_path).output_at == NOW - 5


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the launchd job's processes")
def test_real_processes_a_busy_command_is_told_from_a_hung_one(session, tmp_path):
    """Stand-ins started here: sh (the job) > zsh (claude) > zsh (a command)."""
    def evidence(command):
        inner = f"/bin/zsh -c '{command}; true' & wait"
        job = subprocess.Popen(["/bin/sh", "-c", f'/bin/zsh -c "{inner}"; true'], start_new_session=True)

        def run(cmd, *a, **k):
            if cmd[0] == "launchctl":
                return 0, f"PID\tStatus\tLabel\n{job.pid}\t0\t{service.CHANNEL_LABEL}\n", ""
            return 0, subprocess.run(cmd, capture_output=True, text=True).stdout, ""
        try:
            time.sleep(0.7)
            first = gather(None, run, session[0], tmp_path)
            time.sleep(3)
            return first, gather(None, run, session[0], tmp_path)
        finally:
            os.killpg(job.pid, 9)
            job.wait()

    for command, expected in (("while true; do :; done", "working"), ("sleep 30", "quiet")):
        first, second = evidence(command)
        assert first.shells == second.shells == 1
        state = {}
        background.check(first, NOW - 600, state, NOW)
        assert background.check(second, NOW - 600, state, NOW + 300)[0] == expected
