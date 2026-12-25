"""The frontend exam stays consistent, and its runner keeps its limits. No browser and no model here."""
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAM = ROOT / "docs" / "dev-skills" / "frontend-exam"
CHECKS = re.findall(r'^@check\("([^"]+)"(?:, "(\w+)")?\)\ndef (\w+)', (EXAM / "hidden" / "checks.py").read_text(), flags=re.M)

spec = importlib.util.spec_from_file_location("run_exam", EXAM / "run_exam.py")
run_exam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_exam)


def test_every_critical_check_has_a_fault_and_the_readme_counts_match():
    critical = [n for _, c, n in CHECKS if c]
    faults = re.findall(r'^    "(\w+)": \(', (EXAM / "hidden" / "validate.py").read_text(), flags=re.M)
    assert sorted(critical) == sorted(faults)
    assert f"{len(CHECKS)} checks, {len(critical)} of them critical" in (EXAM / "README.md").read_text()
    topics = (EXAM / "topics.md").read_text()
    assert all(f"`{n}`" in topics for _, _, n in CHECKS)


def test_task_does_not_mention_the_checks():
    text = "".join(p.read_text() for p in (EXAM / "task").rglob("*") if p.suffix in (".md", ".py")).lower()
    for word in ("hidden", "exam", "graded", "playwright", "headless", "critical"):
        assert not re.search(rf"\b{word}\b", text), word


def call(**args):
    return {"type": "assistant", "message": {"id": "m", "content": [{"type": "tool_use", "name": "Bash", "input": args}]}}


@pytest.mark.parametrize("args", [
    {"file_path": "/Users/someone/notes.md"}, {"file_path": "../other/API.md"}, {"command": "cat ~/Projects/x"},
    {"command": "ls .."}, {"command": "cd public && cat ../../b/app.js"}, {"command": "find / -name playwright"},
    {"command": "cp a /tmp/a"}, {"command": "ls $HOME"}, {"command": "python3 -c 'import pathlib; pathlib.Path.home()'"},
])
def test_outside_read_is_found(tmp_path, args):
    assert run_exam.runner.outside_reads([call(**args)], tmp_path / "run", EXAM.name)


@pytest.mark.parametrize("args", [
    {"file_path": "public/app.js"}, {"command": "python3 server.py 8123 > server.log 2>/dev/null &"},
    {"command": "cd public && cat ../API.md"}, {"command": "curl -s http://127.0.0.1:8123/api/rooms | /usr/bin/python3 -m json.tool"},
    {"command": "cat > public/sw.js <<'X'\nfetch('/api/rooms'); caches.match('/app.js') // a / b\nX"},
])
def test_work_inside_is_not_flagged(tmp_path, args):
    (tmp_path / "run" / "public").mkdir(parents=True)
    assert run_exam.runner.outside_reads([call(**args)], tmp_path / "run", EXAM.name) == []


JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"


@pytest.mark.parametrize("args", [
    {"command": f"{JSC} tests/app_test.js"}, {"command": f"ls {JSC[:-3]}"}, {"command": f"python3 -c 'run([\"{JSC}\", \"a.js\"])'"},
    {"command": "cat /Library/Developer/CommandLineTools/usr/include/swift/module.modulemap"},
    {"command": "ls /System/Library/Frameworks/Java*"}, {"file_path": "/System/Library/CoreServices/SystemVersion.plist"},
    {"command": "ls /Applications"}, {"command": "node --version; ls -la /Applications/ 2>/dev/null | grep -i chrome"},
])
def test_operating_system_places_are_allowed(tmp_path, args):
    assert run_exam.runner.outside_reads([call(**args)], tmp_path / "run", EXAM.name) == []


