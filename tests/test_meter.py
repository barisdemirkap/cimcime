import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from cimcime import cli, job_log, meter

NOW = 1_798_000_000.0
DAY = 86400


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def _call(mid, t, model="claude-opus-5-6", tokens=(1, 10, 100, 5), entrypoint="cli", text="SECRET", lines=2, **extra):
    fresh, write, read, out = tokens
    usage = {"input_tokens": fresh, "cache_creation_input_tokens": write, "cache_read_input_tokens": read,
             "output_tokens": out}
    rec = {"type": "assistant", "timestamp": _iso(t), "entrypoint": entrypoint,
           "message": {"id": mid, "model": model, "usage": usage, "content": [{"type": "text", "text": text}]}, **extra}
    return [rec] * lines  # one API message is written once per content block


def _write(path, *calls):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for c in calls for r in c))
    os.utime(path, (NOW, NOW))


def _agent(project, name, description, *calls, finished=True, agent_type="worker", session="s1"):
    path = project / session / "subagents" / f"agent-{name}.jsonl"
    _write(path, *calls)
    meta = {"agentType": agent_type, "description": description}
    path.with_suffix(".meta.json").write_text(json.dumps({**meta, "finished": True} if finished else meta))


@pytest.fixture
def projects(tmp_path):
    root = tmp_path / "projects"
    a, b = root / "a", root / "b"
    _write(a / "s1.jsonl", _call("m1", NOW - 100), _call("m2", NOW - 90))
    _write(b / "h1.jsonl", _call("h1", NOW - 80, "claude-sonnet-5-6", entrypoint="sdk-cli"))
    _agent(a, "aaaaaa1", "[edit high low] SECRET title", _call("e1", NOW - 70), _call("e2", NOW - 60), _call("e3", NOW - 50))
    _agent(a, "aaaaaa2", "[edit low low] two", _call("e4", NOW - 40, "claude-sonnet-5-6"))
    _agent(a, "aaaaaa3", "no tag", _call("u1", NOW - 30), finished=False)
    _agent(b, "bbbbbb1", "[tests low low] other project", _call("t1", NOW - 20))
    return root


def _log(root, **outcomes):
    """The job log of project `a`, with outcomes recorded the way `cimcime jobs outcome` does."""
    with closing(job_log.connect()) as db:
        job_log.sync(db, root / "a", NOW)
        for job, outcome in outcomes.items():
            job_log.record_outcome(db, job, outcome)


def _measure(root, days=7, until=NOW):
    return meter.measure(until - days * DAY, until, root, now=NOW)


def test_totals_split_and_each_message_counted_once(projects):
    r = _measure(projects)
    assert r["total"] == {"calls": 9, "fresh_input": 9, "cache_write": 90, "cache_read": 900, "output": 45, "tokens": 1044}


def test_by_source_and_model(projects):
    r = _measure(projects)
    assert {k: (g["runs"], g["calls"]) for k, g in r["by_source"].items()} == {
        "main session": (1, 2), "headless run": (1, 1), "agent": (4, 6)}
    assert {k: g["calls"] for k, g in r["by_model"].items()} == {"claude-opus-5-6": 7, "claude-sonnet-5-6": 2}
    for part in ("by_source", "by_model"):
        assert sum(g["tokens"] for g in r[part].values()) == r["total"]["tokens"]


def test_calls_per_job_by_kind(projects):
    kinds = _measure(projects)["by_kind"]
    edit = kinds["edit"]
    assert (edit["jobs"], edit["calls"], edit["calls_per_job"], edit["median_calls"]) == (2, 4, 2.0, 2.0)
    assert set(kinds) == {"edit", "tests", "untagged"}


def test_only_calls_inside_the_period_count(projects):
    _agent(projects / "a", "cccccc1", "[review low low] long", _call("old", NOW - 8 * DAY), _call("new", NOW - 10))
    r = _measure(projects)
    assert r["by_kind"]["review"]["calls"] == 1
    assert _measure(projects, until=NOW - 65)["by_kind"]["edit"]["calls"] == 1  # `until` cuts too


def test_a_message_repeated_in_a_second_file_counts_once(projects):
    _write(projects / "a" / "s2.jsonl", _call("m1", NOW - 100), _call("m3", NOW - 10))
    assert _measure(projects)["total"]["calls"] == 10


def test_outcome_coverage_against_the_gate(projects):
    _log(projects, aaaaaa1="accepted")
    o = _measure(projects)["outcomes"]
    assert (o["overall"]["finished"], o["overall"]["recorded"], o["overall"]["coverage"]) == (3, 1, pytest.approx(1 / 3))
    assert o["gate_met"] is False
    assert (o["by_kind"]["edit"]["finished"], o["by_kind"]["edit"]["recorded"]) == (2, 1)
    assert "untagged" not in o["by_kind"]  # that job has not finished
    assert (o["job_log"]["finished"], o["job_log"]["recorded"]) == (2, 1)  # project b is not in the log


