"""claude can exit while the service shell lives on: the shell must end with it, and the watchdog must notice
when it does not. Only stand-in processes started here are signalled."""
import json
import os
import plistlib
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cimcime import service, startcheck, watchdog

sessionless_shell = startcheck.sessionless_shell  # conftest replaces these for every other test
session_age_s = startcheck.session_age_s
job = startcheck.job

TEMPLATE = Path(__file__).parent.parent / "scripts" / "com.cimcime.telegram-channel.plist"
SHELL = "/bin/sh"


def unit_command(claude):
    """The shell command launchd reads from the template, with the installer's placeholders filled in."""
    text = re.sub(r"<!--.*?-->", "", TEMPLATE.read_text(encoding="utf-8"), flags=re.S)
    args = plistlib.loads(text.encode())["ProgramArguments"]
    assert args[:2] == [SHELL, "-c"] and len(args) == 3
    return args[2].replace("CLAUDE_BIN_PATH", str(claude)).replace("SETTINGS_JSON", '{"a":true}').replace("MEMORY_ARGS", "")


def children(pid):
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True).stdout
    rows = [line.split(None, 2) for line in out.splitlines()]
    return {int(p): Path(c).name for p, pp, c in rows if int(pp) == pid}


def wait_for(probe):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if found := probe():
            return found
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.mark.skipif(sys.platform != "darwin", reason="the unit is a launchd job")
@pytest.mark.parametrize("end", ["exit", "claude-killed", "script-killed"])
def test_the_job_ends_with_claude_and_takes_only_its_own_tail(tmp_path, end):
    claude, pidfile = tmp_path / "claude", tmp_path / "pid"
    claude.write_text(f'#!/bin/sh\necho "$$ $PPID" > "{pidfile}.new"; mv "{pidfile}.new" "{pidfile}"\n'
                      f'printf "%s\\n" "$@" > "{tmp_path}/args"\n' + ("sleep 1; exit 3\n" if end == "exit" else "exec sleep 30\n"))
    claude.chmod(0o755)
    other = subprocess.Popen(["tail", "-f", "/dev/null"])
    job = subprocess.Popen([SHELL, "-c", unit_command(claude)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        own, script = map(int, wait_for(lambda: pidfile.exists() and pidfile.read_text()).split())
        tail = wait_for(lambda: [p for p, name in children(job.pid).items() if name == "tail"])[0]
        if end != "exit":
            os.kill(own if end == "claude-killed" else script, signal.SIGKILL)
        rc = job.wait(10)
        # launchd must see the crash: claude's own status, or script's when that is what died.
        assert rc == 3 if end == "exit" else rc == 137 if end == "script-killed" else rc != 0
        assert other.poll() is None
        with pytest.raises(ProcessLookupError):
            os.kill(tail, 0)
        args = (tmp_path / "args").read_text().splitlines()
        assert args[-1] == service.STARTUP_PROMPT and '{"a":true}' in args
    finally:
        other.kill()
        other.wait()
        if job.poll() is None:
            os.killpg(job.pid, signal.SIGKILL)
            job.wait()


# --- watchdog, the second line -------------------------------------------------------------------

NOW = 1_800_000_000.0


def table(*rows, pid="50", rc=0):
    def run(cmd, *a, **k):
        if cmd[0] == "launchctl":
            return 0, f"PID\tStatus\tLabel\n{pid}\t0\t{service.CHANNEL_LABEL}\n", ""
        return rc, "".join(f"{r}\n" for r in ("50 1 10:00 /bin/sh", "51 50 10:00 tail", "90 1 03:00 /x/claude", *rows)), ""
    return run


SUBSHELL = ("52 50 10:00 /bin/sh", "53 52 10:00 /usr/bin/script")


@pytest.mark.parametrize("runner, dead_pid", [
    (table(), 50), (table(*SUBSHELL), 50),
    (table(*SUBSHELL, "54 53 10:00 /opt/homebrew/bin/claude"), None),
    (table("53 50 10:00 /usr/bin/script", "54 53 10:00 claude"), None),  # the unit before this change
    (table(*SUBSHELL, "54 53 10:00 2.1.352"), None),  # a renamed binary is not a dead one
    (table(pid="-"), None), (table(rc=1), None),  # no job / unreadable: the other checks decide
])
def test_sessionless_shell(runner, dead_pid):
    assert sessionless_shell(runner) == dead_pid


class Dog:
    """One watchdog pass a minute."""

    def __init__(self, monkeypatch, tmp_path):
        self.t, self.dead, self.pid, self.heals, self.restart_ok = 0, True, 50, False, True
        self.restarts, self.alerts = [], []
        monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path))
        self.state = tmp_path / "logs" / "stuck.state.json"
        monkeypatch.setattr(watchdog.service, "is_running", lambda: True)
        monkeypatch.setattr(watchdog.service, "restart", self.restart)
        monkeypatch.setattr(startcheck, "sessionless_shell", lambda: self.pid if self.dead else None)
        monkeypatch.setattr(watchdog.time, "time", lambda: NOW + self.t * 60)
        monkeypatch.setattr(watchdog, "read_token", lambda: "t")
        monkeypatch.setattr(watchdog, "owner_chat_id", lambda: "1")
        monkeypatch.setattr(watchdog, "send_alert", lambda token, chat, text: self.alerts.append(self.t) or True)

    def restart(self):
        self.restarts.append(self.t)
        self.pid += self.restart_ok
        self.dead = self.dead and not self.heals
        return self.restart_ok

    def minutes(self, n):
        lines = []
        for _ in range(n):
            lines.append(watchdog.run_once())
            self.t += 1
        return lines


