import json

from cimcime.usage_guard import check


def _w(d, name, obj):
    (d / name).write_text(json.dumps(obj))


def test_stale_is_unknown(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 94, "seven_day": 73}})
    r = check(tmp_path, now=1000 + 3600)
    assert r["verdict"] == "unknown" and "NOT current" in r["reason"]


def test_fresh_defer(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 96, "seven_day": 73}})
    assert check(tmp_path, now=1100)["verdict"] == "defer"


def test_statusline_fresher_wins(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 94, "seven_day": 73}})
    _w(tmp_path, "statusline.json", {"captured_at": 5000, "data": {"rate_limits": {
        "five_hour": {"used_percentage": 1, "resets_at": 9}, "seven_day": {"used_percentage": 0, "resets_at": 9}}}})
    assert check(tmp_path, now=5100)["verdict"] == "normal"


def test_no_data(tmp_path):
    assert check(tmp_path, now=1)["verdict"] == "unknown"


def test_weekly_95_stops_dev(tmp_path):
    _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": 5, "seven_day": 96}})
    assert check(tmp_path, now=1100)["verdict"] == "stop_dev"


def test_thresholds_owner_msg_2317(tmp_path):
    """watch from 85, defer from 95, weekly stop_dev from 95 (was 80/90/90)."""
    def v(five, seven):
        _w(tmp_path, "usage.json", {"checked_at": 1000, "percent": {"five_hour": five, "seven_day": seven}})
        return check(tmp_path, now=1100)["verdict"]
    assert v(84, 10) == "normal"
    assert v(85, 10) == "watch"
    assert v(94, 10) == "watch"
    assert v(95, 10) == "defer"
    assert v(10, 94) == "watch"
    assert v(10, 95) == "stop_dev"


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
        "five_hour": {"used_percentage": 97, "resets_at": 9}, "seven_day": {"used_percentage": 10, "resets_at": 9}}}})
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
    for five, seven in ((10, 85), (85, 10), (96, 10), (10, 96)):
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
    assert g({"verdict": "normal", "seven_day": 90}, "carmack")["learning_allowed"] is False
    assert g({"verdict": "normal", "seven_day": 90})["learning_allowed"] is False
    for v in ("defer", "stop_dev", "unknown"):
        assert g({"verdict": v, "seven_day": 10}, "leonardo")["learning_allowed"] is False