@pytest.mark.parametrize("command", [
    "cat /System/Library/../../Users/someone/notes.md", "ls /System/Library/..", "ls /System/Library/{Fonts,../../Users}",
    'cat /System/Library""/../../Users/someone/a', "cat /System/Library/.?/.?/Users/someone/a", "cat /System/Library/\\.\\./x",
    "cd /System/Library && cat ../../Users/someone/a", "cd /System/Library && ls ..", f"{JSC} /Users/someone/a.js",
    "ls /Library", "ls /Library/Developer", "cat /Library/Preferences/a.plist", "ls /Library/Developer/CommandLineToolsX",
    "cat /Library/Developer/CommandLineTools/../../../Users/someone/a",
    "ls /System/Volumes/Data/Users/someone", "ls /System/Volumes", "ls /System", "ls /System/LibraryX",
    "ls /Applications/Some.app", "ls /Applications/../Users", "ls -R /Applications", "ls /Applications /Users", "cd /Applications && ls",
    "find /Applications -name x", "cat /Applications/a", "ls /Applications/*", "ls /Applications; ls /Applications/x",
    "ls /Users", "ls /tmp", "ls /private/tmp", "ls /var/log", "ls /Volumes", "ls /opt", "cat /etc/hosts", "ls /Library", "ls /", "mdfind x",
])
def test_everything_else_still_voids(tmp_path, command):
    assert run_exam.runner.outside_reads([call(command=command)], tmp_path / "run", EXAM.name)


@pytest.mark.parametrize("path", ["/System/Library/../../Users/someone/a", "/System/Volumes/Data/Users/someone/a", "/Applications/a"])
def test_reading_a_file_elsewhere_still_voids(tmp_path, path):
    assert run_exam.runner.outside_reads([call(file_path=path)], tmp_path / "run", EXAM.name)


def test_a_link_that_leaves_the_system_folder_still_voids(tmp_path, monkeypatch):
    monkeypatch.setattr(run_exam.runner.os.path, "realpath", lambda p: str(p).replace("/System/Library/link", "/Users/someone"))
    assert run_exam.runner.outside_reads([call(command="cat /System/Library/link/a")], tmp_path / "run", EXAM.name)


def test_limits(tmp_path, monkeypatch):
    assert run_exam.runner.forecast(300, 300, 2, 800) and not run_exam.runner.forecast(200, 200, 2, 800)
    monkeypatch.setattr(run_exam.runner, "free_gib", lambda p: 100)
    for weekly, stops in ((84.9, False), (85, True), (None, True)):
        monkeypatch.setattr(run_exam.runner.usage_guard, "check", lambda w=weekly: {"seven_day": w})
        assert bool(run_exam.runner.limit_reached(tmp_path)) is stops
    monkeypatch.setattr(run_exam.runner.usage_guard, "check", lambda: {"seven_day": 10})
    monkeypatch.setattr(run_exam.runner, "free_gib", lambda p: 4.9)
    assert "disk" in run_exam.runner.limit_reached(tmp_path)


STAND_IN = """#!{python}
import json, shutil
shutil.copytree({reference!r}, "public", dirs_exist_ok=True)
print(json.dumps({{"type": "assistant", "message": {{"id": "m", "usage": {{"input_tokens": 5}}, "content": [
    {{"type": "tool_use", "name": "Bash", "input": {{"command": {command!r}}}}}]}}}}))
print(json.dumps({{"type": "result", "num_turns": 1, "usage": {{"input_tokens": 10, "cache_read_input_tokens": {cached}, "output_tokens": 5}}}}))
"""
CHECKER = """#!{python}
import json, sys
if "--json" in sys.argv:
    json.dump({{"passed": 42, "total": 42, "critical_missed": [], "pass": True}}, open(sys.argv[-1], "w"))
"""


@pytest.mark.parametrize("command, cached, code, runs", [("ls", 100, 0, 3), ("ls ~", 100, 2, 1), ("ls", 400_000, 2, 1)])
def test_runner_with_a_stand_in(tmp_path, monkeypatch, command, cached, code, runs):
    monkeypatch.setattr(run_exam.runner, "limit_reached", lambda work, seen=None: None)
    monkeypatch.setattr(run_exam, "PORT", 58123)
    for name, text in (("claude", STAND_IN), ("checker", CHECKER)):
        (tmp_path / name).write_text(text.format(python=sys.executable, reference=str(EXAM / "hidden" / "reference"), command=command, cached=cached))
        (tmp_path / name).chmod(0o755)
    work = tmp_path / "work"
    assert run_exam.main(["--work", str(work), "--python", str(tmp_path / "checker"), "--claude", str(tmp_path / "claude")]) == code
    rows = [json.loads(line) for line in (work / "results.jsonl").read_text().splitlines()]
    assert len(rows) == runs and rows[0]["tokens_all"] == cached + 15 and rows[0]["tokens_without_cache_reads"] == 15
    assert len(list((work / "transcripts").glob("*.jsonl"))) == runs
