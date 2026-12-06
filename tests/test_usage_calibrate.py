import json

from cimcime import usage_calibrate as uc
from cimcime.cli import _local_command

H = 3600
T0 = 1_796_000_000.0


def _r(t, five=None, seven=None):
    return {"t": T0 + t, "five_hour": five, "seven_day": seven}


def _call(t, n, cache_read=0):
    return {"t": T0 + t, "tokens": {"input_tokens": n - cache_read, "cache_creation_input_tokens": 0,
                                    "cache_read_input_tokens": cache_read, "output_tokens": 0}}


def test_segments_trim_to_change_points_and_break_on_reset_gap_and_saturation():
    rs = [_r(0, 10), _r(600, 10), _r(1200, 12), _r(1800, 15), _r(2400, 15),  # 10 -> 15, trimmed to 600..1800
          _r(3000, 2), _r(3600, 4),                                          # reset (drop), then 2 -> 4
          _r(3600 + 41 * 60, 6), _r(3600 + 47 * 60, 9),                      # gap over 40 min: new run 6 -> 9
          _r(4 * H, 99), _r(4.1 * H, 50), _r(4.2 * H, None), _r(4.3 * H, 60)]  # saturation, missing value break
    assert uc.segments(rs, "five_hour") == [(T0 + 600, T0 + 1800, 5.0), (T0 + 3000, T0 + 3600, 2.0),
                                            (T0 + 3600 + 41 * 60, T0 + 3600 + 47 * 60, 3.0)]


def test_flat_segment_is_dropped():
    assert uc.segments([_r(0, 5), _r(600, 5), _r(1200, 5)], "five_hour") == []


def test_segment_never_longer_than_the_window():
    rs = [_r(i * 1800, i) for i in range(13)]  # 6 h of steady rise, 30 min apart
    segs = uc.segments(rs, "five_hour")
    assert len(segs) == 2 and all(end - start <= 5 * H for start, end, _ in segs)


def _rising(n_segments, pp_each):
    rs, calls = [], []
    for k in range(n_segments):
        base = k * 2 * H
        rs += [_r(base, 10), _r(base + 600, 10 + pp_each)]
        calls += [_call(base + 300, 1000 * pp_each, cache_read=400 * pp_each), _call(base - 10, 999_999)]  # 2nd is outside
        rs.append(_r(base + 1200, 0))  # reset between segments
    return rs, calls


def test_calibrate_yields_tokens_per_pp_with_quantization_range():
    rs, calls = _rising(4, 5)  # 4 segments x 5 pp, 1000 tokens per pp
    r = uc.calibrate(rs, calls, "five_hour")
    assert r["ok"] and r["tokens_per_pp"] == 1000 and r["tokens_per_pp_excl_cache_read"] == 600
    assert (r["low"], r["high"]) == (round(20000 / 24), round(20000 / 16))
    assert "1,000 tokens per pp" in uc.format_result(r)


def test_calibrate_says_why_it_cannot():
    assert "no usage readings" in uc.calibrate([], [], "five_hour")["why"]
    assert "no usable" in uc.calibrate([_r(0, 5)], [], "five_hour")["why"]
    rs, calls = _rising(2, 8)
    assert "too few samples: 2 rising" in uc.calibrate(rs, calls, "five_hour")["why"]
    rs, calls = _rising(3, 2)
    assert "too few samples: 6 pp" in uc.calibrate(rs, calls, "five_hour")["why"]
    rs, calls = _rising(12, 1)
    assert "too uncertain" in uc.calibrate(rs, calls, "five_hour")["why"]
    rs, _ = _rising(4, 5)
    r = uc.calibrate(rs, [], "five_hour")
    assert not r["ok"] and "no metered tokens" in r["why"] and "cannot calibrate" in uc.format_result(r)


def test_load_readings_merges_history_and_statusline(tmp_path):
    (tmp_path / "usage.json").write_text(json.dumps({"history": [{"t": 1, "five_hour": 3, "seven_day": 9},
                                                                 {"t": 2, "seven_day": 9}, {"bad": 1}]}))
    (tmp_path / "statusline.json").write_text(json.dumps({"captured_at": 5, "data": {"rate_limits": {
        "five_hour": {"used_percentage": 4}, "seven_day": {"used_percentage": 10}}}}))
    assert uc.load_readings(tmp_path) == [{"t": 1.0, "five_hour": 3, "seven_day": 9},
                                          {"t": 2.0, "five_hour": None, "seven_day": 9},
                                          {"t": 5.0, "five_hour": 4, "seven_day": 10}]
    assert uc.load_readings(tmp_path / "missing") == []


