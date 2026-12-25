"""Per-job log (`cimcime jobs`): numbers from subagent transcripts, first-check outcomes, warnings."""
import json
import os
from contextlib import closing
from datetime import datetime, timezone

import pytest

from cimcime import job_log, monitor
from cimcime.cli import _local_command

NOW = 1_800_000_000.0
SECRET = "the prompt text nobody may log"


def _ts(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def _call(mid, t, cached=0, other=0, out=0, model="claude-fable-5-2", tools=()):
    """One API response as Claude Code writes it: one record per content block, usage repeated."""
    usage = {"input_tokens": 0, "cache_creation_input_tokens": other, "cache_read_input_tokens": cached, "output_tokens": out}
    blocks = [{"type": "text", "text": SECRET}, *({"type": "tool_use", "id": i, "name": "Bash", "input": {}} for i in tools)]
    return [{"type": "assistant", "timestamp": _ts(t), "message": {"id": mid, "model": model, "usage": usage, "content": [b]}}
            for b in blocks]


def _job(root, name, records, description="[design high low] Title", finished=True, mtime=NOW - 300, **meta):
    d = root / "session-1" / "subagents"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"agent-{name}.jsonl"
    head = {"type": "user", "timestamp": _ts(NOW - 600), "message": {"content": SECRET}}
    path.write_text("\n".join(json.dumps(r) for r in [head, *records]) + "\n")
    info = {"agentType": "worker", "description": description, "spawnDepth": 1, **meta}
    path.with_suffix(".meta.json").write_text(json.dumps(info | ({"finished": True} if finished else {})))
    for p in (path, path.with_suffix(".meta.json")):
        os.utime(p, (mtime, mtime))
    return path


@pytest.fixture
def db():
    with closing(job_log.connect()) as conn:
        yield conn


def _simple(root, name, kind="edit", model="claude-opus-5-6", raw=1000, **kw):
    return _job(root, name, _call(f"m-{name}", NOW - 500, other=raw, model=model), f"[{kind}] {name}", **kw)


def test_row_from_a_transcript(tmp_path, db):
    records = _call("a", NOW - 500, cached=100, other=50, out=10, tools=("t1", "t2")) + _call("b", NOW - 300, cached=150, other=5, out=20)
    _job(tmp_path, "abc123def", records, "[architecture high high written] Target design")
    assert job_log.sync(db, tmp_path, NOW) == 1
    [row] = job_log.jobs(db)
    expected = {"id": "abc123def", "session": "session-1", "kind": "architecture", "complexity": "high", "risk": "high",
                "written": 1, "title": "Target design", "model": "fable", "calls": 2, "tool_calls": 2, "raw": 335,
                "cached": 250, "other": 85, "peak_context": 155, "duration_s": 300, "state": "finished",
                "agent_type": "worker", "depth": 1, "outcome": "unknown"}
    assert {k: row[k] for k in expected} == expected


def test_no_prompt_or_message_text_is_stored(tmp_path, db):
    _job(tmp_path, "abc123def", _call("a", NOW - 500, other=5, tools=("t",)))
    job_log.sync(db, tmp_path, NOW)
    assert SECRET not in "\n".join(db.iterdump())


@pytest.mark.parametrize("description,kind,complexity,risk,title", [
    ("[edit] Fix", "edit", "med", "low", "Fix"),
    ("[planning high med] Old tag", "planning", "high", "unknown", "Old tag"),
    ("[pinned:opus low] x", "pinned:opus", "low", "low", "x"),
    ("[pinned:claude-opus-5-5 low] x", "pinned:opus", "low", "low", "x"),
    ("[pinned:SECRETWORD low low] x", "pinned", "low", "low", "x"),
    ("[pinned:opus-SECRETWORD low low] x", "pinned:opus", "low", "low", "x"),
    ("[pinned: low low] x", "pinned", "low", "low", "x"),
    ("Narrow review", "untagged", "unknown", "unknown", "Narrow review"),
    ("[WIP] odd", "untagged", "unknown", "unknown", "[WIP] odd"),
    (None, "untagged", "unknown", "unknown", ""),
])
def test_tags_are_read_leniently(description, kind, complexity, risk, title):
    tag = job_log.read_tag(description)
    assert (tag["kind"], tag["complexity"], tag["risk"], tag["title"]) == (kind, complexity, risk, title)


def test_broken_transcripts_lose_nothing_else(tmp_path, db):
    bad = _job(tmp_path, "bad111", [])
    bad.write_text('{"type": "assistant", broken\n[1]\n{"type":"assistant","message":null}\n')
    half = _simple(tmp_path, "half22")
    half.write_text(half.read_text() + '{"type": "assistant", "mess')
    half.with_suffix(".meta.json").write_text("not json")
    _simple(tmp_path, "good33")
    job_log.sync(db, tmp_path, NOW)
    assert {r["id"]: r["kind"] for r in job_log.jobs(db)} == {"half22": "untagged", "good33": "edit"}


def test_sync_is_incremental_and_keeps_outcomes(tmp_path, db):
    _simple(tmp_path, "aaa111")
    _simple(tmp_path, "run222", finished=False)
    assert job_log.sync(db, tmp_path, NOW) == 2
    job_log.record_outcome(db, "aaa111", "accepted")
    # only the running job is read again although neither file changed; much later it counts as stopped
    assert job_log.sync(db, tmp_path, NOW + 7200) == 1
    assert {r["id"]: r["state"] for r in job_log.jobs(db)} == {"aaa111": "finished", "run222": "stopped"}
    _simple(tmp_path, "aaa111", raw=5000, mtime=NOW + 7200)  # resumed
    assert job_log.sync(db, tmp_path, NOW + 7300) == 1
    [row] = [r for r in job_log.jobs(db) if r["id"] == "aaa111"]
    assert row["raw"] == 5000 and row["outcome"] == "accepted"
    # another project directory has its own marker, and a deleted transcript keeps its row
    other = tmp_path / "other"
    _simple(other, "bbb333")
    assert job_log.sync(db, other, NOW + 7400) == 1
    assert len(job_log.jobs(db)) == 3


def test_outcome_rules(tmp_path, db):
    _simple(tmp_path, "abc1234")
    _simple(tmp_path, "abc1239")
    _simple(tmp_path, "run2222", finished=False)
    job_log.sync(db, tmp_path, NOW)
    for job, why in (("abc", "6 characters"), ("abc123", "2 jobs match"), ("zzzzzz", "0 jobs match"), ("run2222", "still running")):
        with pytest.raises(ValueError, match=why):
            job_log.record_outcome(db, job, "accepted")
    with pytest.raises(ValueError, match="outcome must be"):
        job_log.record_outcome(db, "abc1234", "great")
    job_log.record_outcome(db, "agent-abc1234", "reworked")
    with pytest.raises(ValueError, match="first check counts"):  # accepted after rework is not a first-check success
        job_log.record_outcome(db, "abc1234", "accepted")
    assert job_log.record_outcome(db, "abc1234", "failed", force=True)["outcome"] == "failed"


def _rows(kind, outcomes, model="opus", raw=100):
    return [{"id": f"{kind}{i}", "kind": kind, "model": model, "raw": raw, "cached": raw // 2, "peak_context": 1,
             "outcome": o, "title": "t", "state": "finished"} for i, o in enumerate(outcomes)]


def test_unknown_is_never_success():
    s = job_log.summarize(_rows("edit", ["accepted", "failed", "unknown", "unknown"]), None)
    [g] = s["groups"]
    assert (g["known"], g["accepted"], g["unknown"], g["success_rate"]) == (2, 1, 2, 0.5)
    only_unknown = job_log.summarize(_rows("edit", ["unknown"] * 9), None)
    assert only_unknown["groups"][0]["success_rate"] is None and only_unknown["warnings"] == []
    assert "none recorded, 9 unknown" in job_log.headline(only_unknown, 7)


@pytest.mark.parametrize("outcomes,warns", [
    (["accepted"] * 4 + ["reworked"], False),                    # exactly 80%
    (["accepted"] * 3 + ["reworked", "failed"], True),
    (["accepted"] + ["failed"] * 3 + ["unknown"] * 9, False),    # 4 known: too few
])
def test_success_warning(outcomes, warns):
    assert bool(job_log.summarize(_rows("edit", outcomes), None)["warnings"]) is warns


def test_success_warning_is_per_kind_across_models():
    rows = _rows("edit", ["accepted", "failed", "failed"]) + _rows("edit", ["accepted", "failed"], "sonnet")
    s = job_log.summarize(rows, None)
    assert len(s["groups"]) == 2 and s["warnings"] == ["edit: first-check success 40% (2 of 5 known) is under 80%"]


def test_fable_budget_warning_and_share():
    rows = _rows("design", ["unknown"], "fable", 2_500_001) + _rows("decision", ["unknown"], "fable", 2_500_000) + _rows(
        "edit", ["unknown"], "opus", 4_999_999)
    s = job_log.summarize(rows, 2_500_000)
    assert s["fable"] == {"jobs": 2, "raw": 5_000_001, "share": 0.5}
    [w] = s["warnings"]
    assert w.startswith("1 Fable job(s) over the 2.5M budget") and "design0" in w
    assert job_log.summarize(rows, None)["warnings"] == []


@pytest.mark.parametrize("value,budget,warns", [("1_000_000", 1_000_000, False), ("0", None, False),
                                                ("-1", 2_500_000, True), ("5M", 2_500_000, True)])
def test_budget_env(monkeypatch, value, budget, warns):
    monkeypatch.setenv(job_log.BUDGET_ENV, value)
    got, warning = job_log.fable_budget()
    assert got == budget and bool(warning) is warns


@pytest.mark.parametrize("body,budget,warns", [("[models]\nfable_job_budget = 3000000\n", 3_000_000, False), ("", 2_500_000, False),
                                               ("[models]\nfable_job_budget = true\n", 2_500_000, True), ("not toml", 2_500_000, True)])
def test_budget_config(monkeypatch, tmp_path, body, budget, warns):
    monkeypatch.delenv(job_log.BUDGET_ENV)
    (tmp_path / "cimcime.toml").write_text(body)
    monkeypatch.setenv("CIMCIME_CONFIG", str(tmp_path / "cimcime.toml"))
    got, warning = job_log.fable_budget()
    assert got == budget and bool(warning) is warns


def test_cli_and_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(tmp_path))
    monkeypatch.setattr(job_log.time, "time", lambda: NOW)
    _job(tmp_path, "abc123def", _call("a", NOW - 500, cached=3_000_000, other=10), "[design high low] Big one")
    assert _local_command(["jobs", "outcome", "abc123", "accepted"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["outcome"] == "accepted" and out["over_budget"] is True
    assert _local_command(["jobs", "outcome", "abc123", "failed"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert _local_command(["jobs"]) == 0
    text = capsys.readouterr().out
    assert "100% of 1" in text and "WARNING 1 Fable job(s) over" in text
    assert _local_command(["jobs", "--days", "3", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["fable"]["share"] == 1.0
    assert _local_command(["jobs", "list", "--kind", "design", "--model", "fable"]) == 0
    assert "Big one" in capsys.readouterr().out
    lines = job_log.status_lines(NOW)
    assert "Fable 100%" in lines[0] and "WARNING" in lines[1]


def test_a_corrupt_log_is_reported_and_status_survives(tmp_path, monkeypatch, capsys):
    broken = tmp_path / "jobs.db"
    broken.write_text("this is not a database, but it is long enough to be read as one" * 20)
    monkeypatch.setenv("CIMCIME_JOB_LOG", str(broken))
    assert _local_command(["jobs"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert "jobs: unknown (DatabaseError)" in monitor.snapshot()


@pytest.mark.parametrize("description,raw", [("[edit] lone \ud800 surrogate", 10), ("[edit] huge count", 10**30)])
def test_a_bad_row_is_skipped_and_reported(tmp_path, monkeypatch, capsys, description, raw):
    monkeypatch.setenv("CIMCIME_TRANSCRIPT_DIR", str(tmp_path))
    monkeypatch.setattr(job_log.time, "time", lambda: NOW)
    _simple(tmp_path, "aaa111")
    _job(tmp_path, "bad222", _call("b", NOW - 500, other=raw), description)
    _simple(tmp_path, "ccc333")
    warning = "1 job(s) skipped, not in these numbers: agent-bad222"
    for _ in range(2):  # the second run reads nothing new and must still say so
        assert _local_command(["jobs"]) == 0
        assert f"WARNING {warning}" in capsys.readouterr().out
    assert _local_command(["jobs", "list"]) == 0
    text = capsys.readouterr().out
    assert "aaa111" in text and "ccc333" in text and f"WARNING {warning}" in text
    assert _local_command(["jobs", "list", "--json"]) == 0
    out = capsys.readouterr()
    assert [r["id"] for r in json.loads(out.out)] == ["aaa111", "ccc333"] and warning in out.err
    assert any(warning in line for line in job_log.status_lines(NOW))
    _simple(tmp_path, "bad222")  # repaired: logged, no longer reported
    assert _local_command(["jobs"]) == 0
    assert "skipped" not in capsys.readouterr().out
