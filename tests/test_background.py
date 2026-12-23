"""A nudge must not kill live background work, and dead work must not block due work (PR #264 review, S1)."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from cimcime import background, continuity, service
from cimcime.background import Evidence
from cimcime.workqueue import WorkQueue

NOW = 1_800_000_000.0
gather = background.gather  # conftest replaces it for every other test
finished_children_s = getattr(background, "_finished_children_s", None)


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


class Driver:
    """A pass every 5 minutes with work due from minute `due`. The main session last wrote at minute `wrote`,
    a subagent at `sub`, and something was queued for the main session at `queued` (its turn need not be alive)."""

    def __init__(self, tmp_path, monkeypatch):
        self.dir, self.root, self.wrote, self.sub, self.queued = tmp_path / "state", tmp_path / "root", 0, None, None
        self.main, self.agent = self.root / "s.jsonl", self.root / "s" / "subagents" / "agent-a.jsonl"
        self.agent.parent.mkdir(parents=True)
        monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(self.root))
        self.restarts, self.alarms, self.rotation_dry = [], [], []
        self.q = WorkQueue(self.dir)

    def due(self, minute=0):
        self.q.add("work", now=NOW, not_before=NOW + minute * 60)
        return self

    def go(self, minute, evidence, waiting=None):
        lines = [{"type": "agent-setting", "agentSetting": "cimcime"}, {**CALL, "timestamp": iso(NOW + self.wrote * 60)}]
        if self.queued is not None:
            lines.append({"type": "queue-operation", "operation": "enqueue", "timestamp": iso(NOW + self.queued * 60)})
        self.main.write_text("".join(json.dumps(x) + "\n" for x in lines))
        os.utime(self.main, (NOW + max(self.wrote, self.queued or 0) * 60,) * 2)
        files = [self.main]
        if self.sub is not None:
            self.agent.write_text(json.dumps(CALL) + "\n")
            os.utime(self.agent, (NOW + self.sub * 60,) * 2)
            files = [max(self.main, self.agent, key=lambda f: f.stat().st_mtime)]  # as watchdog.activity_files

        def look():
            if isinstance(evidence, Exception):
                raise evidence
            return evidence

        return continuity.run_once(
            self.dir, NOW + minute * 60, unanswered=lambda: waiting, usage=lambda: {"verdict": "normal"},
            running=lambda: True, activity_files=lambda: files, refresh=lambda: "r", blocker=lambda: None,
            restart=lambda: self.restarts.append(minute) or True, alarm=lambda text: self.alarms.append((minute, text)) or True,
            brief=lambda d, n: 1, background=look, rotation_check=lambda dry: self.rotation_dry.append(dry) or ("wait", False))

    def run(self, until, evidence, start=10):
        return [self.go(m, evidence(m)) for m in range(start, until + 1, 5)]


@pytest.fixture
def driver(tmp_path, monkeypatch):
    return Driver(tmp_path, monkeypatch)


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


def test_endless_work_alarms_after_two_hours_and_ends_after_two_and_a_half(driver):
    """A forgotten server: it uses CPU for ever."""
    driver.due().run(150, gate)
    assert [m for m, _ in driver.alarms] == [120] and "background work" in driver.alarms[0][1]
    assert driver.restarts == [150]


@pytest.mark.parametrize("every", [5, 40, 100])
@pytest.mark.parametrize("evidence", [gate, hung, lambda m: Evidence(agents=1)])
@pytest.mark.parametrize("writer", ["sub", "queued"])
def test_writes_by_others_do_not_renew_the_hold(driver, writer, evidence, every):
    """The main turn hangs while a subagent writes, or a monitor queues an event, now and then."""
    driver.due()
    for m in range(10, 151, 5):
        setattr(driver, writer, m - m % every)
        driver.go(m, evidence(m))
    assert driver.restarts and driver.restarts[0] <= 150
    assert driver.restarts[0] < 120 or [m for m, _ in driver.alarms] == [120]


def test_a_main_session_that_waits_for_long_agents_is_left_alone(driver):
    """The longest completed agent run on record is 135 min; the session writes nothing while it waits."""
    driver.due()
    for m in range(10, 140, 5):
        driver.sub = m - 3
        driver.go(m, gate(m))
    driver.wrote = 140
    driver.go(140, gate(140))
    assert driver.restarts == []


def test_a_session_that_only_ever_waits_is_reported(driver):
    """Alive, but its due item stays unclaimed behind background work for hours."""
    driver.due()
    for m in range(10, 600, 5):
        driver.wrote = m - m % 60
        driver.go(m, gate(m))
    assert driver.restarts == [] and len(driver.alarms) == 1 and 240 <= driver.alarms[0][0] <= 300


@pytest.mark.parametrize("evidence", [gate, hung])
def test_an_owner_message_is_not_held_by_a_hung_main_turn(driver, evidence):
    """It came at minute 2 and the main session wrote nothing after it, but a subagent goes on writing."""
    driver.due().wrote = 2
    for m in range(10, 40, 5):
        driver.sub = m - 1
        driver.go(m, evidence(m), SimpleNamespace(key="7", age_min=m - 2))
    assert driver.restarts == [35]


def test_an_owner_message_is_held_for_45_minutes_when_the_session_wrote_after_it(driver):
    for m in range(10, 60, 5):
        driver.wrote = 0 if m < 25 else 25
        driver.go(m, gate(m), SimpleNamespace(key="7", age_min=m))
    assert driver.restarts == [45]


def test_a_gap_in_message_ids_is_not_a_waiting_message(driver):
    for m in range(10, 60, 5):
        driver.go(m, gate(m), SimpleNamespace(key="gap:1:3-8", age_min=m))
    assert driver.restarts == []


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


def test_an_old_owner_message_waits_until_the_session_was_silent_for_a_quarter_of_an_hour(driver):
    for m in range(10, 20, 5):
        driver.go(m, gate(m), SimpleNamespace(key="7", age_min=600))
    assert driver.restarts == [15]


def sample(**changes):
    return {"background": {"at": NOW + 300, "progress_at": NOW, "cpu": {"7": 1.0}, **changes}}


@pytest.mark.parametrize("damaged", [
    [], "x", 7, None, {"background": []}, sample(at="x"), sample(cpu={"7": "x"}), sample(cpu={"7": None}), sample(cpu=[1]),
    sample(cpu={"7": float("nan")}), sample(progress_at=float("inf")), sample(progress_at=NOW + 1e9),
    {"nudges": "x"}, {"nudges": ["x", None]}, {"nudges": [NOW + 1e9]}, {"rotation_restarts": 5},
    {"background_item": {"id": 1, "since": "x"}, "stall_busy_at": NOW + 1e9, "last_alarm_at": NOW + 1e9},
])
def test_a_damaged_state_file_counts_as_missing(driver, damaged):
    driver.due()
    driver.dir.mkdir(exist_ok=True)
    (driver.dir / "continuity.state.json").write_text(json.dumps(damaged))
    assert "background-" in driver.go(10, hung(10))
    driver.run(45, hung, start=15)
    assert driver.restarts == [45]


def test_a_damaged_state_file_does_not_silence_the_alarm(driver):
    driver.due()
    driver.dir.mkdir(exist_ok=True)
    (driver.dir / "continuity.state.json").write_text(json.dumps({"stall_busy_at": NOW + 1e9, "last_alarm_at": NOW + 1e9}))
    driver.run(120, gate, start=95)
    assert len(driver.alarms) == 1


@pytest.mark.parametrize("apart, nudged", [(20, 60), (60, 120)])
def test_passes_far_apart_still_find_a_hung_command(driver, apart, nudged):
    driver.due()
    for m in range(apart, nudged + 1, apart):
        driver.go(m, hung(m))
    assert driver.restarts == [nudged]


def test_passes_far_apart_still_see_a_working_gate(driver):
    driver.due()
    lines = [driver.go(m, gate(m)) for m in range(20, 121, 20)]
    assert driver.restarts == [] and "background-working" in lines[-1]


def test_a_slow_wait_loop_is_not_progress_however_long_the_gap(driver):
    driver.due()
    for m in range(20, 61, 20):  # 0.1 s of CPU in 5 minutes
        driver.go(m, Evidence(shells=1, cpu={"7": m * 0.02 * 1.2}))
    assert driver.restarts == [60]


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
    monkeypatch.setattr(background, "_finished_children_s", lambda pid: 0.0)  # the PIDs below are made up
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


def test_cpu_of_finished_children_counts_for_their_parent(session, tmp_path, monkeypatch):
    monkeypatch.setattr(background, "_finished_children_s", lambda pid: {70: 40.0}.get(pid, 0.0))
    assert gather(NOW, ps("70 54 15:00 0:00.10 /bin/zsh", "71 70 00:01 0:00.50 python3.12"), session[0], tmp_path).cpu \
        == {"70": 40.1, "71": 0.5}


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
def test_real_processes_a_busy_command_is_told_from_a_hung_one(session, tmp_path, monkeypatch):
    """Stand-ins started here: sh (the job) > zsh (claude) > zsh (a command)."""
    monkeypatch.setattr(background, "_finished_children_s", finished_children_s)

    def evidence(command, expected):
        inner = f"/bin/zsh -c '{command}; true' & wait"
        job = subprocess.Popen(["/bin/sh", "-c", f'/bin/zsh -c "{inner}"; true'], start_new_session=True)

        def run(cmd, *a, **k):
            if cmd[0] == "launchctl":
                return 0, f"PID\tStatus\tLabel\n{job.pid}\t0\t{service.CHANNEL_LABEL}\n", ""
            return 0, subprocess.run(cmd, capture_output=True, text=True).stdout, ""

        def judged(first, second):
            state = {}
            background.check(first, NOW - 600, state, NOW)
            return background.check(second, NOW - 600, state, NOW + 300)[0]

        # On a loaded machine the command starts late and gets little CPU: wait for what it does, not a fixed time.
        deadline = time.monotonic() + 120
        try:
            time.sleep(0.7)
            while (first := gather(None, run, session[0], tmp_path)).shells != 1 and time.monotonic() < deadline:
                time.sleep(0.1)
            time.sleep(3)
            second = gather(None, run, session[0], tmp_path)
            while expected == "working" and judged(first, second) != expected and time.monotonic() < deadline:
                time.sleep(0.5)
                second = gather(None, run, session[0], tmp_path)
            return first, second, judged(first, second)
        finally:
            os.killpg(job.pid, 9)
            job.wait()

    many_short = "while true; do /usr/bin/perl -e \\\"for(1..3000000){}\\\"; done"
    for command, expected in (("while true; do :; done", "working"), ("sleep 30", "quiet"), (many_short, "working")):
        first, second, verdict = evidence(command, expected)
        assert first.shells == second.shells == 1
        assert verdict == expected


# -- transcripts whose last turn lies far back ------------------------------------------------------------

MB = 1024 * 1024


def event(t, size=1000):
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(t), "content": "x" * size}


def write(path, *records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


def turn(t, kind="assistant", size=0, **more):
    return {"type": kind, "timestamp": iso(t), "message": {"stop_reason": "tool_use", "content": "x" * size}, **more}


@pytest.fixture
def main(tmp_path):
    return lambda *records: write(tmp_path / "s.jsonl", {"type": "agent-setting", "agentSetting": "cimcime"}, *records)


@pytest.mark.parametrize("after", [
    pytest.param([event(NOW + i) for i in range(1500)], id="many-events"),
    pytest.param([event(NOW + 60, 2 * MB)], id="one-long-event"),
])
def test_the_last_turn_is_found_before_a_long_tail(main, tmp_path, after):
    """Events queued for a hung turn pile up behind it; the file's mtime would renew the clock for ever."""
    main(turn(NOW - 9000), turn(NOW - 7200), *after)
    assert background.main_write_at(tmp_path) == NOW - 7200


