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
