"""The watchdog's restart for an unanswered message: not through live background work (for a limited time), and not
for a gap in the message ids alone."""
import json
import os
from datetime import datetime, timezone

import pytest

from cimcime import background, rotation, watchdog
from cimcime.background import Evidence

NOW = 1_800_000_000.0


class Dog:
    """A pass a minute. The owner's message came at minute 0 (`gap`: only its id is missing); the main session last
    wrote at minute `wrote`, anything else in the session at `other`."""

    def __init__(self, tmp_path, monkeypatch):
        self.t, self.wrote, self.other, self.gap, self.evidence = 0, 0, None, False, lambda m: Evidence()
        self.restarts, self.alerts, self.screen = [], [], "working"
        self.root = tmp_path / "root"
        self.root.mkdir()
        self.log = tmp_path / "term.out"
        self.state = tmp_path / "data" / "logs" / "stuck.state.json"
        self.state.parent.mkdir(parents=True)
        monkeypatch.setenv("CIMCIME_DATA_DIR", str(tmp_path / "data"))
        monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(self.root))
        monkeypatch.setattr(watchdog.time, "time", lambda: NOW + self.t * 60)
        monkeypatch.setattr(watchdog.service, "is_running", lambda: True)
        monkeypatch.setattr(watchdog.service, "restart", lambda: self.restarts.append(self.t) or True)
        monkeypatch.setattr(watchdog, "read_token", lambda: "t")
        monkeypatch.setattr(watchdog, "owner_chat_id", lambda: "1")
        monkeypatch.setattr(watchdog, "send_alert", lambda token, chat, text: self.alerts.append((self.t, text)) or True)
        monkeypatch.setattr(watchdog, "oldest_unanswered",
                            lambda db: watchdog.Unanswered("1", "gap:1:3-8" if self.gap else "7", self.t))
        monkeypatch.setattr(watchdog, "activity_files", lambda outs, workdir=None: [self.log, self.newest()])
        monkeypatch.setattr(rotation, "terminal_logs", lambda: [self.log])
        real = watchdog.stuck_signal
        monkeypatch.setattr(watchdog, "stuck_signal", lambda files: real(
            files, datetime.fromtimestamp(NOW + self.t * 60, timezone.utc)))
        monkeypatch.setattr(background, "gather", lambda *a, **k: self.evidence(self.t))

    def newest(self):
        return self.root / ("s.jsonl" if self.other is None or self.other < self.wrote else "other.jsonl.d/a.jsonl")

    def run(self, until):
        for self.t in range(self.t, until + 1):
            at = datetime.fromtimestamp(NOW + self.wrote * 60, timezone.utc).isoformat()
            main, other = self.root / "s.jsonl", self.root / "other.jsonl.d" / "a.jsonl"
            main.write_text('{"type":"agent-setting","agentSetting":"cimcime"}\n' + json.dumps(
                {"type": "assistant", "timestamp": at, "message": {"stop_reason": "tool_use"}}) + "\n")
            other.parent.mkdir(exist_ok=True)
            other.write_text("{}\n")
            self.log.write_text(self.screen)
            for f, minute in ((main, self.wrote), (other, self.other or 0), (self.log, 0)):
                os.utime(f, (NOW + minute * 60,) * 2)
            watchdog.run_once()
        self.t += 1
        return self


@pytest.fixture
def dog(tmp_path, monkeypatch):
    return Dog(tmp_path, monkeypatch)


def gate(m):
    return Evidence(shells=1, agents=1, cpu={"7": m * 10.0})


def hung(m):
    return Evidence(shells=1, cpu={"7": 0.03})


def test_an_idle_session_without_work_is_restarted_after_15_minutes(dog):
    dog.run(40)
    assert dog.restarts == [15]
    assert [t for t, _ in dog.alerts] == [10] and "Will restart if it stays idle" in dog.alerts[0][1]


@pytest.mark.parametrize("evidence", [gate, hung, lambda m: Evidence(agents=1), lambda m: Evidence(readable=False), lambda m: 1 / 0])
def test_background_work_holds_the_restart_for_30_minutes_and_the_owner_is_told_at_10(dog, evidence):
    dog.evidence = evidence
    dog.run(60)
    assert dog.restarts == [30]
    assert [t for t, _ in dog.alerts] == [10] and "background work" in dog.alerts[0][1] and "45 min" in dog.alerts[0][1]


def test_the_restart_follows_when_the_work_ends(dog):
    dog.evidence = lambda m: gate(m) if m < 20 else Evidence()
    dog.run(40)
    assert dog.restarts == [20]


def test_a_session_that_wrote_after_the_message_gets_45_minutes(dog):
    dog.evidence, dog.wrote = gate, 25
    dog.run(60)
    assert dog.restarts == [45]


def test_a_subagent_that_writes_now_and_then_does_not_renew_the_hold(dog):
    dog.evidence, dog.other = gate, 20
    dog.run(40)
    assert dog.restarts == [30]


def test_a_prompt_on_the_screen_still_restarts_at_once(dog):
    dog.evidence, dog.screen = gate, "Do you want to proceed?"
    dog.run(20)
    assert dog.restarts == [5]  # silent for IDLE_AFTER_MIN


def test_a_gap_in_the_message_ids_never_restarts_but_the_owner_hears_once(dog):
    dog.gap = True
    dog.run(60)
    assert dog.restarts == []
    assert [t for t, _ in dog.alerts] == [10]
    assert "not answered" not in dog.alerts[0][1] and "send it again" in dog.alerts[0][1]


def test_a_gap_does_not_hide_a_prompt_on_the_screen(dog):
    dog.gap, dog.screen = True, "Do you want to proceed?"
    dog.run(9)
    assert dog.restarts == [] and len(dog.alerts) == 1 and "prompt" in dog.alerts[0][1]


@pytest.mark.parametrize("damaged", ["[]", "7", "{", '{"background": [1]}', '{"background": {"at": "x"}}',
                                     '{"no_claude": {"pid": 5, "since": "x"}, "no_claude_restart_at": []}',
                                     '{"claude_ok_at": NaN, "watch_at": NaN, "job_starts": 5, "job_pid": []}'])
def test_a_damaged_state_file_counts_as_missing(dog, monkeypatch, damaged):
    from cimcime import startcheck

    monkeypatch.setattr(startcheck, "sessionless_shell", lambda: 5 if "no_claude" in damaged else None)
    monkeypatch.setattr(startcheck, "job", lambda: (True, 5))
    dog.state.write_text(damaged)
    dog.evidence = gate
    dog.run(2)
    assert dog.restarts == []