def test_a_last_turn_longer_than_the_first_read_is_found(main, tmp_path):
    """A picture in a tool result makes one line of megabytes."""
    main(turn(NOW - 9000), turn(NOW - 7200, "user", 3 * MB))
    assert background.main_write_at(tmp_path) == NOW - 7200


def test_a_quoted_turn_is_not_a_turn(main, tmp_path):
    main(turn(NOW - 7200), {**event(NOW), "content": json.dumps(turn(NOW))})
    assert background.main_write_at(tmp_path) == NOW - 7200


def test_the_search_stops_at_a_limit_with_the_oldest_time_seen(main, tmp_path, monkeypatch):
    """The turn is at least that old; the mtime (now) would say the session has just written."""
    monkeypatch.setattr(background, "_SCAN_MAX", MB)
    main(turn(NOW - 7200), *[event(NOW - 6000 + i) for i in range(5000)])
    found = background.main_write_at(tmp_path)
    assert NOW - 6000 < found < NOW - 6000 + 4500


def test_a_normal_transcript_costs_one_read_of_its_end(main, tmp_path, monkeypatch):
    path = main(*[turn(NOW - 9000 + i, size=1000) for i in range(3000)])
    lines = list(background._lines_backwards(path, reads := []))
    assert len(lines) == 3001 and len(reads) > 1
    lazy = background._lines_backwards(path, reads := [])
    assert json.loads(next(lazy))["timestamp"] == iso(NOW - 9000 + 2999) and reads == [background._CHUNK]


