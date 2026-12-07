"""`cimcime context-report` (memory plan section 10, phase 0): per-session context, cache, growth sources,
reset simulation, incidents, background agents that ended without a result. Synthetic transcripts only."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cimcime import context_report as cr
from cimcime.cli import _local_command

T0 = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
MARKER = {"type": "agent-setting", "agentSetting": "cimcime"}


def _ts(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _call(n: int, minutes: float, ctx: int, *, read: int | None = None, write: int = 0, out: int = 100,
          tools: list[dict] | None = None, text: str = "", sidechain: bool = False) -> dict:
    read = ctx - write - 10 if read is None else read
    content = ([{"type": "text", "text": text}] if text else []) + (tools or [])
    return {"type": "assistant", "isSidechain": sidechain, "timestamp": _ts(minutes),
            "message": {"id": f"msg_{n}", "model": "claude-opus-5-5", "content": content,
                        "usage": {"input_tokens": 10, "cache_read_input_tokens": read,
                                  "cache_creation_input_tokens": write, "output_tokens": out,
                                  "cache_creation": {"ephemeral_1h_input_tokens": write,
                                                     "ephemeral_5m_input_tokens": 0}}}}


def _user(minutes: float, content, origin: dict | None = None) -> dict:
    rec = {"type": "user", "isSidechain": False, "timestamp": _ts(minutes), "message": {"role": "user", "content": content}}
    if origin:
        rec["origin"] = origin
    return rec


def _tool_result(minutes: float, tool_id: str, text: str) -> dict:
    return _user(minutes, [{"type": "tool_result", "tool_use_id": tool_id, "content": text}])


def _write(path: Path, records: list[dict], marker: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ([json.dumps(MARKER)] if marker else []) + [json.dumps(r) for r in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _channel(minutes: float, mid: int) -> dict:
    text = (f'<channel source="plugin:telegram:telegram" chat_id="1" message_id="{mid}" user="1" '
            f'ts="{_ts(minutes)}">\nhello\n</channel>')
    return _user(minutes, text, origin={"kind": "channel", "server": "plugin:telegram:telegram"})


def _reply(n: int, minutes: float, ctx: int) -> dict:
    return _call(n, minutes, ctx, tools=[{"type": "tool_use", "id": f"toolu_r{n}",
                                          "name": "mcp__plugin_telegram_telegram__reply", "input": {"text": "hi"}}])


def test_scan_counts_calls_once_per_message_id_and_skips_sidechain(tmp_path) -> None:
    recs = [_call(1, 0, 30_000, write=10_000), _call(1, 0, 30_000, write=10_000), _call(2, 1, 32_000),
            _call(3, 2, 90_000, sidechain=True)]
    s = cr.scan_session(_write(tmp_path / "a.jsonl", recs))
    assert [c.ctx for c in s.calls] == [30_000, 32_000]
    assert s.calls[0].cache_write == 10_000 and s.calls[0].write_1h == 10_000


def test_compactions_are_read_from_the_boundary_record(tmp_path) -> None:
    boundary = {"type": "system", "subtype": "compact_boundary", "timestamp": _ts(10),
                "compactMetadata": {"trigger": "auto", "preTokens": 151_000, "postTokens": 42_000, "durationMs": 70_000}}
    s = cr.scan_session(_write(tmp_path / "a.jsonl", [_call(1, 0, 150_000), boundary, _call(2, 11, 43_000)]))
    (c,) = s.compactions
    assert (c.pre, c.post, c.duration_ms, c.trigger) == (151_000, 42_000, 70_000, "auto")
    assert c.started == T0 + timedelta(minutes=10) - timedelta(milliseconds=70_000)


def test_growth_sources_by_kind(tmp_path) -> None:
    recs = [
        _call(1, 0, 30_000, text="I will do it", tools=[
            {"type": "tool_use", "id": "toolu_c", "name": "Bash", "input": {"command": "uv run python -m cimcime.cli queue next"}},
            {"type": "tool_use", "id": "toolu_b", "name": "Bash", "input": {"command": "ls"}}]),
        _tool_result(1, "toolu_c", "x" * 500),
        _tool_result(1, "toolu_b", "y" * 70),
        _user(2, "<task-notification>\n<tool-use-id>toolu_z</tool-use-id>\n</task-notification>"),
        _channel(3, 5),
    ]
    g = cr.scan_session(_write(tmp_path / "a.jsonl", recs)).growth
    assert g["cimcime CLI"] == 500
    assert g["other Bash"] == 70
    assert g["own text"] == len("I will do it")
    assert g["notifications and channel events"] > 0


def test_background_agent_completion_and_causes(tmp_path) -> None:
    agent = lambda i: {"type": "tool_use", "id": f"toolu_a{i}", "name": "Agent",  # noqa: E731
                       "input": {"description": f"job {i}", "prompt": "p", "subagent_type": "claude",
                                 "run_in_background": True}}
    done = [_call(1, 0, 30_000, tools=[agent(1), agent(2)]),
            _tool_result(0.1, "toolu_a1", "Async agent launched successfully.\nagentId: aaa1 (internal)"),
            _tool_result(0.1, "toolu_a2", "Async agent launched successfully.\nagentId: aaa2 (internal)"),
            _user(5, "<task-notification>\n<tool-use-id>toolu_a1</tool-use-id>\n<status>completed</status></task-notification>"),
            _call(2, 6, 31_000)]
    first = _write(tmp_path / "s1.jsonl", done)
    second = _write(tmp_path / "s2.jsonl", [_call(3, 10, 30_000)])
    report = cr.build_report([first, second], now=T0 + timedelta(hours=5), days=7)
    lost = report["agents"]["without_result"]
    assert report["agents"]["dispatched"] == 2
    assert [(a["description"], a["cause"]) for a in lost] == [("job 2", "restart: next session started 4 min later")]


def test_agent_message_handback_counts_as_a_result(tmp_path) -> None:
    recs = [_call(1, 0, 30_000, tools=[{"type": "tool_use", "id": "toolu_a1", "name": "Agent", "input": {"description": "d"}}]),
            _tool_result(0.1, "toolu_a1", "Async agent launched successfully.\nagentId: abc123 (internal)"),
            _user(3, '<agent-message from="abc123">\n[Subagent hand-back] done</agent-message>')]
    s = cr.scan_session(_write(tmp_path / "a.jsonl", recs))
    assert s.dispatches[0].completed


def test_simulation_resets_at_threshold() -> None:
    ctxs = [40_000 + 10_000 * i for i in range(30)]  # 40k .. 330k
    saved, resets = cr.simulate(ctxs, threshold=150_000, reset_to=40_000)
    assert resets == 2
    assert saved > 0
    assert cr.simulate(ctxs, threshold=400_000, reset_to=40_000) == (0, 0)


def test_simulation_follows_a_real_compaction_drop() -> None:
    ctxs = [100_000, 140_000, 40_000, 50_000]  # real compaction between 2 and 3
    assert cr.simulate(ctxs, threshold=150_000, reset_to=40_000) == (0, 0)


def test_report_aggregates_and_reply_latency_during_compaction(tmp_path) -> None:
    boundary = {"type": "system", "subtype": "compact_boundary", "timestamp": _ts(30),
                "compactMetadata": {"trigger": "auto", "preTokens": 160_000, "postTokens": 40_000, "durationMs": 60_000}}
    recs = [_call(1, 0, 100_000), _channel(1, 10), _reply(2, 2, 110_000),
            _channel(29.5, 11),  # arrives while the compaction runs (29:00-30:00)
            boundary, _call(3, 31, 41_000), _reply(4, 32, 42_000)]
    report = cr.build_report([_write(tmp_path / "a.jsonl", recs)], now=T0 + timedelta(hours=1), days=7)
    assert report["calls"] == 4
    assert report["context"]["max"] == 110_000
    assert report["compactions"]["count"] == 1
    lat = report["reply_latency"]
    assert lat["all"]["n"] == 2
    assert lat["during_compaction"]["n"] == 1
    assert lat["during_compaction"]["p50_s"] == pytest.approx(150)
    assert lat["during_compaction"]["messages"][0]["message_id"] == "11"


def test_only_cimcime_sessions_in_the_window(tmp_path) -> None:
    import os

    a = _write(tmp_path / "a.jsonl", [_call(1, 0, 10_000)])
    _write(tmp_path / "b.jsonl", [_call(2, 0, 10_000)], marker=False)
    old = _write(tmp_path / "c.jsonl", [_call(3, 0, 10_000)])
    t = (T0 - timedelta(days=30)).timestamp()
    os.utime(old, (t, t))
    assert cr.session_files(tmp_path, now=T0, days=7) == [a]


def test_incidents_lists_candidates(tmp_path) -> None:
    db = tmp_path / "m.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, chat_id TEXT, direction TEXT, message_id TEXT, sent_at TEXT, text TEXT)")
    rows = [("inbound", "I told you this already", 1), ("inbound", "nice weather", 1), ("outbound", "You're right, my mistake", 2),
            ("inbound", "we said cancel it", 40)]
    for d, text, days_ago in rows:
        con.execute("INSERT INTO messages(chat_id, direction, message_id, sent_at, text) VALUES ('1',?,?,?,?)",
                    (d, str(days_ago), (T0 - timedelta(days=days_ago)).isoformat(), text))
    con.commit()
    con.close()
    found = cr.incidents(db, now=T0, days=7)
    assert [(i["direction"], i["text"][:10]) for i in found] == [("inbound", "I told you"), ("outbound", "You're rig")]


def test_cli_prints_a_text_report(tmp_path, monkeypatch, capsys) -> None:
    _write(tmp_path / "a.jsonl", [_call(1, 0, 30_000), _call(2, 1, 35_000)])
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(tmp_path))
    assert _local_command(["context-report", "--days", "3650"]) == 0
    out = capsys.readouterr().out
    assert "context per call" in out and "reset simulation" in out
    assert _local_command(["context-report", "--days", "3650", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["calls"] == 2