@pytest.fixture
def dog(monkeypatch, tmp_path):
    return Dog(monkeypatch, tmp_path)


def test_a_dead_claude_is_restarted_after_the_grace_only(dog):
    dog.heals = True
    lines = dog.minutes(10)
    assert dog.restarts == [3] and dog.alerts == []
    assert "service=no-claude" in lines[0] and "service=restarted" in lines[3] and "service=ok" in lines[4]


def test_a_start_in_progress_is_left_alone(dog):
    dog.minutes(2)
    dog.dead = False
    dog.minutes(1)
    dog.dead = True  # the count starts again
    dog.minutes(3)
    assert dog.restarts == []


def test_a_new_shell_gets_its_own_grace(dog):
    dog.minutes(2)
    dog.pid = 99
    dog.minutes(3)
    assert dog.restarts == []


def test_restarts_that_do_not_help_are_bounded_and_the_owner_hears_once(dog):
    dog.minutes(180)
    assert dog.restarts == [3, 63, 123]
    assert len(dog.alerts) == 1 and dog.alerts[0] <= 10


def test_a_claude_that_comes_up_and_dies_again_cannot_loop(dog):
    dog.heals = True
    for _ in range(12):  # dead for 4 min, alive for 1
        dog.dead = True
        dog.minutes(4)
        dog.dead = False
        dog.minutes(1)
    assert len(dog.restarts) == 1


def test_a_failed_restart_is_retried_and_reported(dog):
    dog.restart_ok = False
    dog.minutes(6)
    assert dog.restarts == [3, 4, 5] and len(dog.alerts) == 1


def test_a_broken_check_never_stops_the_watchdog(dog, monkeypatch):
    monkeypatch.setattr(startcheck, "sessionless_shell", lambda: 1 / 0)
    assert "service=ok" in dog.minutes(1)[0] and dog.restarts == []


def test_garbage_state_is_ignored(dog):
    dog.state.parent.mkdir(parents=True)
    dog.state.write_text(json.dumps({"no_claude": "x", "no_claude_restart_at": "y"}))
    dog.minutes(4)
    assert dog.restarts == [3]


# --- a claude that never stays up ----------------------------------------------------------------

