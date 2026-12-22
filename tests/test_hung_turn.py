"""A hung turn keeps its spinner writing to the terminal log: that must not hide it (PR #262 review)."""
import os

import pytest

from cimcime import continuity
from cimcime.workqueue import WorkQueue

NOW = 1_800_000_000.0
PASS = 300


class Session:
    def __init__(self, tmp_path):
        self.dir = tmp_path / "state"
        WorkQueue(self.dir).add("work", now=NOW, not_before=NOW)
        self.main, self.terminal = tmp_path / "s.jsonl", tmp_path / "channel.out"
        self.restarts, self.alarms, self.restart_ok, self.usage = [], [], True, {"verdict": "normal"}

    def go(self, minute, transcript, terminal=None):
        """One pass `minute` minutes in; the files were last written at the given minutes."""
        now = NOW + minute * 60
        for f, at in ((self.main, transcript), (self.terminal, minute if terminal is None else terminal)):
            f.write_text("x")
            os.utime(f, (NOW + at * 60,) * 2)

        def restart():
            self.restarts.append(minute)
            return self.restart_ok

        return continuity.run_once(
            self.dir, now, unanswered=lambda: None, usage=lambda: self.usage, running=lambda: True,
            activity_files=lambda: [self.terminal, self.main], restart=restart, refresh=lambda: "r",
            alarm=lambda text: self.alarms.append(text) or True, blocker=lambda: None, brief=lambda d, n: 1)


@pytest.fixture
def session(tmp_path):
    return Session(tmp_path)


def test_a_hung_turn_is_restarted_although_its_spinner_runs(session):
    lines = [session.go(m, transcript=0) for m in range(0, 20, 5)]
    assert session.restarts == [15]
    assert "reason=busy idle_min=0" in lines[2] and "transcript_idle_min=10" in lines[2]
    assert "decision=nudge" in lines[3] and "idle_min=15 terminal_idle_min=0" in lines[3]


def test_the_longest_foreground_call_is_left_alone(session):
    """A 10 minute Bash call, seen by a pass right before its result is written."""
    for m in (5, 9, 10, 11):
        assert "reason=busy" in session.go(m, transcript=0)
    session.go(15, transcript=11)
    assert session.restarts == [] and session.alarms == []


def test_waiting_for_agents_that_write_their_transcripts_is_busy(session):
    """activity_files returns the newest transcript, subagents included."""
    for m in range(0, 180, 5):
        assert "reason=busy" in session.go(m, transcript=m - 9 if m >= 9 else 0)
    assert session.restarts == [] and session.alarms == []


def test_subagent_transcripts_are_activity(tmp_path, monkeypatch):
    from cimcime import watchdog

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    root = tmp_path / ".claude" / "projects" / "-work"
    agent = root / "sid" / "subagents" / "agent-1.jsonl"
    agent.parent.mkdir(parents=True)
    for f, t in ((root / "sid.jsonl", NOW - 3600), (agent, NOW)):
        f.write_text("{}")
        os.utime(f, (t, t))
    from pathlib import Path
    assert watchdog.activity_files([], Path("/work")) == [agent]


def test_terminal_output_never_resets_the_stall_clock(session, monkeypatch):
    """Even with a limit that keeps the hung turn busy, the owner hears about the waiting work."""
    monkeypatch.setenv("CIMCIME_TERMINAL_BUSY_MIN", "600")
    for m in range(0, 45, 5):
        session.go(m, transcript=0)
    assert session.restarts == [] and len(session.alarms) == 1


def test_stale_usage_does_not_let_the_spinner_reset_the_clock_either(session):
    session.usage = {"verdict": "unknown"}
    session.restart_ok = False
    for m in range(0, 60, 5):
        session.go(m, transcript=0)
    assert session.restarts[0] == 30 and len(session.alarms) == 1


def test_a_silent_terminal_changes_nothing(session):
    assert "decision=nudge" in session.go(10, transcript=0, terminal=0)


@pytest.mark.parametrize("env, toml, want", [
    (None, {}, 15), (None, {"continuity": {"terminal_busy_min": 25}}, 25), ("40", {"continuity": {"terminal_busy_min": 25}}, 40),
    ("x", {}, 15), ("nan", {}, 15), ("inf", {}, 15), ("-1", {}, 15), (None, {"continuity": 3}, 15),
])
def test_the_limit_is_configurable_and_a_bad_value_keeps_the_default(monkeypatch, env, toml, want):
    monkeypatch.delenv("CIMCIME_TERMINAL_BUSY_MIN", raising=False)
    if env is not None:
        monkeypatch.setenv("CIMCIME_TERMINAL_BUSY_MIN", env)
    monkeypatch.setattr("cimcime.config.load_config", lambda: toml)
    assert continuity.terminal_busy_min() == want
