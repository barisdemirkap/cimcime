import json

import pytest

from cimcime.usage_guard import check, learning


def _w(d, name, obj):
    (d / name).write_text(json.dumps(obj))


def test_stale_is_unknown(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 94, "seven_day": 73}})
    r = check(tmp_path, now=1000 + 3600)
    assert r["verdict"] == "unknown" and "NOT current" in r["reason"]


def test_fresh_defer(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 98, "seven_day": 73}})
    assert check(tmp_path, now=1100)["verdict"] == "defer"


def test_statusline_fresher_wins(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 94, "seven_day": 73}})
    _w(tmp_path, "statusline.json", {"captured_at": 5000, "data": {"rate_limits": {
        "five_hour": {"used_percentage": 1, "resets_at": 9}, "seven_day": {"used_percentage": 0, "resets_at": 9}}}})
    assert check(tmp_path, now=5100)["verdict"] == "normal"


def test_no_data(tmp_path):
    assert check(tmp_path, now=1)["verdict"] == "unknown"


def test_weekly_98_stops_dev(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 5, "seven_day": 98}})
    assert check(tmp_path, now=1100)["verdict"] == "stop_dev"


def test_thresholds_owner_decision_1195(tmp_path):
    """watch from 85 (msg 2317); defer and weekly stop_dev from 98 (decision 1195, was 95)."""
    def v(five, seven):
        _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": five, "seven_day": seven}})
        return check(tmp_path, now=1100)["verdict"]
    assert v(84, 10) == "normal"
    assert v(85, 10) == "watch"
    assert v(95, 10) == v(97.9, 10) == "watch"
    assert v(98, 10) == "defer"
    assert v(10, 95) == v(10, 97.9) == "watch"
    assert v(10, 98) == "stop_dev"
    assert v(98, 98) == "stop_dev"


EVENT = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
    "five_hour": {"utilization": 0.35, "resetsAt": 77}, "seven_day": {"utilization": 0.19, "resetsAt": 88}}}})


def _stale(d):
    _w(d, "statusline.json", {"captured_at": 1000, "data": {"rate_limits": {
        "five_hour": {"used_percentage": 10, "resets_at": 9}, "seven_day": {"used_percentage": 10, "resets_at": 9}}}})


def test_refresh_spawns_when_stale_and_rate_limits(tmp_path):
    from cimcime.usage_guard import refresh_if_stale

    _stale(tmp_path)
    calls = []
    assert refresh_if_stale(tmp_path, 5000, spawn=lambda: calls.append(1) or "") == "refresh-failed"
    assert refresh_if_stale(tmp_path, 5100, spawn=lambda: calls.append(1) or EVENT) == "refresh-skip-rate-limited"
    assert refresh_if_stale(tmp_path, 5000 + 601, spawn=lambda: calls.append(1) or EVENT) == "refresh-ok"
    assert len(calls) == 2


def test_refresh_skips_fresh_paused_and_at_limit(tmp_path):
    from cimcime.usage_guard import refresh_if_stale

    boom = lambda: (_ for _ in ()).throw(AssertionError("must not spawn"))  # noqa: E731
    _stale(tmp_path)
    assert refresh_if_stale(tmp_path, 1100, spawn=boom) == "refresh-skip-fresh"
    assert refresh_if_stale(tmp_path, 5000, paused=True, spawn=boom) == "refresh-skip-paused"
    _w(tmp_path, "statusline.json", {"captured_at": 1000, "data": {"rate_limits": {
        "five_hour": {"used_percentage": 98, "resets_at": 9}, "seven_day": {"used_percentage": 10, "resets_at": 9}}}})
    assert refresh_if_stale(tmp_path, 5000, spawn=boom) == "refresh-skip-at-limit"


def test_refresh_result_feeds_check(tmp_path):
    from cimcime.usage_guard import refresh_if_stale

    _stale(tmp_path)
    assert refresh_if_stale(tmp_path, 5000, spawn=lambda: "junk\n" + EVENT) == "refresh-ok"
    r = check(tmp_path, now=5010)
    assert r["verdict"] == "normal" and r["source"] == "probe" and r["five_hour"] == 35.0
    assert r["resets_at"]["seven_day"] == 88


def test_usage_json_ranked_by_capture_time_not_checked_at(tmp_path):
    """Regression: usage.json checked_at is the monitor run time; data_age_s says the reading was 808 s old."""
    _w(tmp_path, "usage.json", {"checked_at": 10000, "data_age_s": 808, "percent": {"five_hour": 12, "seven_day": 63}})
    _w(tmp_path, "usage-probe.json", {"checked_at": 10000 - 120, "five_hour": 15, "seven_day": 63})
    r = check(tmp_path, now=10001)
    assert r["source"] == "probe" and r["five_hour"] == 15 and r["age_s"] == 121


def test_usage_json_age_uses_capture_time(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 10000, "data_age_s": 900, "percent": {"five_hour": 12, "seven_day": 63}})
    r = check(tmp_path, now=10001)
    assert r["verdict"] == "unknown" and r["age_s"] == 901


def test_learning_fields_single_threshold_model(tmp_path):
    """Carmack retro P7 (2026-12-16): usage-check is the one source of the learning decision. Siblings read
    learning_allowed / learning_ceiling_pct / concurrency_tier instead of keeping their own % constants."""
    from cimcime.usage_guard import LEARNING_CEILING_PCT, WATCH_PCT

    assert LEARNING_CEILING_PCT == WATCH_PCT

    def r(five, seven):
        _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": five, "seven_day": seven}})
        return check(tmp_path, now=1100)

    low = r(10, 59)
    assert low["learning_allowed"] is True and low["concurrency_tier"] == "low"
    assert low["learning_ceiling_pct"] == 85
    assert r(10, 60)["concurrency_tier"] == "single" and r(10, 84)["learning_allowed"] is True
    for five, seven in ((10, 85), (85, 10), (98, 10), (10, 98)):
        out = r(five, seven)
        assert out["learning_allowed"] is False and out["concurrency_tier"] == "closed", (five, seven)
        assert out["learning_reason"]


