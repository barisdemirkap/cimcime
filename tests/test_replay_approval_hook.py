"""The replay script counts what the hook would block, runs nothing and prints no command."""
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "replay_approval_hook.py"


def entry(n, command, days_ago=0, cwd="/x", tool="Bash"):
    when = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
    call = {"type": "tool_use", "id": f"t{n}", "name": tool, "input": {"command": command}}
    return json.dumps({"timestamp": when, "cwd": cwd, "message": {"content": [call]}}) + "\n"


def test_replay_counts_and_neither_runs_nor_prints(tmp_path):
    mark, out = tmp_path / "mark", tmp_path / "examples.jsonl"
    logs = tmp_path / "logs"
    (logs / "s" / "subagents").mkdir(parents=True)
    push = f"touch {mark}; TOKEN=ghp_{'a1' * 18} git push --force"
    (logs / "s.jsonl").write_text(
        entry(1, "ls") + entry(1, "ls") + entry(2, push) + entry(3, "npm publish", days_ago=9) + '{"broken "Bash"\n'
        + entry(4, "echo x > config", cwd="/x/.git") + entry(5, "npm publish", tool="Other")
    )
    (logs / "s" / "subagents" / "a.jsonl").write_text(entry(6, "npm publish"))
    r = subprocess.run([sys.executable, str(SCRIPT), str(logs), "--examples", str(out)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "commands 4 (main 3, subagents 1)" in r.stdout
    assert "blocked  3 (main 2, subagents 1)" in r.stdout
    assert str(mark) not in r.stdout and not mark.exists()
    text = out.read_text()
    assert "git push --force" in text and "ghp_" not in text
    if sys.platform != "win32":
        assert out.stat().st_mode & 0o777 == 0o600
