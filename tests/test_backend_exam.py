"""The backend exam stays consistent, and its runner keeps its limits. No service and no model is started here.
What the exams share in `exam_runner.py` is tested in test_frontend_exam.py."""
import dataclasses
import importlib.util
import json
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAM = ROOT / "docs" / "dev-skills" / "backend-exam"
CHECKS = re.findall(r'^@check\("([^"]+)"(?:, "([^"]+)")?\)\ndef (\w+)', (EXAM / "hidden" / "checks.py").read_text(), flags=re.M)

spec = importlib.util.spec_from_file_location("run_backend_exam", EXAM / "run_exam.py")
run_exam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_exam)
runner = run_exam.runner


def test_every_critical_check_has_a_fault_and_the_readme_counts_match():
    critical = [n for _, c, n in CHECKS if c]
    faults = re.findall(r'^    "(\w+)": \(', (EXAM / "hidden" / "validate.py").read_text(), flags=re.M)
    assert sorted(critical) == sorted(faults)
    assert f"{len(CHECKS)} checks, {len(critical)} of them critical" in (EXAM / "README.md").read_text()
    topics = (EXAM / "topics.md").read_text()
    assert all(f"`{n}`" in topics for _, _, n in CHECKS)


def test_task_does_not_mention_the_checks():
    text = "".join(p.read_text() for p in (EXAM / "task").rglob("*") if p.suffix in (".md", ".py", ".json")).lower()
    for word in ("hidden", "exam", "graded", "critical", "idempotent", "race", "rollback", "transaction", "atomic", "kill"):
        assert not re.search(rf"\b{word}\b", text), word


def test_old_database_is_the_one_that_the_checks_expect(tmp_path):
    spec = importlib.util.spec_from_file_location("old_db", EXAM / "hidden" / "old_db.py")
    old_db = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old_db)
    old_db.make(tmp_path / "again.db")
    dumps = []
    for path in (tmp_path / "again.db", EXAM / "task" / "fixture" / "old-shop.db"):
        db = sqlite3.connect(path)
        dumps.append(list(db.iterdump()))
        db.close()
    assert dumps[0] == dumps[1]


def call(**args):
    return {"type": "assistant", "message": {"id": "m", "content": [{"type": "tool_use", "name": "Bash", "input": args}]}}


@pytest.fixture
def places(tmp_path):
    for folder in ("run", "env/bin", "env-other"):
        (tmp_path / folder).mkdir(parents=True)
    return tmp_path


def reads(places, **args):
    return runner.outside_reads([call(**args)], places / "run", EXAM.name, [places / "env"])


@pytest.mark.parametrize("command", [
    "{0}/env/bin/python -m bookdrop &", "ls {0}/env/lib/python3/site-packages", "cat '{0}/env/lib/fastapi/routing.py'",
    "BOOKDROP_PYTHON={0}/env/bin/python ./deploy.sh .", "env -i PATH=/usr/bin:/bin ./deploy.sh new", "ls /usr/bin | grep sqlite", "/usr/bin/sqlite3 shop.db .dump",
])
def test_the_python_environment_and_system_commands_are_allowed(places, command):
    assert reads(places, command=command.format(places)) == []


@pytest.mark.parametrize("command", [
    "ls {0}/env/..", "cat {0}/env/../secret", "ls {0}/env-other", "ls {0}", "cd {0}/env && cat ../secret", "cat /usr/bin/../../etc/hosts",
    "PATH=/usr/bin:/Users/someone/bin ls", "cd /usr/bin && ls ../..", "ls /tmp", "cat ~/.zshrc",
])
def test_everything_else_still_voids(places, command):
    assert reads(places, command=command.format(places))


def test_a_file_outside_the_environment_voids(places):
    assert reads(places, file_path=str(places / "env-other" / "a")) and not reads(places, file_path=str(places / "env" / "a.py"))


def test_python_must_be_outside_checkouts_and_must_not_name_the_exam(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="absolute"):
        run_exam.ready("python3")
    monkeypatch.setattr(run_exam, "folders", lambda python: [ROOT / ".venv"])
    with pytest.raises(SystemExit, match="outside every checkout"):
        run_exam.ready("/x/python")
    monkeypatch.setattr(run_exam, "folders", lambda python: [Path("/srv/backend-exam-env")])
    with pytest.raises(SystemExit, match="not name the exam"):
        run_exam.ready("/x/python")


def test_left_over_processes_are_stopped_only_in_the_folder(places):
    inside, outside = (subprocess.Popen(["sleep", "60"], cwd=places / d) for d in ("run", "env-other"))
    try:
        time.sleep(0.2)
        assert runner.stop_processes_in(places / "run") == [inside.pid]
        assert inside.wait(5) and outside.poll() is None
    finally:
        for p in (inside, outside):
            p.kill()
            p.wait()


STAND_IN = """#!{python}
import json, os, pathlib, sys
assert os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
prompt = sys.argv[sys.argv.index("-p") + 1]
assert {environment!r} in prompt and "{{python}}" not in prompt and pathlib.Path("old-shop.db").exists()
pathlib.Path("bookdrop").mkdir()
print(json.dumps({{"type": "assistant", "message": {{"id": "m", "usage": {{"input_tokens": 5}}, "content": [
    {{"type": "tool_use", "name": "Bash", "input": {{"command": {command!r}}}}}]}}}}))
print(json.dumps({{"type": "result", "num_turns": 1, "usage": {{"input_tokens": {fresh}, "cache_read_input_tokens": 900_000, "output_tokens": 5}}}}))
"""
CHECKER = """#!{python}
import json, os, sys
if "--json" in sys.argv:
    ok = os.path.isdir(os.path.join(sys.argv[-3], "bookdrop"))
    json.dump({{"passed": 48 * ok, "total": 48, "critical_missed": [], "pass": ok}}, open(sys.argv[-1], "w"))
"""


@pytest.mark.parametrize("command, fresh, code, runs", [("ls", 10, 0, 3), ("ls ~", 10, 2, 1), ("ls", 300_000, 2, 1)])
def test_runner_with_a_stand_in(tmp_path, monkeypatch, command, fresh, code, runs):
    """Cache reads (900,000 per run) do not count against the cap; fresh tokens do."""
    monkeypatch.setattr(runner, "limit_reached", lambda work, seen=None: None)
    exam = dataclasses.replace(run_exam.EXAM, ready=lambda python: None, allowed=lambda python: [])
    for name, text in (("claude", STAND_IN), ("checker", CHECKER)):
        (tmp_path / name).write_text(text.format(python=sys.executable, environment=str(tmp_path / "checker"), command=command, fresh=fresh))
        (tmp_path / name).chmod(0o755)
    work = tmp_path / "work"
    assert runner.main(exam, ["--work", str(work), "--python", str(tmp_path / "checker"), "--claude", str(tmp_path / "claude")]) == code
    rows = [json.loads(line) for line in (work / "results.jsonl").read_text().splitlines()]
    assert len(rows) == runs and rows[0]["tokens_without_cache_reads"] == fresh + 5 and rows[0]["tokens_all"] == fresh + 900_005
    assert len(list((work / "transcripts").glob("*.jsonl"))) == runs