@pytest.mark.parametrize("runner, age", [
    (table(*SUBSHELL, "54 53 10:00 /opt/homebrew/bin/claude"), 600),
    (table(*SUBSHELL, "54 53 01:30 2.1.352", "55 54 00:04 zsh"), 90),  # a renamed binary is a session too
    (table(*SUBSHELL), 0), (table(pid="-"), 0),  # no claude, no job
    (table(rc=1), None), (lambda cmd, *a, **k: (1, "", ""), None),  # ps / launchctl unreadable
])
def test_session_age(monkeypatch, runner, age):
    monkeypatch.setattr(startcheck.sys, "platform", "darwin")
    assert session_age_s(runner) == age


class Crash(Dog):
    """`age` is the age of claude at each pass: a number, None (unreadable) or a function of the minute."""

    def __init__(self, monkeypatch, tmp_path):
        super().__init__(monkeypatch, tmp_path)
        self.dead, self.age, self.up, self.loaded = False, 600, True, True
        self.texts = []
        monkeypatch.setattr(startcheck, "job", lambda: (self.loaded, self.pid if self.up else None))
        monkeypatch.setattr(watchdog, "send_alert",
                            lambda token, chat, text: self.texts.append(text) or self.alerts.append(self.t) or True)
        monkeypatch.setattr(startcheck, "session_age_s", lambda: self.age)
        monkeypatch.setattr(watchdog.service, "is_running", lambda: self.up)

    def crash_loop(self, n, visible_pid):
        """launchd starts a new job about every 10 s; a pass sees its short-lived shell, or no PID at all."""
        lines = []
        for i in range(n):  # with a PID, every other pass finds the shell between claude's exit and its own
            self.dead, self.up, self.pid = visible_pid and i % 2 == 0, visible_pid, self.pid + 6
            self.age = 3 if visible_pid and not self.dead else 0
            lines += self.minutes(1)
        return lines

    def lives(self, seconds, n):
        """Each claude lives for `seconds` and launchd starts the next one 10 s later."""
        start, first = self.t, self.pid + 1
        for _ in range(n):
            i, age = divmod((self.t - start) * 60, seconds + 10)
            self.pid, self.up, self.age = first + i, age < seconds, age if age < seconds else 0
            self.minutes(1)

    def healthy(self, n):
        self.age, self.up, self.dead = 600, True, False
        return self.minutes(n)


@pytest.fixture
def crash(monkeypatch, tmp_path):
    c = Crash(monkeypatch, tmp_path)
    c.healthy(1)
    return c


def test_a_crash_loop_with_a_new_shell_each_pass_alerts_once_and_restarts_nothing(crash):
    lines = crash.crash_loop(60, visible_pid=True)
    assert crash.restarts == [] and crash.alerts == [10]
    assert "service=no-stable-claude" in lines[-1]


def test_a_crash_loop_without_a_pid_has_bounded_kickstarts_and_one_alert(crash):
    lines = crash.crash_loop(180, visible_pid=False)
    assert crash.restarts == [1, 2, 3, 63, 123] and crash.alerts == [10]
    assert "service=down" in lines[5]


def test_a_mixed_crash_loop_alerts_once(crash):
    for i in range(60):
        crash.crash_loop(1, visible_pid=i % 2 == 0)
    assert len(crash.alerts) == 1 and len(crash.restarts) == 3


def test_the_next_outage_alerts_again(crash):
    crash.crash_loop(20, visible_pid=False)
    crash.healthy(2)
    crash.crash_loop(20, visible_pid=False)
    assert len(crash.alerts) == 2 and len(crash.restarts) == 6


def test_a_failing_kickstart_is_one_alert_too(crash):
    crash.restart_ok = False
    crash.crash_loop(60, visible_pid=False)
    assert len(crash.alerts) == 1 and len(crash.restarts) == 3


def test_a_deploy_or_restart_is_not_an_outage(crash):
    crash.crash_loop(2, visible_pid=False)
    crash.crash_loop(6, visible_pid=True)
    crash.healthy(20)
    assert crash.alerts == []


def test_a_mac_that_slept_starts_counting_again(crash):
    crash.crash_loop(5, visible_pid=True)
    crash.t += 600
    crash.crash_loop(9, visible_pid=True)  # still starting after the wake-up
    assert crash.alerts == []
    crash.crash_loop(3, visible_pid=True)
    assert len(crash.alerts) == 1


