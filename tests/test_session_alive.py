"""A PID is not life: the launchd job is a shell that outlives claude, and claude can hang on a dialog."""
import json
import os
from datetime import datetime, timezone

import pytest

from cimcime import rotation, startcheck, watchdog

NOW = 1_800_000_000.0


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def runner(etime="10:00", pid="50", claude="/opt/homebrew/bin/claude"):
    def run(cmd, *a, **k):
        if cmd[0] == "launchctl":
            return 0, f"PID\tStatus\tLabel\n{pid}\t0\tcom.cimcime.telegram-channel\n", ""
        assert cmd[0] == "ps"
        rows = [f"50 1 {etime} /bin/sh", f"51 50 {etime} /usr/bin/script", f"53 50 {etime} tail",
                "90 1 03:00 /opt/homebrew/bin/claude"]  # somebody else's session
        if claude:
            rows.append(f"52 51 {etime} {claude}")
        return 0, "\n".join(rows) + "\n", ""
    return run


def transcript(root, name, first, *, kind="user", mtime=None):
    p = root / f"{name}.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in (
        {"type": "agent-setting", "agentSetting": "cimcime"}, {"type": kind, "timestamp": iso(first)})))
    os.utime(p, (mtime or first, mtime or first))
    return p


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(watchdog, "oldest_unanswered", lambda db, now=None: None)


def alive(root, **kw):
    return startcheck.session_problem(now=NOW, runner=runner(**kw), root=root) is None


def test_marker_matches_the_real_record():
    assert rotation.AGENT_MARKER.search(json.dumps({"type": "agent-setting", "agentSetting": "cimcime"},
                                                   separators=(",", ":")).encode())


def test_a_session_that_took_its_first_turn_is_alive(tmp_path):
    transcript(tmp_path, "a", NOW - 599)
    assert alive(tmp_path)


def test_a_busy_session_silent_for_hours_is_alive(tmp_path):
    transcript(tmp_path, "a", NOW - 86400 - 7000)
    assert alive(tmp_path, etime="1-02:00:00")


def test_claude_hung_before_its_first_turn_is_not_alive(tmp_path):
    assert "no turn" in startcheck.session_problem(now=NOW, runner=runner(), root=tmp_path)


def test_the_previous_sessions_last_write_does_not_count(tmp_path):
    """Seen on 2026-12-22: the killed session wrote its transcript 1 s after the new one had started."""
    transcript(tmp_path, "old", NOW - 5000, mtime=NOW - 598)
    assert not alive(tmp_path)


def test_a_transcript_without_a_conversation_record_does_not_count(tmp_path):
    transcript(tmp_path, "a", NOW - 599, kind="system")
    assert not alive(tmp_path)


def test_no_pid_dead_claude_or_a_fresh_start_is_not_alive(tmp_path):
    transcript(tmp_path, "a", NOW - 1)
    transcript(tmp_path, "b", NOW - 599)
    assert not alive(tmp_path, pid="-")
    assert not alive(tmp_path, claude=None)
    assert not alive(tmp_path, etime="00:02")  # may be a crash loop: must stay up first


@pytest.mark.parametrize("signal, age, ok", [("prompt", 3, False), ("prompt", 2, True), (None, 90, True), ("idle", 90, True)])
def test_a_later_hang_needs_a_waiting_message_and_a_prompt_on_screen(tmp_path, monkeypatch, signal, age, ok):
    transcript(tmp_path, "a", NOW - 599)
    monkeypatch.setattr(watchdog, "oldest_unanswered", lambda db, now=None: watchdog.Unanswered("1", "7", age))
    monkeypatch.setattr(watchdog, "stuck_signal", lambda files, now=None: signal)
    assert alive(tmp_path) is ok


def test_wait_is_bounded_and_stops_at_the_first_sign_of_life():
    clock = [0.0]

    def sleep(s):
        clock[0] += s

    def wait(problem):
        clock[0] = 0.0
        return startcheck.wait_alive(60, problem=problem, sleep=sleep, clock=lambda: clock[0])

    assert wait(lambda: None) is None and clock[0] == 0
    assert wait(lambda: None if clock[0] >= 20 else "starting") is None and clock[0] == 20
    assert wait(lambda: "hung") == "hung" and clock[0] == 60


@pytest.mark.parametrize("problem, code", [(None, 0), ("no turn", 1)])
def test_service_verify_command(monkeypatch, capsys, problem, code):
    from cimcime import cli

    monkeypatch.setattr(startcheck, "wait_alive", lambda timeout: problem)
    monkeypatch.setattr(startcheck, "start_blocker", lambda: startcheck.MACOS_APPROVAL)
    monkeypatch.setattr("sys.argv", ["cimcime", "service", "verify"])
    with pytest.raises(SystemExit) as exit_:
        cli.main()
    assert exit_.value.code == code
    err = capsys.readouterr().err
    assert ("no turn" in err and "press Open" in err) if code else not err
