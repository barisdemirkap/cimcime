"""Driver-only inference from a stale ('unknown') usage verdict's last reset times (queue 86, plan part G)."""
import json
import os

import pytest

from cimcime import continuity, usage_guard
from cimcime.cli import _local_command
from cimcime.continuity import IDLE_MIN, STALE_USAGE_IDLE_MIN, infer_stale_verdict
from cimcime.workqueue import WorkQueue

NOW = 1_800_000_000.0
PAST, FUTURE, LATER = NOW - 60, NOW + 3600, NOW + 7 * 86400


def stale(five, week, r5=PAST, r7=LATER):
    return {"verdict": "unknown", "age_s": 9999, "last_seen": {"five_hour": five, "seven_day": week},
            "_resets_at": {"five_hour": r5, "seven_day": r7}, "reason": "NOT current"}


@pytest.mark.parametrize("usage, expected", [
    (stale(97, 40, r5=PAST), ("normal", None)),                      # five-hour at limit, reset since
    (stale(97, 40, r5=FUTURE), ("defer", FUTURE)),                    # five-hour at limit, not reset yet
    (stale(10, 96, r7=PAST), ("normal", None)),                       # weekly at limit, reset since
    (stale(10, 96, r5=FUTURE, r7=LATER), ("defer", LATER)),           # weekly at limit, not reset
    (stale(97, 96, r5=FUTURE, r7=LATER), ("defer", LATER)),           # both at limit: wait for the later reset
    (stale(97, 96, r5=PAST, r7=LATER), ("defer", LATER)),             # five-hour reset, weekly still at limit
    (stale(97, 96, r5=PAST, r7=PAST), ("normal", None)),              # both reset
    (stale(10, 20, r5=PAST, r7=LATER), ("normal", None)),             # below thresholds
    (stale(10, 20, r5=FUTURE, r7=LATER), ("normal", None)),           # below thresholds, not reset: idle, no growth
    (stale(88, 20, r5=FUTURE), ("stale", None)),                      # watch level, not reset: today's behaviour
    (stale(10, 88, r7=LATER), ("stale", None)),                       # weekly at watch level, not reset
    (stale(88, 20, r5=PAST), ("normal", None)),                       # watch level, reset since
    (stale(97, 40, r5="garbage"), ("stale", None)),
    (stale(97, 40, r5=None), ("stale", None)),
    (stale(10, 20, r7=float("nan")), ("stale", None)),
    (stale(10, 20, r7=-5), ("stale", None)),
    (stale("x", 20), ("stale", None)),
    ({**stale(97, 40), "_resets_at": {}}, ("stale", None)),           # usage.json source: no reset times
    ({"verdict": "unknown", "reason": "no usage data"}, ("stale", None)),
])
def test_infer_stale_verdict(usage, expected):
    assert infer_stale_verdict(usage, NOW) == expected


class Env:
    """Drives continuity.run_once with fakes (self-contained so it rebases cleanly over test_continuity.py)."""

    def __init__(self, tmp_path):
        self.dir, self.tmp = tmp_path / "state", tmp_path
        self.q = WorkQueue(self.dir)
        self.q.add("do the thing", now=NOW - 100)
        self.usage, self.idle_min, self.restarts = None, 30, 0

    def go(self):
        act = self.tmp / "act.out"
        act.write_text("x")
        t = NOW - self.idle_min * 60
        os.utime(act, (t, t))

        def restart():
            self.restarts += 1
            return True

        return continuity.run_once(self.dir, NOW, unanswered=lambda: None, activity_files=lambda: [act],
                                   usage=lambda: self.usage, running=lambda: True, restart=restart,
                                   refresh=lambda: "r", alarm=lambda text: True)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def test_decide_inferred_normal_uses_idle_min(env):
    env.usage = stale(97, 40, r5=PAST)
    env.idle_min = IDLE_MIN + 1
    line = env.go()
    assert "decision=nudge" in line and "usage_inferred=normal" in line and env.restarts == 1


def test_decide_inferred_normal_still_respects_busy(env):
    env.usage = stale(10, 20)
    env.idle_min = IDLE_MIN - 5
    line = env.go()
    assert "reason=busy" in line and env.restarts == 0


def test_decide_inferred_defer_defers_due_items_until_the_reset(env):
    env.usage = stale(97, 40, r5=FUTURE)
    env.idle_min = STALE_USAGE_IDLE_MIN + 5
    line = env.go()
    assert "reason=usage-unknown inferred=defer deferred=1" in line and env.restarts == 0
    assert not env.q.due(NOW) and env.q.due(FUTURE + 1)


def test_decide_inferred_stale_keeps_the_30_minute_wait(env):
    env.usage = stale(97, 40, r5="garbage")
    env.idle_min = IDLE_MIN + 5
    line = env.go()
    assert "reason=usage-unknown idle_min=15" in line and "usage_inferred=stale" in line and env.restarts == 0
    env.idle_min = STALE_USAGE_IDLE_MIN + 1
    assert "decision=nudge" in env.go() and env.restarts == 1


def _write_stale_statusline(d, r5, r7):
    d.mkdir(parents=True, exist_ok=True)
    (d / "statusline.json").write_text(json.dumps({"captured_at": NOW - 3600, "data": {"rate_limits": {
        "five_hour": {"used_percentage": 97, "resets_at": r5}, "seven_day": {"used_percentage": 40, "resets_at": r7}}}}))


def test_check_carries_last_reset_times_only_under_the_internal_key(tmp_path):
    _write_stale_statusline(tmp_path, 1_800_001_234, 1_800_005_678)
    r = usage_guard.check(tmp_path, NOW)
    assert r["verdict"] == "unknown" and "Never quote" in r["reason"]
    assert r["_resets_at"] == {"five_hour": 1_800_001_234, "seven_day": 1_800_005_678}
    assert "resets_at" not in r and "resets_at" not in r["last_seen"]


def test_usage_check_output_for_a_stale_reading_contains_no_reset_time(tmp_path, monkeypatch, capsys):
    _write_stale_statusline(tmp_path, 1_800_001_234, 1_800_005_678)
    monkeypatch.setattr(usage_guard, "STATE_DIR", tmp_path)
    monkeypatch.setattr(usage_guard.check, "__defaults__", (tmp_path, NOW))
    assert _local_command(["usage-check"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["verdict"] == "unknown"
    assert "1800001234" not in out and "1800005678" not in out and "resets" not in out