def test_an_unreadable_process_list_is_not_an_outage(crash):
    crash.age = None
    crash.minutes(60)
    assert crash.alerts == [] and crash.restarts == []


def test_an_alert_that_could_not_be_sent_is_tried_again(crash, monkeypatch):
    tries = []
    monkeypatch.setattr(watchdog, "send_alert", lambda *a: tries.append(crash.t) or len(tries) > 2)
    crash.crash_loop(30, visible_pid=True)
    assert tries == [10, 11, 12]


def test_garbage_in_the_outage_state_is_ignored(crash):
    crash.state.write_text(json.dumps({"claude_ok_at": "x", "watch_at": [], "kickstarts": "y"}))
    crash.crash_loop(20, visible_pid=False)
    assert len(crash.alerts) == 1 and len(crash.restarts) == 3


@pytest.mark.parametrize("seconds", [62, 66, 70, 90, 105, 120, 180, 240])
def test_a_claude_that_dies_after_a_minute_or_more_is_one_alert(crash, seconds):
    crash.lives(seconds, 240)
    assert len(crash.alerts) == 1 and crash.alerts[0] <= 30
    assert "stopped" in crash.texts[0] and "launchd keeps trying" in crash.texts[0]


def test_the_outage_is_over_when_a_claude_has_stayed_up_for_ten_minutes(crash):
    crash.lives(100, 30)
    crash.age, crash.up = 120, True
    crash.minutes(5)
    crash.lives(100, 30)
    assert len(crash.alerts) == 1
    crash.healthy(2)
    crash.lives(100, 30)
    assert len(crash.alerts) == 2


def restarts_at(crash, minutes, until):
    """Planned restarts at these minutes, everything healthy in between."""
    started = -60
    for m in range(until):
        if m in minutes:
            crash.pid, started = crash.pid + 1, m
        crash.age, crash.up = (m - started) * 60, True
        crash.minutes(1)


@pytest.mark.parametrize("minutes", [
    (5,), (5, 8, 12, 20),  # the most in half an hour 11-05..12-22 was 4
    (5, 6, 7, 8, 9, 10, 11, 12),  # a deploy that is repeated
    tuple(range(5, 180, 12)),
])
def test_planned_restarts_are_not_an_outage(crash, minutes):
    restarts_at(crash, minutes, 180)
    assert crash.alerts == []


def test_starts_before_and_after_a_sleep_are_not_added_up(crash):
    for _ in range(12):  # the Mac wakes for two minutes at a time, each time with a new claude
        crash.pid, crash.age, crash.up = crash.pid + 1, 60, True
        crash.minutes(2)
        crash.t += 5
    assert crash.alerts == []


def test_without_an_age_an_outage_ends_after_ten_minutes_up(crash):
    """Other systems than macOS."""
    crash.restart_ok = False
    crash.age = None
    for up in (False, True, False):
        crash.up = up
        crash.minutes(5)
    assert len(crash.alerts) == 1
    crash.up = True
    crash.minutes(12)
    crash.up = False
    crash.minutes(5)
    assert len(crash.alerts) == 2


def test_an_unloaded_job_is_not_said_to_be_retried(crash):
    crash.loaded = False
    crash.crash_loop(30, visible_pid=False)
    assert len(crash.texts) == 1 and "keeps trying" not in crash.texts[0] and "not loaded" in crash.texts[0]


def test_a_failed_restart_of_an_unloaded_job_says_so(crash):
    crash.loaded = crash.restart_ok = False
    crash.crash_loop(30, visible_pid=False)
    assert len(crash.texts) == 1 and "not loaded" in crash.texts[0]


@pytest.mark.parametrize("runner, state", [
    (table(), (True, 50)), (table(pid="-"), (True, None)),
    (lambda cmd, *a, **k: (0, "PID\tStatus\tLabel\n1\t0\tcom.other\n", ""), (False, None)),
    (lambda cmd, *a, **k: (1, "", ""), None),
])
def test_job(monkeypatch, runner, state):
    monkeypatch.setattr(startcheck.sys, "platform", "darwin")
    assert job(runner) == state