def test_learning_closed_when_unknown(tmp_path):
    out = check(tmp_path, now=1)
    assert out["learning_allowed"] is False and out["concurrency_tier"] == "closed"
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 1, "seven_day": 1}})
    stale = check(tmp_path, now=1000 + 3600)
    assert stale["verdict"] == "unknown" and stale["learning_allowed"] is False


def test_learning_ceiling_exempt_learner():
    """Decision 1131: Leonardo has no learning ceiling; refused only on defer/stop_dev/unknown."""
    from cimcime.usage_guard import learning as g
    assert g({"verdict": "watch", "seven_day": 90}, "leonardo")["learning_allowed"] is True
    assert g({"verdict": "normal", "seven_day": 90}, "leonardo")["concurrency_tier"] == "single"
    assert g({"verdict": "normal", "seven_day": 90}, "mercury")["learning_allowed"] is False
    assert g({"verdict": "normal", "seven_day": 90})["learning_allowed"] is False
    for v in ("defer", "stop_dev", "unknown"):
        assert g({"verdict": v, "seven_day": 10}, "leonardo")["learning_allowed"] is False


# ---- temporary ceiling exemption (queue 613)

UNTIL = 1798160400.0  # 2026-12-25 01:00 UTC = 04:00 Europe/Istanbul
TEMP = ("carmack", "columbus", "medici")


def _at(d, now, five, seven, learner):
    _w(d, "usage.json", {"checked_at": now - 60, "percent": {"five_hour": five, "seven_day": seven}})
    return check(d, now, learner=learner)


def test_temp_exemption_expiry_is_0100_utc():
    from datetime import datetime, timezone

    from cimcime import usage_guard as ug
    assert ug._expiry_ts(ug.TEMP_EXEMPT_UNTIL) == UNTIL == datetime(2026, 12, 25, 1, tzinfo=timezone.utc).timestamp()
    assert ug.TEMP_EXEMPT_LEARNERS == set(TEMP)


@pytest.mark.parametrize("window", ["five_hour", "seven_day"])
@pytest.mark.parametrize("pct", [84, 85, 97.9, 98])
@pytest.mark.parametrize("offset", [-1, 0, 1])
@pytest.mark.parametrize("learner", [*TEMP, "leonardo", "mercury", None])
def test_ceiling_matrix(tmp_path, learner, offset, pct, window):
    five, seven = (pct, 10) if window == "five_hour" else (10, pct)
    r = _at(tmp_path, UNTIL + offset, five, seven, learner)
    exempt = learner == "leonardo" or (learner in TEMP and offset < 0)
    stop = 98 if exempt else 85
    assert r["learning_allowed"] is (pct < stop)
    assert r["learning_ceiling_pct"] == stop and r["learning_ceiling_reason"]
    # the verdict itself never depends on the learner or the exemption
    at_stop = "stop_dev" if window == "seven_day" else "defer"
    assert r["verdict"] == {84: "normal", 85: "watch", 97.9: "watch", 98: at_stop}[pct]


@pytest.mark.parametrize("learner", TEMP)
def test_temp_exemption_never_opens_an_unknown_or_stale_reading(tmp_path, learner):
    now = UNTIL - 3600
    assert check(tmp_path, now, learner=learner)["learning_allowed"] is False
    assert learning({"verdict": "normal"}, learner, now)["learning_allowed"] is False
    _w(tmp_path, "usage.json", {"checked_at": now - 16 * 60, "percent": {"five_hour": 1, "seven_day": 1}})
    r = check(tmp_path, now, learner=learner)
    assert r["verdict"] == "unknown" and r["learning_allowed"] is False and r["concurrency_tier"] == "closed"


@pytest.mark.parametrize("bad", [None, "", "soon", "2026-12-25T04:00:00", "2026-12-25", 1798160400, "2026-13-45T04:00:00+03:00"])
def test_missing_or_malformed_expiry_means_no_exemption(tmp_path, monkeypatch, bad):
    from cimcime import usage_guard as ug
    monkeypatch.setattr(ug, "TEMP_EXEMPT_UNTIL", bad)
    r = _at(tmp_path, UNTIL - 3600, 10, 90, "carmack")
    assert r["learning_allowed"] is False and r["learning_ceiling_pct"] == 85
    assert "no valid expiry" in r["learning_ceiling_reason"]


def test_usage_check_cli_states_the_ceiling(tmp_path, monkeypatch, capsys):
    from cimcime import usage_guard as ug
    from cimcime.cli import _local_command
    now = UNTIL - 3600
    _w(tmp_path, "usage.json", {"checked_at": now, "percent": {"five_hour": 10, "seven_day": 90}})
    monkeypatch.setattr(ug.check, "__defaults__", (tmp_path, now))

    def run(*args):
        assert _local_command(["usage-check", *args]) == 0
        return json.loads(capsys.readouterr().out)

    r = run("--learner", "carmack")
    assert r["learning_allowed"] is True and r["learning_ceiling_pct"] == 98 and "until 2026-12-25T04:00" in r["learning_ceiling_reason"]
    r = run()
    assert r["learning_allowed"] is False and r["learning_ceiling_pct"] == 85 and "names no learner" in r["learning_ceiling_reason"]
