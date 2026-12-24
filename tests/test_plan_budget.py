"""`cimcime plan-budget`: token rows of a plan, and the refusal of a job that would exceed one. Temp files only."""
import json
from datetime import datetime, timezone

import pytest

from cimcime.cli import _local_command
from test_job_log import _call, _job

NOW = 1_800_000_000.0
START = NOW - 550  # test_job_log's transcripts begin at NOW - 600


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CIMCIME_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CIMCIME_JOB_LOG", str(tmp_path / "jobs.db"))
    monkeypatch.delenv("CIMCIME_PLAN_BUDGET", raising=False)
    monkeypatch.setattr("time.time", lambda: NOW)
    (tmp_path / "transcripts").mkdir()
    return tmp_path


def job(env, name, title, raw, finished=True, ended=NOW - 500):
    _job(env / "transcripts", name, _call(f"m-{name}", ended, other=raw), f"[edit] {title}", finished=finished)


def plan(env, rows=None, **top):
    data = {"ceiling": "10M", "start": datetime.fromtimestamp(START, timezone.utc).isoformat(),
            "rows": rows or [{"name": "Ritz", "cap": "4M", "words": ["ritz"]},
                             {"name": "Medici", "cap": "8M", "words": ["medici"]}], **top}
    (env / "plan.json").write_text(json.dumps(data))


def run(env, capsys, *argv):
    code = _local_command(["plan-budget", *argv, "--plan", str(env / "plan.json"), "--dir", str(env / "transcripts")])
    return code, capsys.readouterr().out


def check(env, capsys, row="Ritz", estimate="1M"):
    return run(env, capsys, "check", "--row", row, "--estimate", estimate)