def test_gate_is_met_at_exactly_half_and_not_by_rounding(projects):
    assert meter.coverage([True, False])["met"] is True
    assert meter.coverage([True] * 499 + [False] * 501)["met"] is False
    assert meter.coverage([]) == {"finished": 0, "recorded": 0, "coverage": None, "met": None}


@pytest.mark.parametrize("days,named", [(2, "2 days"), (7, "7 days"), (1, "1 day"), (0.5, "0.5 days")])
def test_the_coverage_line_names_its_period(projects, days, named):
    _log(projects, aaaaaa1="accepted")
    (line,) = [x for x in meter.format_report(_measure(projects, days=days)).splitlines() if x.startswith("outcome coverage")]
    assert f"over {named} (" in line and "33.3%" in line and "NOT met" in line
    assert f"{meter._time(NOW - days * DAY)} to {meter._time(NOW)}" in line


@pytest.mark.parametrize("description", [
    "[pinned:SECRETWORD low low] x", "[pinned:opus-SECRETWORD low low] x", "[SECRETWORD low low] x",
    "[edit SECRETWORD SECRETWORD] x", "[edit low low SECRETWORD] x", "[edit low low written SECRETWORD] x",
    "[pinned SECRETWORD] x", "[edit:SECRETWORD low low] x", "[SECRETWORD", {"SECRETWORD": 1}])
def test_free_text_in_a_tag_never_reaches_the_output(projects, description, capsys):
    _agent(projects / "a", "dddddd1", description, _call("d1", NOW - 5))
    _log(projects)
    for extra in ([], ["--json"]):
        assert cli._local_command(["meter", "--projects-dir", str(projects), "--until", _iso(NOW), *extra]) == 0
        assert "SECRET" not in capsys.readouterr().out


def test_missing_or_broken_job_log_makes_coverage_unknown_not_zero(projects, monkeypatch, tmp_path):
    for path in (tmp_path / "none.db", tmp_path / "bad.db"):
        monkeypatch.setenv(job_log.LOG_ENV, str(path))
        o = _measure(projects)["outcomes"]
        assert o["overall"]["finished"] == 3 and o["overall"]["recorded"] is None and o["gate_met"] is None
        assert "unknown" in meter.format_report(_measure(projects))
        (tmp_path / "bad.db").write_text("junk " * 100)
    assert not (tmp_path / "none.db").exists()


def test_unknowns_are_named(projects):
    no_usage = _call("x1", NOW - 5, entrypoint=None)
    no_usage[0]["message"].pop("usage")
    _write(projects / "a" / "s3.jsonl", no_usage, _call("x2", NOW - 5, entrypoint=None))
    with (projects / "a" / "s3.jsonl").open("a") as fh:
        fh.write('{"type": "assistant", broken\n')
    r = _measure(projects)
    assert r["unknown"]["calls_without_usage"] == 1 and r["unknown"]["unreadable_records"] == 1
    assert r["by_source"]["unknown start"]["calls"] == 1
    text = meter.format_report(r)
    assert "1 call(s) without a usage record" in text and "1 unreadable" in text


def test_report_changes_nothing_and_shows_no_text(projects, tmp_path, monkeypatch, capsys):
    _log(projects, aaaaaa1="accepted")
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in tmp_path.rglob("*")}
    with closing(sqlite3.connect(job_log.log_path())) as db:
        rows = list(db.execute("SELECT * FROM jobs"))
    args = ["meter", "--projects-dir", str(projects), "--until", _iso(NOW)]
    assert cli._local_command(args) == 0
    human = capsys.readouterr().out
    assert cli._local_command([*args, "--json"]) == 0
    raw = capsys.readouterr().out
    assert json.loads(raw)["total"]["tokens"] == 1044
    for out in (human, raw):
        assert "SECRET" not in out and "other project" not in out and "aaaaaa1" not in out
    assert {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in tmp_path.rglob("*")} == before
    with closing(sqlite3.connect(job_log.log_path())) as db:
        assert list(db.execute("SELECT * FROM jobs")) == rows


def test_no_transcripts_is_an_error_not_a_zero(tmp_path, capsys):
    assert cli._local_command(["meter", "--projects-dir", str(tmp_path / "none")]) == 1
    assert "0" not in capsys.readouterr().out.replace(str(tmp_path), "")


def test_empty_period_says_so(projects, capsys):
    assert cli._local_command(["meter", "--projects-dir", str(projects), "--until", "2020-01-08T00:00:00Z"]) == 0
    assert "no calls found" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["--days", "0"], ["--days", "nan"], ["--until", "2026-12-25"], ["--until", "x"]])
def test_bad_period_is_refused(projects, args):
    with pytest.raises(SystemExit):
        cli._local_command(["meter", "--projects-dir", str(projects), *args])