@pytest.mark.parametrize("last, finished", [
    (turn(NOW, message={"stop_reason": "end_turn"}), True),
    (turn(NOW, "user", toolUseResult={"message": "Report delivered to the caller"}), True),
    (turn(NOW), False),
])
def test_a_finished_agent_is_known_before_a_long_tail(tmp_path, last, finished):
    path = write(tmp_path / "agent.jsonl", turn(NOW - 60), last, event(NOW, 2 * MB))
    assert background._finished(path) is finished


def test_an_agent_whose_last_turn_is_out_of_reach_counts_as_running(tmp_path, monkeypatch):
    monkeypatch.setattr(background, "_SCAN_MAX", MB)
    done = turn(NOW, message={"stop_reason": "end_turn"})
    assert background._finished(write(tmp_path / "agent.jsonl", done, event(NOW, 3 * MB))) is False


@pytest.mark.parametrize("text, lines", [("", []), ("a", ["a"]), ("a\n", ["a"]), ("a\nb", ["b", "a"]), ("\n\na\n\nbcdefg\n", ["bcdefg", "a"])])
@pytest.mark.parametrize("chunk", [1, 2, 3, 100])
def test_lines_backwards_at_every_chunk_border(tmp_path, monkeypatch, text, lines, chunk):
    monkeypatch.setattr(background, "_CHUNK", chunk)
    (tmp_path / "f").write_text(text)
    assert [x.decode() for x in background._lines_backwards(tmp_path / "f")] == lines