def meter(env, rows=(), queue=(), log="", cap="20M", **row):
    d = env / "learner"
    (d / "log").mkdir(parents=True, exist_ok=True)
    (d / "queue.json").write_text(json.dumps({"items": [{"status": s} for s in queue]}))
    (d / "log" / "tokens.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (d / "log" / "driver.log").write_text(log)
    plan(env, [{"name": "Carmack", "cap": cap, "meter": str(d), **row}], ceiling="70M")
    return d


def used(total, end=NOW - 100, measured=True):
    return {"start": end - 60, "end": end, "measured": measured, "total": total}


def test_show_sums_rows_and_lists_unmatched_and_double_jobs(env, capsys):
    plan(env)
    job(env, "aaaaaa1", "Ritz topic 2", 1_000_000)
    job(env, "bbbbbb2", "Ritz and Medici shared", 500_000)
    job(env, "cccccc3", "something else", 200_000)
    job(env, "dddddd4", "Ritz before the plan", 900_000, ended=START - 30)
    code, out = run(env, capsys, "show")
    assert code == 0
    rows = {line.split()[0]: line.split()[1:] for line in out.splitlines() if line}
    assert rows["Ritz"] == ["1.50M", "0.00M", "4.00M", "2.50M"]
    assert rows["Medici"] == ["0.50M", "0.00M", "8.00M", "7.50M"]
    assert rows["total"] == ["1.50M", "0.00M", "10.00M", "8.50M"]  # the shared job once
    assert "more than one row" in out and "bbbbbb2" in out and "Ritz, Medici" in out
    assert "no row" in out and "cccccc3" in out


def test_explicit_job_id_beats_title_words_and_used_is_added(env, capsys):
    plan(env, [{"name": "Ritz", "cap": "4M", "jobs": ["bbbbbb"], "used": "1M"},
               {"name": "Medici", "cap": "8M", "words": ["medici"]}])
    job(env, "bbbbbb2", "Medici step", 500_000)
    out = run(env, capsys, "show")[1]
    assert "Ritz" in out and "1.50M" in out and "more than one row" not in out


def test_check_allows_up_to_the_cap_and_refuses_over_it(env, capsys):
    plan(env)
    job(env, "aaaaaa1", "Ritz topic 2", 2_500_000)
    assert check(env, capsys, estimate="1.5M")[0] == 0
    code, out = check(env, capsys, estimate="1.6M")
    assert code == 1 and "row Ritz" in out and "4.00M" in out


def test_check_refuses_over_the_ceiling(env, capsys):
    plan(env, ceiling="3M")
    job(env, "aaaaaa1", "Medici step", 2_500_000)
    code, out = check(env, capsys)
    assert code == 1 and "ceiling" in out


def test_running_job_counts_the_larger_of_use_and_estimate(env, capsys):
    job(env, "aaaaaa1", "Ritz running", 1_000_000, finished=False)
    plan(env, estimates={"aaaaaa": "3.5M"})
    code, out = check(env, capsys)
    assert code == 1 and "row Ritz" in out
    assert "3.50M" in run(env, capsys, "show")[1]
    plan(env, estimates={"aaaaaa": "100k"})
    assert check(env, capsys, estimate="3M")[0] == 0  # use so far 1M is larger
    assert check(env, capsys, estimate="3.1M")[0] == 1


def test_running_job_without_estimate_is_a_refusal(env, capsys):
    job(env, "aaaaaa1", "Ritz running", 1000, finished=False)
    plan(env)
    code, out = check(env, capsys, row="Medici")
    assert code == 1 and "unknown" in out and "aaaaaa1" in out


def test_meter_counts_runs_that_ended_after_the_start(env, capsys):
    meter(env, [used(3_000_000), used(9_000_000, end=START - 5)], queue=["done", "pending"],
          log="t run start due=1\nt run end exit=0\n")
    code, out = check(env, capsys, row="Carmack")
    assert code == 0
    assert "3.00M" in run(env, capsys, "show")[1]


@pytest.mark.parametrize("damage", ["missing", "damaged", "empty", "unmeasured", "no queue", "active item", "open run"])
def test_unreadable_meter_is_unknown_never_zero(env, capsys, damage):
    d = meter(env, [used(1000)])
    tokens = d / "log" / "tokens.jsonl"
    if damage == "missing":
        tokens.unlink()
    elif damage == "damaged":
        tokens.write_text("{not json\n")
    elif damage == "empty":
        tokens.write_text("")
    elif damage == "unmeasured":
        meter(env, [used(None, measured=False)])
    elif damage == "no queue":
        (d / "queue.json").unlink()
    elif damage == "active item":
        meter(env, [used(1000)], queue=["active"])
    else:
        meter(env, [used(1000)], log="t run end exit=0\nt run start due=1\n")
    code, out = check(env, capsys, row="Carmack")
    assert code == 1 and "unknown" in out
    code, out = run(env, capsys, "show")
    row = next(line for line in out.splitlines() if line.startswith("Carmack"))
    assert code == 0 and "unknown" in row and "0.00M" not in row.split()[1]


BUSY = {"queue": ["active"]}


def test_run_in_progress_with_run_estimate_counts_it(env, capsys):
    meter(env, [used(3_000_000)], **BUSY, cap="6M", run_estimate="2M")
    assert check(env, capsys, row="Carmack")[0] == 0  # 3M used + 2M running + 1M new
    code, out = check(env, capsys, row="Carmack", estimate="1.1M")
    assert code == 1 and "row Carmack" in out and "running 2.00M" in out and "unknown" not in out


def test_open_run_in_driver_log_counts_run_estimate(env, capsys):
    meter(env, [used(1_000_000)], log="t run start due=1\n", run_estimate="2M")
    out = run(env, capsys, "show")[1]
    rows = {line.split()[0]: line.split()[1:] for line in out.splitlines() if line}
    assert rows["Carmack"] == ["1.00M", "2.00M", "20.00M", "17.00M"]
    assert rows["total"] == ["1.00M", "2.00M", "70.00M", "67.00M"]  # counted once


def test_idle_learner_adds_no_run_estimate(env, capsys):
    meter(env, [used(3_000_000)], queue=["done"], log="t run start due=1\nt run end exit=0\n", cap="4M",
          run_estimate="2M")
    assert check(env, capsys, row="Carmack")[0] == 0


@pytest.mark.parametrize("damage", ["missing", "damaged", "unmeasured", "no queue"])
def test_damaged_meter_with_run_estimate_is_still_unknown(env, capsys, damage):
    d = meter(env, [used(None, measured=False) if damage == "unmeasured" else used(1000)], **BUSY,
              run_estimate="1M")
    if damage == "missing":
        (d / "log" / "tokens.jsonl").unlink()
    elif damage == "damaged":
        (d / "log" / "tokens.jsonl").write_text("{not json\n")
    elif damage == "no queue":
        (d / "queue.json").unlink()
    code, out = check(env, capsys, row="Carmack")
    assert code == 1 and "unknown" in out


@pytest.mark.parametrize("extra", [{"run_estimate": "1M"}, {"meter": "x", "run_estimate": "lots"},
                                   {"meter": "x", "run_estimate": None}])
def test_misplaced_or_bad_run_estimate_is_a_damaged_plan(env, capsys, extra):
    plan(env, [{"name": "Ritz", "cap": "4M", **extra}])
    code, out = check(env, capsys)
    assert code == 1 and "damaged" in out


@pytest.mark.parametrize("text", [
    None, "{broken", "[]", '{"ceiling": "1M"}',
    '{"ceiling": "1M", "start": "2026-12-24T17:00:00", "rows": [{"name": "a", "cap": "1M"}]}',
    '{"ceiling": "1M", "start": "2026-12-24T17:00:00+03:00", "rows": [{"name": "a", "caps": "1M"}]}',
    '{"ceiling": -1, "start": "2026-12-24T17:00:00+03:00", "rows": [{"name": "a", "cap": "1M"}]}',
    '{"ceiling": NaN, "start": "2026-12-24T17:00:00+03:00", "rows": [{"name": "a", "cap": "1M"}]}',
    '{"ceiling": "1M", "start": "2026-12-24T17:00:00+03:00", "rows": [{"name": "a", "cap": "1M", "words": "a"}]}',
])
def test_missing_or_damaged_plan_is_a_refusal(env, capsys, text):
    if text is not None:
        (env / "plan.json").write_text(text)
    for argv in (("show",), ("check", "--row", "a", "--estimate", "1")):
        code, out = run(env, capsys, *argv)
        assert code == 1 and "plan" in out


def test_bad_row_or_estimate_is_a_refusal(env, capsys):
    plan(env)
    assert check(env, capsys, row="Nobody")[0] == 1
    for bad in ("0", "-1M", "lots", "nan"):
        assert run(env, capsys, "check", "--row", "Ritz", f"--estimate={bad}")[0] == 1


def test_missing_data_is_a_refusal(env, capsys):
    plan(env, [{"name": "Ritz", "cap": "4M", "jobs": ["zzzzzz"]}])
    code, out = check(env, capsys)
    assert code == 1 and "zzzzzz" in out
    plan(env)
    (env / "transcripts").rmdir()
    code, out = check(env, capsys)
    assert code == 1 and "transcript" in out