def test_cli_without_history_says_it_cannot(tmp_path, capsys):
    assert _local_command(["usage-calibrate", "--state-dir", str(tmp_path), "--projects-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "usage readings: 0" in out and out.count("cannot calibrate: no usage readings") == 2
    assert "tokens per pp" not in out


def test_cli_end_to_end_from_transcripts(tmp_path, capsys):
    from datetime import datetime, timezone

    hist = []
    proj = tmp_path / "projects" / "p"
    proj.mkdir(parents=True)
    lines = []
    for k in range(3):
        base = T0 + k * 2 * H
        hist += [{"t": base, "five_hour": 10, "seven_day": 20 + 10 * k}, {"t": base + 600, "five_hour": 15, "seven_day": 25 + 10 * k},
                 {"t": base + 1200, "five_hour": 0, "seven_day": 25 + 10 * k}]
        ts = datetime.fromtimestamp(base + 300, timezone.utc).isoformat()
        lines.append(json.dumps({"type": "assistant", "timestamp": ts, "message": {"id": f"m{k}", "model": "x",
                     "usage": {"input_tokens": 5000, "output_tokens": 0}}}))
    (proj / "s.jsonl").write_text("\n".join(lines))
    (tmp_path / "usage.json").write_text(json.dumps({"history": hist}))
    assert _local_command(["usage-calibrate", "--state-dir", str(tmp_path), "--projects-dir", str(tmp_path / "projects"), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["results"]["five_hour"]["tokens_per_pp"] == 1000
    assert out["results"]["seven_day"]["tokens_per_pp"] == 1000  # 3 rises of 5 pp, split by gaps over 40 min
    assert "has not seen a full 7-day window" in out["coverage"]


def _uneven():
    """3 segments of 5 pp: 500, 1000 and 3000 tokens per pp (a factor of 6 apart)."""
    rs, calls = [], []
    for k, per_pp in enumerate([500, 1000, 3000]):
        base = k * 2 * H
        rs += [_r(base, 10, 10), _r(base + 600, 15, 15), _r(base + 1200, 0, 0)]
        calls.append(_call(base + 300, 5 * per_pp))
    return rs, calls


def test_per_segment_spread_is_printed_and_flagged():
    """F3: the pooled figure comes with per-segment min/median/max; a wide spread is unreliable."""
    rs, calls = _uneven()
    r = uc.calibrate(rs, calls, "five_hour")
    assert r["ok"] and r["tokens_per_pp"] == 1500
    assert (r["segment_min"], r["segment_median"], r["segment_max"]) == (500, 1000, 3000)
    assert r["spread"] == 6 and r["reliable"] is False
    text = uc.format_result(r)
    assert "per segment min 500 / median 1,000 / max 3,000" in text
    assert "UNRELIABLE for setting a cap" in text and "factor of 6" in text


def test_printed_range_is_never_narrower_than_the_segments():
    """F3: rounding alone gave 1,286 .. 1,800 here; the segments span 500 .. 3,000."""
    rs, calls = _uneven()
    r = uc.calibrate(rs, calls, "five_hour")
    assert (r["rounding_low"], r["rounding_high"]) == (round(22500 / 18), round(22500 / 12))
    assert (r["low"], r["high"]) == (500, 3000)
    assert "range 500 .. 3,000" in uc.format_result(r)


def test_even_segments_are_reliable():
    rs, calls = _rising(4, 5)
    r = uc.calibrate(rs, calls, "five_hour")
    assert r["reliable"] and r["spread"] == 1 and "UNRELIABLE" not in uc.format_result(r)


def test_caveat_is_not_a_lower_bound_claim():
    """F3: a reset hidden inside a check gap overstates tokens per pp, so the figure is no lower bound."""
    assert "Lower bound" not in uc.CAVEAT and "overstates" in uc.CAVEAT and "not a bound" in uc.CAVEAT.lower()


def test_short_history_says_7_day_window_not_seen():
    assert "has not seen a full 7-day window" in uc.coverage_note([_r(0, 1, 1), _r(4 * 86400, 2, 2)])
    assert "covers 4.0 days" in uc.coverage_note([_r(0, 1, 1), _r(4 * 86400, 2, 2)])
    assert uc.coverage_note([_r(0, 1, 1), _r(8 * 86400, 2, 2)]) is None
    assert uc.coverage_note([]) is None
