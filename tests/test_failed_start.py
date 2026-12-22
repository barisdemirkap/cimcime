"""Nudges that bring no session up must escalate, not repeat (2026-12-21: 16 restarts in 6 h, all hanging on
a macOS dialog)."""
import json
import os
import stat
import sys

import pytest

from cimcime import continuity, startcheck
from cimcime.workqueue import WorkQueue

NOW = 1_800_000_000.0
PASS = 300


class Host:
    """A service whose restarts never write a transcript unless `heals` is set."""

    def __init__(self, tmp_path):
        self.dir = tmp_path / "state"
        WorkQueue(self.dir).add("work", now=NOW - 100)
        self.transcript = tmp_path / "s.jsonl"
        self.terminal = tmp_path / "channel.out"
        self.write(self.transcript, NOW - 3600)
        self.restarts, self.alarms, self.why, self.alarm_ok = [], [], None, True

    @staticmethod
    def write(path, t):
        path.write_text("x")
        os.utime(path, (t, t))

    def go(self, now, **kw):
        def alarm(text):
            self.alarms.append(text)
            return self.alarm_ok

        def restart():
            self.restarts.append(now)
            return True

        return continuity.run_once(
            self.dir, now, unanswered=lambda: None, usage=lambda: {"verdict": "normal"}, running=lambda: True,
            activity_files=lambda: [f for f in (self.terminal, self.transcript) if f.exists()],
            restart=restart, alarm=alarm, blocker=lambda: self.why, brief=lambda d, n: 1, **kw)

    def hours(self, h, start=NOW):
        return [self.go(start + i * PASS) for i in range(int(h * 3600 / PASS))]

    def state(self):
        return json.loads((self.dir / "continuity.state.json").read_text())


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_blocked_claude_is_restarted_once_then_the_owner_is_told_why(host):
    host.why = startcheck.MACOS_APPROVAL
    lines = host.hours(5.5)
    assert len(host.restarts) == 1  # was 16 in 6 h
    assert any("decision=skip reason=start-blocked:macos-approval failed_nudges=1" in x for x in lines)
    assert len(host.alarms) == 1 and "press Open" in host.alarms[0]
    assert host.state()["start_failure"]["why"] == "macos-approval"


def test_alarm_repeats_after_the_gap_and_a_failed_send_is_retried(host):
    host.why, host.alarm_ok = "claude-hangs", False
    host.hours(1)
    # A failed start alarm leaves the stall alarm free to try as well; both are retried.
    assert sum("not running" in a for a in host.alarms) > 1
    host.alarm_ok, host.alarms = True, []
    host.hours(7, NOW + 3600)
    assert sum("not running" in a for a in host.alarms) == 2


def test_startable_claude_without_a_session_slows_down_to_one_restart_an_hour(host):
    lines = host.hours(6)
    first = [t for t in host.restarts if t - NOW < 3600]
    assert len(first) == continuity.FAILED_STARTS_MAX
    assert len(host.restarts) <= continuity.FAILED_STARTS_MAX + 6
    assert all(b - a >= 3600 for a, b in zip(host.restarts[2:], host.restarts[3:]))
    assert any("start-failed:session-never-started" in x for x in lines)
    assert sum("not running" in a for a in host.alarms) == 1


def test_terminal_output_alone_is_not_a_session(host):
    host.go(NOW)
    host.write(host.terminal, NOW + 60)  # a dialog drawn on the terminal
    assert continuity.failed_starts([NOW], [host.terminal, host.transcript], NOW + 1500) == 1
    assert continuity.failed_starts([NOW], [host.terminal], NOW + 1500) == 0  # no transcript: unknown


def test_recovery_clears_the_failure_and_rearms_the_alarm(host):
    host.why = startcheck.MACOS_APPROVAL
    host.hours(1)
    assert "start_alarm_at" in host.state()
    host.write(host.transcript, NOW + 3600)  # approved: the waiting process went on by itself
    host.why = None
    assert "busy" in host.go(NOW + 3700)
    assert not {"start_failure", "start_alarm_at"} & set(host.state())


def test_a_normal_nudge_never_probes(host):
    def probe():
        raise AssertionError("probed")

    host.go(NOW)
    host.write(host.transcript, NOW + 60)
    line = continuity.run_once(
        host.dir, NOW + 7200, unanswered=lambda: None, usage=lambda: {"verdict": "normal"}, running=lambda: True,
        activity_files=lambda: [host.transcript], restart=lambda: True, alarm=lambda t: True, blocker=probe,
        brief=lambda d, n: 1)
    assert "decision=nudge" in line and "start-probe" not in line


def test_a_crashing_probe_never_stops_the_driver(host):
    def probe():
        raise RuntimeError

    host.go(NOW)
    host.why = None
    line = continuity.run_once(
        host.dir, NOW + 1500, unanswered=lambda: None, usage=lambda: {"verdict": "normal"}, running=lambda: True,
        activity_files=lambda: [host.transcript], restart=lambda: True, alarm=lambda t: True, blocker=probe,
        brief=lambda d, n: 1)
    assert "decision=nudge" in line and "start-probe=error:RuntimeError" in line


def test_no_rotation_restart_after_a_failed_start(host):
    host.why = startcheck.MACOS_APPROVAL
    host.go(NOW)

    def rotate(dry):
        raise AssertionError("rotation ran")

    assert "start-blocked" in host.go(NOW + 1500, rotation_check=rotate)


# --- the probe ----------------------------------------------------------------------------------------

def _script(tmp_path, body):
    p = tmp_path / "claude"
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


@pytest.mark.skipif(sys.platform == "win32", reason="shell script")
def test_probe_outcomes(tmp_path, monkeypatch):
    assert startcheck.start_blocker(_script(tmp_path, "exit 0")) is None
    assert startcheck.start_blocker(_script(tmp_path, "exit 3")) == "claude-exits-3"
    hang = _script(tmp_path, "exec sleep 30")
    monkeypatch.setattr(startcheck, "quarantine_unapproved", lambda b: False)
    assert startcheck.start_blocker(hang, timeout=0.5) == "claude-hangs"
    monkeypatch.setattr(startcheck, "quarantine_unapproved", lambda b: True)
    assert startcheck.start_blocker(hang, timeout=0.5) == startcheck.MACOS_APPROVAL
    assert startcheck.start_blocker(str(tmp_path / "nope")) == "claude-unrunnable"
    monkeypatch.setattr(startcheck.shutil, "which", lambda n: None)
    with pytest.raises(FileNotFoundError):  # the driver then restarts as before
        startcheck.start_blocker()


@pytest.mark.parametrize("out,rc,expected", [
    ("0181;6b266cac;;ID", 0, True), ("01c1;6b266cac;;ID", 0, False), ("", 1, False), ("junk", 0, False)])
def test_quarantine_flag(monkeypatch, out, rc, expected):
    monkeypatch.setattr(startcheck.sys, "platform", "darwin")
    monkeypatch.setattr(startcheck.subprocess, "run",
                        lambda *a, **k: startcheck.subprocess.CompletedProcess(a, rc, out, ""))
    assert startcheck.quarantine_unapproved("/x/claude") is expected
