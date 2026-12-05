"""`cimcime usage-calibrate`: tokens per percentage point of the 5-hour and 7-day usage windows (ADR-0023).

Inputs (read-only)
    * Usage readings: ``usage.json`` ``history`` (written by the usage monitor, one row per check:
      ``t`` = check time, integer percent per window) plus the current ``statusline.json`` reading.
    * Metered tokens: every Claude Code transcript under ``~/.claude/projects`` (main and subagent),
      measured as in ``worker_meter`` (input + cache write + cache read + output). The usage windows are
      account-wide, so all projects count, not only this one.

Method
    Per window, the readings are cut into *segments*: consecutive readings with no decrease (a decrease
    is a reset), no gap over ``MAX_GAP_S``, no saturated reading (>= ``SATURATED_PCT``, where the limit
    stops further rises), and no longer than the window. Each segment is trimmed to its change points:
    it starts at the last reading of its first value and ends at the first reading of its last value,
    so ``pp = last - first`` counts whole-point steps. Tokens are the metered calls with a timestamp in
    ``(start, end]``. The estimate is ``sum(tokens) / sum(pp)``. Integer readings make each segment's
    true rise uncertain by under 1 pp either way, so the result carries the range
    ``tokens / (pp + n)`` .. ``tokens / (pp - n)`` for n segments. Each rising segment also gets its own
    tokens per pp; the min / median / max of those are printed, the printed range is widened to cover them,
    and a spread above ``MAX_SPREAD`` (max / min) is flagged as unreliable for setting a cap.

It reports a number only when there are at least ``MIN_SEGMENTS`` rising segments, at least ``MIN_PP``
points in total, and ``pp >= 2n`` (the range is within a factor of 3). Otherwise it says which condition
failed. It never fills a gap with an assumption.

Known biases, printed with every result: usage that leaves no transcript here (claude.ai, other
machines, ``claude -p --no-session-persistence``) raises pp without tokens and understates tokens per pp;
a reset followed by a rise past the previous value inside one check gap reads as a small rise and
overstates it (undetectable: history rows carry no reset time), so the figure is not a bound either way;
a history row's ``t`` is the check time, and the reading behind it can be up to one check interval older.
``usage.json`` keeps only recent checks; when they span under 7 days the output says the 7-day figure
has not seen a full window.
"""
from __future__ import annotations

import json
from pathlib import Path

WINDOWS = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}
MAX_GAP_S = 40 * 60  # the monitor checks every 30 min (5 min near the limit)
SATURATED_PCT = 99
MIN_SEGMENTS = 3
MIN_PP = 10
MAX_SPREAD = 2.0  # per-segment max / min above this: the pooled figure is not fit for setting a cap


