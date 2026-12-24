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
MS_EPOCH, YEAR_2200 = 1796488800000, 7258118400  # an epoch in milliseconds; 2200-01-01 in seconds


def stale(five, week, r5=PAST, r7=LATER, age=9999):
    return {"verdict": "unknown", "age_s": age, "last_seen": {"five_hour": five, "seven_day": week},
            "_resets_at": {"five_hour": r5, "seven_day": r7}, "reason": "NOT current"}


@pytest.mark.parametrize("usage, expected", [
    (stale(99, 40, r5=PAST), ("normal", None)),                      # five-hour at limit, reset since
    (stale(99, 40, r5=FUTURE), ("defer", FUTURE)),                    # five-hour at limit, not reset yet
    (stale(10, 98, r7=PAST), ("normal", None)),                       # weekly at limit, reset since
    (stale(10, 98, r5=FUTURE, r7=LATER), ("defer", LATER)),           # weekly at limit, not reset
    (stale(99, 98, r5=FUTURE, r7=LATER), ("defer", LATER)),           # both at limit: wait for the later reset
    (stale(99, 98, r5=PAST, r7=LATER), ("defer", LATER)),             # five-hour reset, weekly still at limit
    (stale(99, 98, r5=PAST, r7=PAST), ("normal", None)),              # both reset
    (stale(10, 20, r5=PAST, r7=LATER), ("normal", None)),             # below thresholds
    (stale(10, 20, r5=FUTURE, r7=LATER), ("normal", None)),           # below thresholds, not reset: idle, no growth
    (stale(88, 20, r5=FUTURE), ("stale", None)),                      # watch level, not reset: today's behaviour
    (stale(10, 88, r7=LATER), ("stale", None)),                       # weekly at watch level, not reset
    (stale(88, 20, r5=PAST), ("normal", None)),                       # watch level, reset since
    (stale(99, 40, r5="garbage"), ("stale", None)),
    (stale(99, 40, r5=None), ("stale", None)),
    (stale(10, 20, r7=float("nan")), ("stale", None)),
    (stale(10, 20, r7=-5), ("stale", None)),
    (stale("x", 20), ("stale", None)),
    ({**stale(99, 40), "_resets_at": {}}, ("stale", None)),           # usage.json source: no reset times
    ({"verdict": "unknown", "reason": "no usage data"}, ("stale", None)),
    # boundaries (review F5)
    (stale(98, 40, r5=FUTURE), ("defer", FUTURE)),                    # exactly DEFER_PCT defers
    (stale(97.9, 40, r5=FUTURE), ("stale", None)),                    # just under DEFER_PCT, at watch level
    (stale(10, 98, r7=LATER), ("defer", LATER)),                      # weekly: exactly DEFER_PCT defers
    (stale(10, 97.9, r7=LATER), ("stale", None)),                     # weekly: just under DEFER_PCT
    (stale(85, 40, r5=FUTURE), ("stale", None)),                      # exactly WATCH_PCT is watch level
    (stale(84.9, 40, r5=FUTURE), ("normal", None)),                   # just under WATCH_PCT
    (stale(99, 40, r5=NOW), ("normal", None)),                        # reset == now counts as reset
    (stale(99, 40, r5=NOW + 0.5), ("defer", NOW + 0.5)),
    # implausible reset times make the window unusable (review F1)
    (stale(99, 40, r5=MS_EPOCH), ("stale", None)),                    # epoch in milliseconds
    (stale(99, 40, r5=1e18), ("stale", None)),
    (stale(99, 40, r5=YEAR_2200), ("stale", None)),
    (stale(99, 40, r5=NOW + 9 * 86400), ("stale", None)),             # five-hour reset 9 days ahead
    (stale(99, 40, r5=NOW + 5.5 * 3600), ("defer", NOW + 5.5 * 3600)),  # five-hour: window + slack is still ok
    (stale(99, 40, r5=NOW + 5.5 * 3600 + 1), ("stale", None)),
    (stale(10, 98, r7=NOW + 7 * 86400 + 6 * 3600), ("defer", NOW + 7 * 86400 + 6 * 3600)),
    (stale(10, 98, r7=NOW + 7 * 86400 + 6 * 3600 + 1), ("stale", None)),
    (stale(10, 20, r7=MS_EPOCH), ("stale", None)),                    # garbage even on a low window
    # reading age bound (review F4)
    (stale(10, 20, r5=FUTURE, age=5 * 3600), ("normal", None)),
    (stale(10, 20, r5=FUTURE, age=5 * 3600 + 1), ("stale", None)),
    (stale(99, 40, r5=PAST, age=30 * 86400), ("stale", None)),        # old reading: no inference even if reset
    (stale(10, 98, r5=FUTURE, r7=FUTURE, age=30 * 86400), ("stale", None)),
    ({k: v for k, v in stale(99, 40).items() if k != "age_s"}, ("stale", None)),
    (stale(99, 40, age="9999"), ("stale", None)),
    # reset time before the reading is impossible (PR #199 review R2 L2)
    (stale(99, 98, r5=3600, r7=600000, age=1200), ("stale", None)),  # seconds-until-reset, not an epoch
    (stale(99, 40, r5=NOW - 1200 - 2 * 86400, age=1200), ("stale", None)),  # reset two days before the reading
    (stale(10, 20, r7=NOW - 1200 - 2 * 86400, age=1200), ("stale", None)),  # even on a low window
    (stale(99, 40, r5=NOW - 1200 - 300, age=1200), ("normal", None)),  # exactly at the slack: still accepted
    (stale(99, 40, r5=NOW - 1200 - 301, age=1200), ("stale", None)),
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
    env.usage = stale(99, 40, r5=PAST)
    env.idle_min = IDLE_MIN + 1
    line = env.go()
    assert "decision=nudge" in line and "usage_inferred=normal" in line and env.restarts == 1


def test_decide_inferred_normal_still_respects_busy(env):
    env.usage = stale(10, 20)
    env.idle_min = IDLE_MIN - 5
    line = env.go()
    assert "reason=busy" in line and env.restarts == 0


def test_decide_inferred_defer_skips_and_never_writes_the_queue(env):
    env.usage = stale(99, 40, r5=FUTURE)
    env.idle_min = STALE_USAGE_IDLE_MIN + 5
    before = env.q.list()
    line = env.go()
    assert "reason=usage-unknown inferred=defer until=2027-01-15T09:00:00Z" in line and env.restarts == 0
    assert "deferred=" not in line
    assert env.q.list() == before and len(env.q.due(NOW)) == 1  # no not_before written: re-evaluated next pass
    # the next pass sees a fresh normal reading: work resumes at once, nothing left parked
    env.usage = {"verdict": "normal"}
    assert "decision=nudge" in env.go() and env.restarts == 1


class Alarm:
    def __init__(self):
        self.sent = []

    def __call__(self, text):
        self.sent.append(text)
        return True


def test_no_stall_alarm_while_a_stale_reading_infers_defer(env):
    env.q.add("old", now=NOW - 7200, not_before=NOW - 3 * 3600)  # due for 3 h, far past STALL_AFTER_S
    env.usage = stale(99, 40, r5=FUTURE)
    a = Alarm()
    for k in range(3):
        line = continuity.run_once(env.dir, NOW + k * 300, unanswered=lambda: None, activity_files=lambda: [],
                                   usage=lambda: env.usage, running=lambda: True, restart=lambda: True,
                                   refresh=lambda: "r", alarm=a)
        assert "inferred=defer" in line and "stall-alarm" not in line
    assert a.sent == []


def test_stall_alarm_still_fires_for_an_inferred_stale_reading(env):
    """Control for the test above: the exemption is only for an inferred defer."""
    env.q.add("old", now=NOW - 7200, not_before=NOW - 3 * 3600)
    env.usage = stale(99, 40, r5=MS_EPOCH)  # unusable reset: inferred stale, session not idle long enough
    env.idle_min = IDLE_MIN + 5
    a = Alarm()
    act = env.tmp / "act.out"
    act.write_text("x")
    t = NOW - env.idle_min * 60
    os.utime(act, (t, t))
    line = continuity.run_once(env.dir, NOW, unanswered=lambda: None, activity_files=lambda: [act],
                               usage=lambda: env.usage, running=lambda: True, restart=lambda: True,
                               refresh=lambda: "r", alarm=a)
    assert "usage_inferred=stale" in line and "stall-alarm=sent" in line and len(a.sent) == 1


@pytest.mark.parametrize("r5", [MS_EPOCH, 1e18, YEAR_2200, NOW + 9 * 86400])
def test_decide_implausible_reset_never_parks_the_queue_or_crashes(env, r5):
    env.usage = stale(99, 40, r5=r5)
    env.idle_min = STALE_USAGE_IDLE_MIN + 5
    line = env.go()
    assert "usage_inferred=stale" in line and "decision=nudge" in line
    assert all(i.get("not_before") is None or i["not_before"] < NOW for i in env.q.list())


def _fresh_defer(five=99, week=40, r5=None, r7=None):
    return {"verdict": "defer", "five_hour": five, "seven_day": week, "resets_at": {"five_hour": r5, "seven_day": r7}}


@pytest.mark.parametrize("usage, expected", [
    (_fresh_defer(r5=NOW + 3600), NOW + 3600),
    (_fresh_defer(r5=MS_EPOCH), NOW + continuity.DEFER_FALLBACK_S),
    (_fresh_defer(r5=1e18), NOW + continuity.DEFER_FALLBACK_S),
    (_fresh_defer(r5=YEAR_2200), NOW + continuity.DEFER_FALLBACK_S),
    (_fresh_defer(r5=NOW + 9 * 86400), NOW + continuity.DEFER_FALLBACK_S),  # five-hour reset 9 days ahead
    (_fresh_defer(r5=float("inf")), NOW + continuity.DEFER_FALLBACK_S),
    (_fresh_defer(r5=NOW), NOW + continuity.DEFER_FALLBACK_S),
    (_fresh_defer(five=10, week=98, r7=NOW + 6 * 86400), NOW + 6 * 86400),
    (_fresh_defer(five=10, week=98, r7=NOW + 9 * 86400), NOW + continuity.DEFER_FALLBACK_S),
])
def test_defer_until_from_ignores_implausible_resets(usage, expected):
    assert continuity.defer_until_from(usage, NOW) == expected


def test_fresh_defer_with_ms_epoch_reset_parks_30_minutes_and_logs(env):
    env.usage = _fresh_defer(r5=MS_EPOCH)
    line = env.go()
    assert "reason=usage-defer deferred=1 until=2027-01-15T08:30:00Z" in line
    assert env.q.list()[0]["not_before"] == NOW + continuity.DEFER_FALLBACK_S


def test_decide_inferred_stale_keeps_the_30_minute_wait(env):
    env.usage = stale(99, 40, r5="garbage")
    env.idle_min = IDLE_MIN + 5
    line = env.go()
    assert "reason=usage-unknown idle_min=15" in line and "usage_inferred=stale" in line and env.restarts == 0
    env.idle_min = STALE_USAGE_IDLE_MIN + 1
    assert "decision=nudge" in env.go() and env.restarts == 1


def _write_stale_statusline(d, r5, r7):
    d.mkdir(parents=True, exist_ok=True)
    (d / "statusline.json").write_text(json.dumps({"captured_at": NOW - 3600, "data": {"rate_limits": {
        "five_hour": {"used_percentage": 98, "resets_at": r5}, "seven_day": {"used_percentage": 40, "resets_at": r7}}}}))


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