def load_readings(state_dir: Path) -> list[dict]:
    """Readings sorted by time: {"t": epoch, "five_hour": int|None, "seven_day": int|None}."""
    rows: dict[float, dict] = {}
    try:
        hist = json.loads((state_dir / "usage.json").read_text(encoding="utf-8")).get("history") or []
    except (OSError, ValueError, AttributeError):
        hist = []
    for h in hist:
        try:
            rows[float(h["t"])] = {"t": float(h["t"]), **{w: h.get(w) for w in WINDOWS}}
        except (KeyError, TypeError, ValueError):
            continue
    try:
        sl = json.loads((state_dir / "statusline.json").read_text(encoding="utf-8"))
        t, rl = float(sl["captured_at"]), sl["data"]["rate_limits"]
        rows[t] = {"t": t, **{w: (rl.get(w) or {}).get("used_percentage") for w in WINDOWS}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return [rows[t] for t in sorted(rows)]


def segments(readings: list[dict], window: str) -> list[tuple[float, float, float]]:
    """(start, end, pp) per segment of `window`, trimmed to change points; only segments with >= 2 readings."""
    out: list[tuple[float, float, float]] = []
    run: list[tuple[float, float]] = []

    def close():
        if len(run) >= 2:
            first, last = run[0][1], run[-1][1]
            start = max(t for t, v in run if v == first)
            end = min(t for t, v in run if v == last)
            if end > start:
                out.append((start, end, last - first))
        run.clear()

    for r in readings:
        v = r.get(window)
        if not isinstance(v, (int, float)) or v >= SATURATED_PCT:
            close()
            continue
        if run and (v < run[-1][1] or r["t"] - run[-1][0] > MAX_GAP_S or r["t"] - run[0][0] > WINDOWS[window]):
            close()
        run.append((r["t"], float(v)))
    close()
    return out


def calibrate(readings: list[dict], calls: list[dict], window: str) -> dict:
    """{"ok": True, tokens_per_pp, low, high, ...} or {"ok": False, "why": ...}."""
    if not readings:
        return {"window": window, "ok": False, "why": "no usage readings (usage.json history and statusline.json both missing or empty)"}
    segs = segments(readings, window)
    if not segs:
        return {"window": window, "ok": False, "why": f"no usable {window} segment (needs two readings in one window, no reset, "
                                    f"no gap over {MAX_GAP_S // 60} min, below {SATURATED_PCT}%)"}
    times = sorted((c["t"], sum(c["tokens"].values()), c["tokens"]["cache_read_input_tokens"]) for c in calls)
    tokens = no_cache_read = 0
    pp = 0.0
    rising = 0
    per_segment: list[float] = []  # tokens per pp of each rising segment
    for start, end, d in segs:
        seg_tokens = 0
        for t, n, cr in times:  # few segments and a sorted list: a linear pass per segment is enough
            if start < t <= end:
                seg_tokens += n
                no_cache_read += n - cr
        tokens += seg_tokens
        pp += d
        if d > 0:
            rising += 1
            per_segment.append(seg_tokens / d)
    n = len(segs)
    base = {"window": window, "segments": n, "rising_segments": rising, "pp": pp, "tokens": tokens,
            "span": [segs[0][0], segs[-1][1]]}
    if rising < MIN_SEGMENTS:
        return {**base, "ok": False, "why": f"too few samples: {rising} rising segment(s), need {MIN_SEGMENTS}"}
    if pp < MIN_PP:
        return {**base, "ok": False, "why": f"too few samples: {pp:g} pp of rise in total, need {MIN_PP}"}
    if pp < 2 * n:
        return {**base, "ok": False, "why": f"too uncertain: {pp:g} pp over {n} segments; integer readings "
                                             f"allow +-{n} pp, need pp >= {2 * n}"}
    if tokens == 0:
        return {**base, "ok": False, "why": "no metered tokens inside the segments (transcripts missing?)"}
    per_segment.sort()
    k = len(per_segment)
    seg_min, seg_max = per_segment[0], per_segment[-1]
    seg_median = per_segment[k // 2] if k % 2 else (per_segment[k // 2 - 1] + per_segment[k // 2]) / 2
    spread = seg_max / seg_min if seg_min > 0 else float("inf")
    # The printed range is never narrower than the data: it spans both the integer-rounding range of the
    # pooled figure and every rising segment's own figure.
    q_low, q_high = tokens / (pp + n), tokens / (pp - n)
    return {**base, "ok": True, "tokens_per_pp": round(tokens / pp),
            "low": round(min(q_low, seg_min)), "high": round(max(q_high, seg_max)),
            "rounding_low": round(q_low), "rounding_high": round(q_high),
            "segment_min": round(seg_min), "segment_median": round(seg_median), "segment_max": round(seg_max),
            "spread": None if spread == float("inf") else round(spread, 2),
            "reliable": spread <= MAX_SPREAD,
            "tokens_per_pp_excl_cache_read": round(no_cache_read / pp)}


def all_project_files(projects_root: Path, since: float | None) -> list[tuple[Path, bool]]:
    from cimcime import worker_meter

    files: list[tuple[Path, bool]] = []
    for project in sorted(p for p in projects_root.glob("*") if p.is_dir()):
        files += worker_meter.project_files(project, since=since)
    return files


def _fmt_t(t: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%MZ")


def format_result(r: dict) -> str:
    name = {"five_hour": "5-hour", "seven_day": "7-day"}[r["window"]]
    if not r["ok"]:
        extra = (f" [{r['segments']} segments, {r['pp']:g} pp, {r['tokens']:,} tokens]" if "segments" in r else "")
        return f"{name}: cannot calibrate: {r['why']}{extra}"
    line = (f"{name}: {r['tokens_per_pp']:,} tokens per pp pooled (range {r['low']:,} .. {r['high']:,}; "
            f"per segment min {r['segment_min']:,} / median {r['segment_median']:,} / max {r['segment_max']:,}; "
            f"{r['tokens_per_pp_excl_cache_read']:,} excluding cache reads) from {r['segments']} segments, "
            f"{r['pp']:g} pp, {r['tokens']:,} tokens, {_fmt_t(r['span'][0])} .. {_fmt_t(r['span'][1])}")
    if not r["reliable"]:
        factor = f"{r['spread']:g}" if r["spread"] is not None else "unbounded (a segment had no tokens)"
        line += (f"\n  UNRELIABLE for setting a cap: per-segment figures differ by a factor of {factor} "
                 f"(limit {MAX_SPREAD:g}); a cap set from the pooled figure can be off by that much")
    return line


def coverage_note(readings: list[dict]) -> str | None:
    """Say so when the history is shorter than the 7-day window (usage.json keeps only recent checks)."""
    if not readings:
        return None
    days = (readings[-1]["t"] - readings[0]["t"]) / 86400
    if days >= WINDOWS["seven_day"] / 86400:
        return None
    return (f"History covers {days:.1f} days (usage.json keeps only the most recent checks): the 7-day figure "
            "has not seen a full 7-day window.")


CAVEAT = ("Not a bound in either direction. Usage without a transcript here (claude.ai, other machines, claude -p "
          "without session persistence) adds pp but no tokens, which understates the figure. A window reset "
          "followed by a rise past the previous value inside one check gap reads as a small rise, which overstates "
          "it; history rows carry no reset time, so this cannot be detected. Valid for the period's model mix only. "
          "Reading times are monitor check times (up to one check stale).")


def run(argv: list[str]) -> int:
    import argparse

    from cimcime import worker_meter
    from cimcime.workqueue import state_dir

    p = argparse.ArgumentParser(prog="cimcime usage-calibrate", description="Tokens per percentage point of the usage windows")
    p.add_argument("--state-dir", type=Path, default=None, help="default: $CIMCIME_STATE_DIR or ~/.local/state/cimcime")
    p.add_argument("--projects-dir", type=Path, default=Path.home() / ".claude" / "projects",
                   help="Claude Code transcripts root (all projects; the windows are account-wide)")
    p.add_argument("--json", action="store_true", dest="as_json")
    a = p.parse_args(argv)
    sd = a.state_dir or state_dir()
    readings = load_readings(sd)
    since = readings[0]["t"] if readings else None
    calls = worker_meter.load_calls(all_project_files(a.projects_dir, since)) if readings else []
    results = {w: calibrate(readings, calls, w) for w in WINDOWS}
    if a.as_json:
        print(json.dumps({"readings": len(readings), "results": results, "coverage": coverage_note(readings),
                          "caveat": CAVEAT}, indent=2))
    else:
        print(f"usage readings: {len(readings)}" + (f" ({_fmt_t(readings[0]['t'])} .. {_fmt_t(readings[-1]['t'])})" if readings else ""))
        for r in results.values():
            print(format_result(r))
        if coverage_note(readings):
            print(coverage_note(readings))
        print(CAVEAT)
    return 0
